"""Steady the tempo: the first stage of a processing run.

Jeff (2026-12-17): in the interface, the warp happens before any other
option, especially for disco and 1970s records -- the stages after it then
work on the steady track (the kicks the sub follows, the bar lines an intro
is built on), and what is written is steady. He chose:

- **Which tracks:** by measured drift, not by genre or year. One switch,
  "Steady the tempo"; each track's drums are measured, and only a track
  whose kicks sit STEADY_MIN_MS or more off one steady tempo is warped. A
  drum machine or a tight drummer is left as it is.
- **How:** keep the feel (`warp` mode "feel"): the drift goes, each beat's
  own push stays.
- **Cues and grids:** moved with the audio, and one steady grid
  (`retime.py`, applied where the file is written).

A warp is kept only where it held: the kicks of the warped drum part are
read against the new tempo (`warp.kick_drift_ms`), and unless they sit
under KEPT_MAX_MS and at most half as far off as before, the track goes on
unwarped and the run says why. A warp that made a track worse is never
written.

The drum and bass parts are the ones the run's separation step kept
(`stems.load_report_parts`); the warped track gets its own copy of them
(`stems.retime_entry`), so nothing is separated twice.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from . import decode, stems, warp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import measure_drift as md  # noqa: E402

# A track whose kicks sit this far off one steady tempo (median, 8 s at a
# time) is warped. Measured (2026-12-17): drum machines and sequenced
# records read 1-3 ms; Jive Talkin', a tight live drummer, 10; every disco
# record that sounded loose read 36 to 250.
STEADY_MIN_MS = 15.0
# The warp is kept where the warped kicks sit under this off the new tempo
# and at most KEPT_SHARE of how far off they sat before. All fifteen records
# tried came out 2-10 ms.
KEPT_MAX_MS = 15.0
KEPT_SHARE = 0.5
MODE = "feel"


def _blank(reason: str, **extra) -> dict:
    return {"warped": False, "reason": reason, **extra}


def apply(x: np.ndarray, cache_dir: Path, tag_bpm: float | None,
          engine: str = warp.DEFAULT_ENGINE) -> dict:
    """{"warped": True, "audio", "map", "bpm", "before_ms", "after_ms",
    "off_beats", ...} for a track that wanted a warp and held it, else
    {"warped": False, "reason": ...} (and the readings where there were
    any). `x` at decode.TARGET_RATE; never raises for a track it cannot
    read -- it says why and the run goes on unwarped."""
    rate = decode.TARGET_RATE
    parts = stems.load_report_parts(cache_dir, x, rate)
    if parts is None:
        return _blank("no drum part was separated")
    measured = md.measure(x, parts, rate, tag_bpm)
    if "failed" in measured:
        return _blank(f"no beat to steady: {measured['failed']}")
    beats, found, phase, off_beats = warp.drop_off_beats(
        measured["beats"], measured["found"], measured["kicks"],
        measured["period"], rate, measured["phase"])
    tmap = warp.time_map(beats, found, phase, x.shape[0], rate, mode=MODE)
    if tmap is None:
        return _blank("too few beats sat on a drum onset to pin")
    before = warp.kick_drift_ms(measured["kicks"], rate, x.shape[0], tmap.bpm,
                                steady=False)
    if before["median"] is None:
        return _blank("too few kicks to read the drift")
    readings = {"before_ms": round(before["median"], 1), "bpm": round(tmap.bpm, 2)}
    if before["median"] < STEADY_MIN_MS:
        return _blank(f"already steady ({before['median']:.0f} ms off one tempo)",
                      **readings)
    y = warp.stretch(x, rate, tmap, engine)
    drums = warp.stretch(parts["drums"], rate, tmap, engine)
    kicks = np.sort(md.onsets_of(y, drums, rate)["kick"]).astype(np.float64)
    after = warp.kick_drift_ms(kicks, rate, tmap.length_out, tmap.bpm, steady=True)
    if after["median"] is None:
        return _blank("the warped kicks could not be read", **readings)
    readings["after_ms"] = round(after["median"], 1)
    if after["median"] >= KEPT_MAX_MS or after["median"] > KEPT_SHARE * before["median"]:
        return _blank(f"the warp did not hold the beat ({before['median']:.0f} ms off "
                      f"before, {after['median']:.0f} after): left as it was", **readings)

    def back(t: np.ndarray) -> np.ndarray:
        """Times in the warped track (s) to times in the original (s)."""
        src = np.concatenate([[0.0], tmap.source, [float(tmap.length_in)]])
        dst = np.concatenate([[0.0], tmap.target, [float(tmap.length_out)]])
        return np.interp(np.asarray(t) * rate, dst, src) / rate

    stems.retime_entry(cache_dir, x, y, back)
    return {"warped": True, "audio": y.astype(np.float32), "map": tmap,
            "off_beats": off_beats, "first_beat_s": float(tmap.grid_start) / rate,
            "pinned": int(tmap.source.size), **readings}


def mover(tmap: warp.TimeMap, rate: int = decode.TARGET_RATE):
    """Times in the original (s) to times in the warped track (s), for
    `retime.retime_tag`."""
    def move(t: float) -> float:
        return float(tmap(np.array([t * rate]))[0]) / rate
    return move


def describe(info: dict) -> str:
    """One line for the results: what the warp did, or why not."""
    if info.get("warped"):
        return (f"steadied to {info['bpm']:.2f} BPM: kicks {info['before_ms']:.0f} ms "
                f"off one tempo before, {info['after_ms']:.0f} after")
    return f"tempo not steadied: {info['reason']}"
