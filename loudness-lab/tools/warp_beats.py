#!/usr/bin/env python3
"""Warp a live drummer's drift out of a song: a copy on one steady tempo.

    python3 tools/warp_beats.py <folder or file> [...] [--mode feel|beats|bars]
                                [--engine signalsmith|rubberband]
                                [--out DIR] [--max-stretch X]

For each track: the beats are followed on the drum stem exactly as
`measure_drift.py` follows them (Demucs, through the shared cache), a time
map pins the found beats onto one steady tempo (`--mode`, see
`loudnesslab.warp`: feel keeps each beat's push and pull, beats takes it out),
and the stretcher (Signalsmith Stretch, MIT, built from native/; or Rubber
Band, GPL, to compare) stretches the WHOLE original mix with it (`loudnesslab.warp`
says why not the stems). The original is never written to: the copy is a
FLAC in --out (default ~/Music/LoudnessLab/Warped), its tags carried but not
its Serato cues and beatgrid, whose timeline is no longer the file's.

Then it checks itself: the cached drum and bass parts go through the same
map, and the report gives before and after. First how far the KICKS sit off
one steady tempo (`warp.kick_drift_ms`): the check that does not lean on the
beat-follower, which can lose the warped drums as it lost the original.
Then the beats followed again on the warped drums -- the bar lines, every
beat, the tempo spread -- which say more where the follower held.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from loudnesslab import stems, warp  # noqa: E402
import measure_drift as md  # noqa: E402

RATE = md.RATE
DEFAULT_OUT = Path.home() / "Music" / "LoudnessLab" / "Warped"


def _ms(d: dict) -> str:
    if d["median"] is None:
        return "-"
    return f"median {d['median']:.1f} ms, 90% within {d['p90']:.1f}, worst {d['max']:.1f}"


def _pct(v) -> str:
    return "-" if v is None else f"{v:.2f}%"


def warp_track(x: np.ndarray, parts: dict, tag: float | None,
               mode: str = "feel", max_stretch: float | None = None,
               check: bool = True, engine: str = warp.DEFAULT_ENGINE) -> dict:
    """{"audio", "map", "before", "after", ...}; "failed" if it could not."""
    before = md.measure(x, parts, RATE, tag)
    if "failed" in before:
        return {"failed": before["failed"]}
    beats, found, phase, dropped = warp.drop_off_beats(
        before["beats"], before["found"], before["kicks"], before["period"], RATE,
        before["phase"])
    tmap = warp.time_map(beats, found, phase, x.shape[0], RATE,
                         mode=mode, max_stretch=max_stretch)
    if tmap is None:
        return {"failed": "too few beats sat on a drum onset to pin"}
    out = {"map": tmap, "before": before, "off_beats": dropped,
           "audio": warp.stretch(x, RATE, tmap, engine),
           "before_bars": warp.bar_drift_ms(beats, found, phase, RATE),
           "before_beats": warp.residual_ms(beats, found, RATE),
           "before_kicks": warp.kick_drift_ms(before["kicks"], RATE, x.shape[0],
                                              tmap.bpm, steady=False)}
    if check:
        warped_parts = {name: warp.stretch(parts[name], RATE, tmap, engine)
                        for name in ("drums", "bass")}
        after = md.measure(out["audio"], warped_parts, RATE, tmap.bpm)
        out["after"] = after
        if "failed" not in after:
            a_beats, a_found, a_phase, _ = warp.drop_off_beats(
                after["beats"], after["found"], after["kicks"], after["period"], RATE,
                after["phase"])
            out["after_bars"] = warp.bar_drift_ms(a_beats, a_found, a_phase, RATE)
            out["after_beats"] = warp.residual_ms(a_beats, a_found, RATE)
            out["after_kicks"] = warp.kick_drift_ms(after["kicks"], RATE, tmap.length_out,
                                                    tmap.bpm, steady=True)
    return out


def describe(r: dict, name: str) -> str:
    if "failed" in r:
        return f"{name}\n    not warped: {r['failed']}"
    m, b = r["map"], r["before"]
    lines = [name,
             f"    steady tempo  {m.bpm:.2f} BPM   (drummer {b['min_bpm']:.1f} to "
             f"{b['max_bpm']:.1f}, spread {_pct(b['spread_pct'])})",
             f"    pinned        {m.source.size} anchors of {m.anchors_offered} found"
             + (f", {m.dropped} dropped for stretching over the limit" if m.dropped else "")
             + f"; largest stretch {m.worst_stretch() * 100:.1f}%",
             f"    length        {m.length_in / RATE:.1f} s -> {m.length_out / RATE:.1f} s"]
    if r.get("off_beats"):
        lines.append(f"    off-beat      {r['off_beats']} beats the follower took on the off-beat, "
                     "not pinned")
    lines.append(f"    kicks off one tempo       before {_ms(r['before_kicks'])}")
    if "after_kicks" in r:
        lines.append(f"                              after  {_ms(r['after_kicks'])}"
                     f"   <- the check that does not lean on the beat-follower")
    lines.append(f"    bar lines off one tempo   before {_ms(r['before_bars'])}")
    if "after_bars" in r:
        a = r["after"]
        lines += [f"                              after  {_ms(r['after_bars'])}",
                  f"    every beat off one tempo  before {_ms(r['before_beats'])}",
                  f"                              after  {_ms(r['after_beats'])}",
                  f"    tempo spread after        {_pct(a['spread_pct'])} "
                  f"({a['min_bpm']:.1f} to {a['max_bpm']:.1f})"]
    elif "after" in r:
        lines.append(f"    check: beats not found again on the warped drums ({r['after']['failed']})")
    return "\n".join(lines)


def warp_files(paths: list[Path], out_dir: Path, mode: str,
               max_stretch: float | None, backend: str = "demucs",
               cache: Path = stems.SHARED_CACHE,
               engine: str = warp.DEFAULT_ENGINE, label: str = "") -> int:
    from loudnesslab import decode, write
    decode.require_tools()
    if not warp.have_engine(engine):
        print({"rubberband": "rubberband is not installed: brew install rubberband",
               "signalsmith": "clang++ is not installed: xcode-select --install"}[engine],
              file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    files = [f for p in paths for f in (decode.find_audio(p) if p.is_dir() else [p])]
    for path in files:
        try:
            x = decode.decode(path, RATE)
            parts, _ = md.parts_for(x, backend, cache)
            tag, _ = decode.tempo_with_source(path)
            r = warp_track(x, parts, tag, mode, max_stretch, engine=engine)
            if "failed" not in r:
                suffix = {"feel": "steady, feel kept", "beats": "steady, every beat",
                          "bars": "steady bar lines"}[mode]
                written = write.write(out_dir / f"{path.stem} ({suffix}{label})", r["audio"],
                                      RATE, source=path, keep_markers=False)
                r["written"] = written
        except Exception as e:  # one bad file is not a failed run
            r = {"failed": f"{type(e).__name__}: {e}"}
        print(describe(r, path.name)
              + (f"\n    written       {r['written']}" if "written" in r else "") + "\n",
              flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="+", type=Path, help="folders or tracks")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--mode", default="feel", choices=warp.MODES,
                        help="feel: drift out, push and pull kept (default); "
                             "beats: every beat straight; bars: bar lines only")
    parser.add_argument("--engine", default=warp.DEFAULT_ENGINE, choices=warp.ENGINES,
                        help="signalsmith (MIT, the default) or rubberband (GPL)")
    parser.add_argument("--label", default="",
                        help="added to the copy's name, e.g. ', rubberband'")
    parser.add_argument("--max-stretch", type=float, default=None,
                        help="largest stretch between anchors (default 0.08 bars, 0.16 beats)")
    parser.add_argument("--backend", default="demucs", choices=stems.BACKENDS)
    parser.add_argument("--cache", type=Path, default=stems.SHARED_CACHE)
    args = parser.parse_args()
    return warp_files(args.paths, args.out, args.mode, args.max_stretch,
                      args.backend, args.cache, args.engine, args.label)


if __name__ == "__main__":
    sys.exit(main())
