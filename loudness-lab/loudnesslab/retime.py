"""A warped MP3's cues and beatgrids moved onto its new timeline.

Jeff chose (2026-12-17): when a track is warped onto a steady tempo, its
cues move to where their moment landed, and its beatgrid becomes one steady
grid at the new tempo. The tag is first copied whole (`write.carry_id3v2`);
this rewrites the frames that hold times, and copies every other frame byte
for byte, as `write.set_lufs` does.

What the frames are, as found in the library (and in DisCoTags'
`SeratoMarkers2.swift` / `SeratoBeatGrid.swift`, which write them):

    CuePoints        Mixed In Key's cues: base64 JSON, {"cues": [{"name",
                     "time" in ms}]}. Each time moved.
    BeatGrid         Mixed In Key's grid: base64 JSON, {"tempo", "beats":
                     [every beat, in s]}. Replaced: a steady grid.
    Serato BeatGrid  01 00, a marker count, markers of (Float32 s, UInt32
                     beats to the next) and a last (Float32 s, Float32 BPM),
                     a footer byte. Replaced: one marker, the steady tempo.
    Serato Markers2  01 01 + base64 of 01 01 + entries ("CUE"\\0, length,
                     data) + NUL, NUL-padded. A CUE's position (ms) and a
                     LOOP's start and end (ms) moved; a FLIP (a recorded
                     sequence of jumps) dropped, its times no longer
                     meaning anything; COLOR, BPMLOCK and the rest kept.
    Serato Markers_  the old cue frame: dropped, as DisCoTags drops it when
                     it writes Markers2, so Serato reads the moved cues.
    Serato Offsets_  where each MP3 frame starts, for seeking: dropped. It
                     describes the ORIGINAL's frames, and no re-encode keeps
                     them (Serato rebuilds it).
    Serato Autotags  "BPM\\0gain\\0gain\\0" text: the BPM set to the new tempo.
    TBPM             the new tempo.

Anything else -- Key, Energy, PlatinumNotes, Serato Overview (a picture of
the waveform: the warped one is the same picture, give or take a second),
artwork, text -- is copied as it was. A tag this cannot rewrite safely
(unsynchronised, an extended header, a footer, before ID3v2.3) is left
untouched and `retime_tag` says so: the caller then drops the markers
rather than leave them pointing at the wrong place.
"""

from __future__ import annotations

import base64
import json
import struct
from pathlib import Path
from typing import Callable

from . import decode
from .write import id3v2_length

# Frames dropped outright from a warped file.
DROPPED_GEOB = ("Serato Markers_", "Serato Offsets_")
# Markers2 entries whose times cannot be moved one by one.
DROPPED_MARKERS2 = ("FLIP",)


# ------------------------------------------------------------ Mixed In Key

def _b64decode(raw: bytes) -> bytes:
    text = raw.rstrip(b"\0").replace(b"\n", b"").strip()
    return base64.b64decode(text + b"=" * (-len(text) % 4))


def _b64encode(data: bytes) -> bytes:
    """As Mixed In Key writes it: wrapped at 76 columns, a newline after."""
    text = base64.b64encode(data)
    return b"\n".join(text[i:i + 76] for i in range(0, len(text), 76)) + b"\n"


def mik_cues(raw: bytes, move: Callable[[float], float]) -> bytes:
    """Mixed In Key's CuePoints with every "time" (ms) moved."""
    doc = json.loads(_b64decode(raw))
    for cue in doc.get("cues", []):
        for key in ("time", "position", "pos", "positionMs"):
            if isinstance(cue.get(key), (int, float)):
                cue[key] = round(move(cue[key] / 1000.0) * 1000.0, 3)
    return _b64encode(json.dumps(doc, separators=(",", ":")).encode())


def mik_grid(raw: bytes, bpm: float, first_beat: float, length: float) -> bytes:
    """Mixed In Key's BeatGrid replaced by a steady one: every beat from
    `first_beat` (s), back to the start and on to `length`, at `bpm`."""
    doc = json.loads(_b64decode(raw))
    period = 60.0 / bpm
    start = first_beat - period * int(first_beat / period)
    count = int((length - start) / period) + 1
    doc["tempo"] = bpm
    doc["beats"] = [round(start + i * period, 9) for i in range(count)]
    return _b64encode(json.dumps(doc, separators=(",", ":")).encode())


# ------------------------------------------------------------------ Serato

def serato_grid(bpm: float, first_beat: float) -> bytes:
    """A one-marker "Serato BeatGrid": steady at `bpm` from `first_beat`."""
    return b"\x01\x00" + struct.pack(">I", 1) + struct.pack(">ff", first_beat, bpm) + b"\x00"


def read_serato_grid(raw: bytes) -> list[tuple[float, float, bool]]:
    """[(position s, beats-to-next or BPM, is_last)] of a Serato BeatGrid."""
    count = struct.unpack(">I", raw[2:6])[0]
    out = []
    for i in range(count):
        position = struct.unpack(">f", raw[6 + 8 * i:10 + 8 * i])[0]
        last = i == count - 1
        value = struct.unpack(">f" if last else ">I", raw[10 + 8 * i:14 + 8 * i])[0]
        out.append((position, value, last))
    return out


def _decode_markers2_b64(text: bytes) -> bytes:
    """Serato swaps base64's "=" padding for "A"; plain decoding of the
    whole run then reads a stray zero byte or two at the end, which the
    entry list's NUL terminator absorbs."""
    text = text.replace(b"\n", b"")
    for cut in (0, 1, 2):
        body = text[:len(text) - cut] if cut else text
        try:
            return base64.b64decode(body + b"=" * (-len(body) % 4))
        except ValueError:
            continue
    raise ValueError("Serato Markers2 is not base64")


def markers2_entries(raw: bytes) -> list[tuple[bytes, bytes]]:
    """(tag, data) of each entry in a "Serato Markers2" GEOB object."""
    if raw[:2] != b"\x01\x01":
        raise ValueError("not a Serato Markers2 payload")
    text = raw[2:].split(b"\0", 1)[0]
    inner = _decode_markers2_b64(text)
    if inner[:2] != b"\x01\x01":
        raise ValueError("not a Serato Markers2 payload")
    entries, at = [], 2
    while at < len(inner) and inner[at] != 0:
        end = inner.index(b"\0", at)
        size = struct.unpack(">I", inner[end + 1:end + 5])[0]
        entries.append((inner[at:end], inner[end + 5:end + 5 + size]))
        at = end + 5 + size
    return entries


def markers2_payload(entries: list[tuple[bytes, bytes]], length: int) -> bytes:
    """The GEOB object for `entries`, as DisCoTags' `encodeOuter` writes it:
    01 01 + base64 ("=" as "A", 72 columns), NUL-padded to `length` (the
    size the frame had) or to Serato's 470 + 512 n where it no longer fits."""
    inner = b"\x01\x01" + b"".join(tag + b"\0" + struct.pack(">I", len(data)) + data
                                   for tag, data in entries) + b"\0"
    text = base64.b64encode(inner).replace(b"=", b"A")
    wrapped = b"\n".join(text[i:i + 72] for i in range(0, len(text), 72))
    raw = b"\x01\x01" + wrapped
    need = len(raw) + 1
    if length < need or length < 470:
        length = 470
        while length < need:
            length += 512
    return raw + b"\0" * (length - len(raw))


def moved_markers2(raw: bytes, move: Callable[[float], float]) -> bytes:
    """A Serato Markers2 object with each CUE and LOOP moved, FLIPs
    dropped, everything else kept in its order."""
    out = []
    for tag, data in markers2_entries(raw):
        if tag.decode("latin-1") in DROPPED_MARKERS2:
            continue
        if tag == b"CUE" and len(data) >= 6:
            ms = struct.unpack(">I", data[2:6])[0]
            data = data[:2] + struct.pack(">I", max(0, round(move(ms / 1000.0) * 1000))) + data[6:]
        elif tag == b"LOOP" and len(data) >= 10:
            start, end = struct.unpack(">II", data[2:10])
            new = [max(0, round(move(v / 1000.0) * 1000)) for v in (start, end)]
            data = data[:2] + struct.pack(">II", *new) + data[10:]
        out.append((tag, data))
    return markers2_payload(out, len(raw))


def autotags(raw: bytes, bpm: float) -> bytes:
    """Serato Autotags with its BPM (the first field) set to `bpm`."""
    head = raw[:2]
    fields = raw[2:].split(b"\0")
    fields[0] = f"{bpm:.2f}".encode()
    return head + b"\0".join(fields)


# -------------------------------------------------------------- the tag

def _split_geob(body: bytes) -> tuple[bytes, str, bytes]:
    """(header, description, object) of a GEOB body: the header (encoding,
    MIME type, file name, description, each terminated) kept as bytes so it
    goes back exactly as it was."""
    description, obj = decode._geob(body)
    return body[:len(body) - len(obj)], description, obj


def _frame(major: int, frame_id: bytes, body: bytes) -> bytes:
    size = (bytes(((len(body) >> s) & 0x7F) for s in (21, 14, 7, 0)) if major == 4
            else len(body).to_bytes(4, "big"))
    return frame_id + size + b"\0\0" + body


def retime_tag(path: Path, move: Callable[[float], float], bpm: float,
               first_beat: float, length: float) -> dict:
    """Rewrite the times in the MP3 at `path`'s ID3v2 tag onto a warped
    timeline. `move` takes a time in the original (s) to the warped file;
    `bpm` and `first_beat` (s, in the warped file) are the steady grid;
    `length` the warped file's length (s). Returns what was done, by frame;
    {"untouched": reason} where the tag could not be rewritten safely --
    then the caller drops the markers."""
    data = path.read_bytes()
    total = id3v2_length(data[:10])
    if total <= 10:
        return {"untouched": "no ID3v2 tag"}
    major, flags = data[3], data[5]
    if major not in (3, 4) or flags & 0xD0:
        return {"untouched": f"ID3v2.{major} with flags {flags:#x}: not rewritten"}
    tag = data[10:total]
    kept, at, done = bytearray(), 0, {}
    while at + 10 <= len(tag) and decode._frame_id(tag[at:at + 4]):
        raw = tag[at + 4:at + 8]
        size = int.from_bytes(raw, "big")
        if major == 4 and not any(b & 0x80 for b in raw):
            safe = decode._syncsafe(raw)
            if safe == size or decode._frame_follows(tag, at + 10 + safe) \
                    or not decode._frame_follows(tag, at + 10 + size):
                size = safe
        frame_id, frame_flags = tag[at:at + 4], tag[at + 9]
        frame = tag[at:at + 10 + size]
        body = frame[10:]
        at += 10 + size
        # A v2.4 frame with a data-length indicator or its own
        # unsynchronisation: left byte for byte unless it is one to change.
        plain = not (major == 4 and frame_flags & 0x03)
        if frame_id == b"TBPM" and plain:
            kept += _frame(major, frame_id, b"\0" + f"{bpm:.2f}".encode())
            done["TBPM"] = "new tempo"
            continue
        if frame_id != b"GEOB" or not plain:
            kept += frame
            continue
        header, description, obj = _split_geob(body)
        try:
            if description in DROPPED_GEOB:
                done[description] = "dropped"
                continue
            if description == "CuePoints":
                obj, done[description] = mik_cues(obj, move), "cues moved"
            elif description == "BeatGrid":
                obj, done[description] = mik_grid(obj, bpm, first_beat, length), "steady grid"
            elif description == "Serato BeatGrid":
                obj, done[description] = serato_grid(bpm, first_beat), "steady grid"
            elif description == "Serato Markers2":
                obj, done[description] = moved_markers2(obj, move), "cues and loops moved"
            elif description == "Serato Autotags":
                obj, done[description] = autotags(obj, bpm), "new tempo"
            else:
                kept += frame
                continue
        except (ValueError, KeyError, struct.error, json.JSONDecodeError) as e:
            # A frame that holds times and cannot be read: dropped, never
            # left pointing at the original's moments.
            done[description] = f"dropped (unreadable: {type(e).__name__})"
            continue
        kept += _frame(major, frame_id, header + obj)
    padding = max(len(tag) - at, 0)
    frames = bytes(kept) + b"\0" * padding
    header = data[:6] + bytes(((len(frames) >> s) & 0x7F) for s in (21, 14, 7, 0))
    # Written whole, never in place: a half-written file will not play.
    path.write_bytes(header + frames + data[total:])
    return done
