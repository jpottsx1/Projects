"""loudnesslab/retime.py: a warped MP3's cues and beatgrids moved with it.

The tag here is made in the test, with every frame the library was found
to carry (Mixed In Key's CuePoints and BeatGrid, Serato's BeatGrid,
Autotags, Offsets_ and Overview) and Serato's cue frames (Markers2 with a
colour, cues, a loop, a flip and a BPM lock; the old Markers_), so it runs
without the music drive.
"""

from __future__ import annotations

import base64
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from loudnesslab import decode, retime  # noqa: E402

AUDIO = b"\xff\xfb\x90\x64" + b"\x55" * 400      # stands in for the MP3 frames


def syncsafe(n: int) -> bytes:
    return bytes(((n >> s) & 0x7F) for s in (21, 14, 7, 0))


def frame(fid: bytes, body: bytes, flags: bytes = b"\0\0") -> bytes:
    return fid + syncsafe(len(body)) + flags + body


def geob(description: str, obj: bytes) -> bytes:
    return frame(b"GEOB", b"\0application/octet-stream\0\0" + description.encode() + b"\0" + obj)


def mik(doc: dict) -> bytes:
    return base64.b64encode(json.dumps(doc).encode()) + b"\n"


def cue(index: int, ms: int, name: str) -> bytes:
    return b"\0" + bytes([index]) + struct.pack(">I", ms) + b"\0\xcc\x00\x00\0\0" + name.encode() + b"\0"


def loop(index: int, start: int, end: int) -> bytes:
    return (b"\0" + bytes([index]) + struct.pack(">II", start, end)
            + b"\xff\xff\xff\xff\x00\x27\xaa\xe1\0\0" + b"\0")


MARKERS2 = [(b"COLOR", b"\0\xff\x99\x99"), (b"CUE", cue(0, 1000, "Intro")),
            (b"CUE", cue(3, 60000, "Drop")), (b"LOOP", loop(0, 30000, 37500)),
            (b"FLIP", b"\0\0flip data"), (b"BPMLOCK", b"\x01")]

KEY = geob("Key", mik({"algorithm": 94, "key": "5A", "source": "mixedinkey"}))
OVERVIEW = geob("Serato Overview", b"\x01\x05" + bytes(range(1, 200)))
TITLE = frame(b"TIT2", b"\0Disco Inferno")


def tag(frames: bytes, padding: int = 64, flags: int = 0) -> bytes:
    body = frames + b"\0" * padding
    return b"ID3\x04\x00" + bytes([flags]) + syncsafe(len(body)) + body


def a_file(folder: Path, flags: int = 0) -> Path:
    frames = (TITLE + frame(b"TBPM", b"\0128") + KEY
              + geob("CuePoints", mik({"algorithm": 14, "cues": [
                  {"name": "Energy 7", "time": 290.0}, {"name": "Energy 6", "time": 15287.6}]}))
              + geob("BeatGrid", mik({"source": "mixedinkey", "tempo": 128.02, "algorithm": 12,
                                      "beats": [0.29, 0.758, 1.227]}))
              + geob("Serato BeatGrid", b"\x01\x00" + struct.pack(">I", 2)
                     + struct.pack(">fI", 0.29, 64) + struct.pack(">ff", 30.3, 127.5) + b"\0")
              + geob("Serato Autotags", b"\x01\x01127.50\x00-3.2\x000.000\x00")
              + geob("Serato Markers2", retime.markers2_payload(MARKERS2, 470))
              + geob("Serato Markers_", b"\x02\x05" + b"\0" * 40)
              + geob("Serato Offsets_", b"\x01\x02" + b"7" * 60)
              + OVERVIEW)
    path = folder / "song.mp3"
    path.write_bytes(tag(frames, flags=flags) + AUDIO)
    return path


def frames_of(path: Path) -> dict:
    _, frames = decode._id3_frames(path)
    out = {}
    for fid, body in frames:
        key = decode._geob(body)[0] if fid == b"GEOB" else fid.decode()
        out[key] = body
    return out


def move(t: float) -> float:
    """A warp: 2% slower, from a second in."""
    return t if t < 1.0 else 1.0 + (t - 1.0) * 1.02


class TestRetime(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = a_file(Path(self.dir.name))
        self.before = frames_of(self.path)
        self.done = retime.retime_tag(self.path, move, 125.0, 0.31, 650.0)
        self.after = frames_of(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def test_the_audio_is_untouched(self):
        self.assertTrue(self.path.read_bytes().endswith(AUDIO))
        data = self.path.read_bytes()
        self.assertEqual(data[decode_length(data):], AUDIO)

    def test_frames_without_times_are_byte_for_byte(self):
        for key in ("TIT2", "Key", "Serato Overview"):
            self.assertEqual(self.after[key], self.before[key], key)

    def test_mixed_in_key_cues_move(self):
        doc = json.loads(retime._b64decode(decode._geob(self.after["CuePoints"])[1]))
        self.assertEqual([c["time"] for c in doc["cues"]],
                         [290.0, round(move(15.2876) * 1000, 3)])
        self.assertEqual([c["name"] for c in doc["cues"]], ["Energy 7", "Energy 6"])
        self.assertEqual(doc["algorithm"], 14)

    def test_mixed_in_key_grid_is_steady(self):
        doc = json.loads(retime._b64decode(decode._geob(self.after["BeatGrid"])[1]))
        self.assertEqual(doc["tempo"], 125.0)
        beats = doc["beats"]
        self.assertAlmostEqual(beats[0], 0.31)
        gaps = [b - a for a, b in zip(beats, beats[1:])]
        self.assertAlmostEqual(min(gaps), 0.48, places=6)
        self.assertAlmostEqual(max(gaps), 0.48, places=6)
        self.assertLessEqual(beats[-1], 650.0)
        self.assertGreater(beats[-1], 650.0 - 0.48)
        self.assertEqual(doc["source"], "mixedinkey")

    def test_serato_grid_is_one_steady_marker(self):
        grid = retime.read_serato_grid(decode._geob(self.after["Serato BeatGrid"])[1])
        self.assertEqual(len(grid), 1)
        position, bpm, last = grid[0]
        self.assertTrue(last)
        self.assertAlmostEqual(position, 0.31, places=5)
        self.assertAlmostEqual(bpm, 125.0, places=4)

    def test_serato_cues_and_loops_move_and_flips_go(self):
        entries = retime.markers2_entries(decode._geob(self.after["Serato Markers2"])[1])
        self.assertEqual([t for t, _ in entries], [b"COLOR", b"CUE", b"CUE", b"LOOP", b"BPMLOCK"])
        d = dict(enumerate(entries))
        self.assertEqual(d[0][1], MARKERS2[0][1])          # colour kept
        self.assertEqual(struct.unpack(">I", d[1][1][2:6])[0], 1000)
        self.assertEqual(struct.unpack(">I", d[2][1][2:6])[0], round(move(60.0) * 1000))
        self.assertEqual(d[2][1][6:], MARKERS2[2][1][6:])  # colour and name kept
        self.assertEqual(struct.unpack(">II", d[3][1][2:10]),
                         (round(move(30.0) * 1000), round(move(37.5) * 1000)))
        self.assertEqual(d[4][1], b"\x01")

    def test_markers2_keeps_serato_framing(self):
        obj = decode._geob(self.after["Serato Markers2"])[1]
        self.assertEqual(len(obj), 470)
        self.assertEqual(obj[:2], b"\x01\x01")
        self.assertEqual(obj[-1], 0)
        inner = retime._decode_markers2_b64(obj[2:].split(b"\0", 1)[0])
        self.assertEqual(inner[:2], b"\x01\x01")
        # Serato rejects the whole frame without the NUL after the entries.
        body = b"".join(t + b"\0" + struct.pack(">I", len(x)) + x
                        for t, x in retime.markers2_entries(obj))
        self.assertEqual(inner[2 + len(body)], 0)

    def test_the_entry_list_ends_with_a_nul_even_without_base64_padding(self):
        # Base64's "=" padding, written as "A", decodes to zero bytes: a
        # missing NUL is supplied by luck -- unless the entries come to a
        # multiple of 3 bytes and there is no padding. Every length tried.
        for extra in range(3):
            entries = [(b"COLOR", b"\0\xff\x99\x99"), (b"CUE", cue(0, 1000, "a" * (5 + extra)))]
            body = b"\x01\x01" + b"".join(t + b"\0" + struct.pack(">I", len(x)) + x
                                          for t, x in entries)
            obj = retime.markers2_payload(entries, 470)
            inner = retime._decode_markers2_b64(obj[2:].split(b"\0", 1)[0])
            self.assertGreater(len(inner), len(body), f"no NUL with {len(body) % 3=}")
            self.assertEqual(inner[len(body)], 0)

    def test_a_long_markers2_grows_in_serato_steps(self):
        for n in (6, 12):
            many = [(b"CUE", cue(i % 8, 1000 * i, "x" * 40)) for i in range(n)]
            obj = retime.markers2_payload(many, 470)
            text = len(obj.rstrip(b"\0")) + 1
            # The smallest of Serato's sizes, 470 + 512 n, the text fits in.
            self.assertEqual((len(obj) - 470) % 512, 0)
            self.assertGreaterEqual(len(obj), text)
            self.assertLess(len(obj) - 512, max(text, 470))
        self.assertEqual(len(retime.markers2_payload(
            [(b"CUE", cue(i, 1000 * i, "x" * 40)) for i in range(6)], 470)), 982)
        self.assertEqual(len(retime.markers2_payload(MARKERS2, 982)), 982)

    def test_the_stale_frames_are_dropped(self):
        self.assertNotIn("Serato Markers_", self.after)
        self.assertNotIn("Serato Offsets_", self.after)
        self.assertEqual(self.done["Serato Offsets_"], "dropped")

    def test_the_tempo_tags_say_the_new_tempo(self):
        self.assertEqual(self.after["TBPM"], b"\x00125.00")
        auto = decode._geob(self.after["Serato Autotags"])[1]
        self.assertEqual(auto, b"\x01\x01125.00\x00-3.2\x000.000\x00")

    def test_the_tag_reads_back_whole(self):
        # Every frame there before is there after, but the two dropped.
        self.assertEqual(set(self.after),
                         set(self.before) - {"Serato Markers_", "Serato Offsets_"})


class TestUnsafeTags(unittest.TestCase):

    def test_an_unsynchronised_tag_is_left_alone_and_said_so(self):
        with tempfile.TemporaryDirectory() as d:
            path = a_file(Path(d), flags=0x80)
            before = path.read_bytes()
            done = retime.retime_tag(path, move, 125.0, 0.31, 650.0)
            self.assertIn("untouched", done)
            self.assertEqual(path.read_bytes(), before)

    def test_a_damaged_cue_frame_is_dropped_not_kept(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "song.mp3"
            path.write_bytes(tag(TITLE + geob("CuePoints", b"not base64 json!!") + KEY) + AUDIO)
            done = retime.retime_tag(path, move, 125.0, 0.31, 650.0)
            after = frames_of(path)
            self.assertNotIn("CuePoints", after)
            self.assertTrue(done["CuePoints"].startswith("dropped"))
            self.assertIn("Key", after)


def decode_length(data: bytes) -> int:
    from loudnesslab.write import id3v2_length
    return id3v2_length(data[:10])


if __name__ == "__main__":
    unittest.main()
