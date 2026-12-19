"""Command line entry point."""

from __future__ import annotations

import argparse
import csv
import json
import os

import numpy as np
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import (__version__, analyze, apply_gain, bs1770, db, declip, decode,
               air, body, expand, intro, mp3gain, mud, outro, profiles, render, replace,
               report, stemmix, stems, subbass, write)


def _progress_printer(start: float):
    def show(done: int, total: int, result: dict) -> None:
        elapsed = time.monotonic() - start
        rate = done / elapsed if elapsed > 0 else 0
        remaining = (total - done) / rate if rate > 0 else 0
        status = result["track"]["status"]
        mark = "." if status == "ok" else "!"
        name = Path(result["track"]["path"]).name
        sys.stderr.write(
            f"\r[{done}/{total}] {mark} {rate:4.1f}/s  eta {remaining / 60:5.1f}m  "
            f"{name[:48]:<48s}")
        sys.stderr.flush()
        if status != "ok":
            sys.stderr.write(f"\n  {name}: {result['track']['error']}\n")
    return show


def _progress_json(phase: str = "measure"):
    """One JSON object per line on stdout, for a caller that is not a person.

    The human printer writes to stderr with carriage returns, which is right
    for a terminal and useless to anything trying to drive a progress bar.
    This is the same information, parseable: a UI reads a line, updates, and
    never has to guess at a rewritten line or a partial write.
    """
    def show(done: int, total: int, result: dict) -> None:
        track = result["track"]
        sys.stdout.write(json.dumps({
            "event": "progress",
            "phase": phase,
            "done": done,
            "total": total,
            "name": Path(track["path"]).name,
            "path": track["path"],
            "status": track["status"],
            "error": track.get("error"),
        }) + "\n")
        sys.stdout.flush()
    return show


def cmd_analyze(args: argparse.Namespace) -> int:
    start = time.monotonic()
    porcelain = getattr(args, "porcelain", False)
    if porcelain:
        reporter = _progress_json()
    elif args.quiet:
        reporter = None
    else:
        reporter = _progress_printer(start)

    counts = analyze.run(
        roots=args.path, db_path=args.db, jobs=args.jobs,
        force=args.force, limit=args.limit, progress=reporter,
    )
    if porcelain:
        sys.stdout.write(json.dumps({
            "event": "done",
            "seconds": round(time.monotonic() - start, 3),
            **counts,
        }) + "\n")
        sys.stdout.flush()
        return 0
    if not args.quiet:
        sys.stderr.write("\n")
    elapsed = time.monotonic() - start
    print(f"found {counts['found']}  "
          f"skipped {counts['skipped']} (already current)  "
          f"analysed {counts['analysed']}  errors {counts['errors']}  "
          f"in {elapsed / 60:.1f} min")
    if counts["errors"]:
        print(f"run `loudness-lab report errors --db {args.db}` for details")
    return 0


def reference_folder(wanted: str | None) -> Path | None:
    """The reference as a folder on disk, when it is given as one: a full
    path, as the app's "Other..." passes a chosen folder. None for a
    folder label ("100 Hits - The New Romantics (2011)/Disc 4")."""
    text = (wanted or "").strip()
    if not text.startswith(("/", "~")):
        return None
    return Path(os.path.expanduser(text)).resolve() if text else None


def _references(args) -> list[str]:
    """Every reference folder asked for: `--reference` and each
    `--reference-folder`, in order, blanks and repeats dropped."""
    out = []
    for item in [getattr(args, "reference", None), *(getattr(args, "references", None) or [])]:
        text = (item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _reference_curve_of(conn, wanted: list[str], bands=report.LOW_SHAPE_BANDS
                        ) -> tuple[str | None, dict, str | None]:
    """(name, curve, the first reference that matched nothing): the target
    pooled over every reference folder -- each track in any of them counts
    once, so a folder of 200 tracks weighs more than one of 20, as it
    should. One that matches nothing stops the run, named: silently
    pooling the rest would size every track against a target nobody chose."""
    pooled: dict = {}
    names = []
    for item in wanted:
        name, values = _reference_values(conn, item, bands)
        if name is None:
            return None, {}, item
        names.append(name)
        for band, found in values.items():
            pooled.setdefault(band, []).extend(found)
    curve = {b: float(np.median(pooled[b])) for b in bands if pooled.get(b)}
    return " + ".join(names), curve, None


def _reference_values(conn, wanted: str, bands) -> tuple[str | None, dict]:
    """(name, {band: [each track's value]}) for one reference folder.

    Low bands for the sub stage, top bands for air -- same query, same
    resolution of which folder "the reference" names, different slice of
    the spectrum.

    `wanted` is a folder on disk (a full path) or a folder label. A path
    takes every measured track under it, subfolders included; it used to
    be matched against the labels, which have no leading "/", so a chosen
    folder never matched (2026-09-27: "New Music 2026-09-23 matched none").
    A label names one folder -- or, if it names a folder whose tracks are
    all in subfolders, all of them together, where it used to match
    "several" and give up. Two albums' "CD1" are never pooled.
    """
    folder = reference_folder(wanted)
    if folder is not None:
        base = str(folder).rstrip(os.sep)
        like = (base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                + os.sep + "%")
        rows = conn.execute(
            "SELECT b.band_hz, b.shape_db FROM bands b JOIN tracks t "
            "ON t.id = b.track_id WHERE t.status = 'ok' "
            "AND b.shape_db IS NOT NULL AND t.path LIKE ? ESCAPE '\\'",
            (like,)).fetchall()
        values: dict = {}
        for row in rows:
            if row["band_hz"] in bands:
                values.setdefault(row["band_hz"], []).append(row["shape_db"])
        return (base, values) if values else (None, {})
    matrix_bands, shape = report._band_matrix(conn, "shape_db", group_by="folder")
    name = report.resolve_reference(shape, wanted)
    if name is not None:
        groups = [name]
    else:
        key = wanted.strip().strip("/").lower()
        parents = {}
        for g in shape:
            padded = "/" + g.lower() + "/"
            at = padded.find("/" + key + "/")
            if at >= 0:
                parents.setdefault(padded[:at + len(key) + 2], []).append(g)
        groups = next(iter(parents.values())) if len(parents) == 1 else []
        name = wanted.strip() if groups else None
    if name is None:
        return None, {}
    values = {b: [v for g in groups for v in shape[g].get(b, [])] for b in bands}
    return name, {b: v for b, v in values.items() if v}


def _reference_curve(conn, wanted: str,
                     bands=report.LOW_SHAPE_BANDS) -> tuple[str | None, dict]:
    """Median shape of the one folder named by `wanted`, over `bands`."""
    name, curve, missing = _reference_curve_of(conn, [wanted], bands)
    return (None, {}) if missing is not None else (name, curve)


def _auto_amount(conn, path: str, curve: dict, cap: float,
                 bands=report.LOW_SHAPE_BANDS,
                 offset: float = 0.0,
                 clip_excess: bool = False) -> tuple[float, str | None]:
    """How much this track is short of the reference over `bands`, and
    whether it can take it.

    `offset` is added to the shortfall before anything else: the
    "More or less than the reference" control, for a record that by ear
    wants a little more than matching the reference gives it (Blue Monday,
    "more like +3 dB"). Still capped at `cap`.

    `clip_excess` counts a band ABOVE the reference as level with it rather
    than as a surplus that pays off the other bands' shortfall. The sub
    asks for it: 80s synth-pop with a deep bass line sits ~11 dB over the
    reference at 31.5 Hz and ~3 dB under it at 50-63 Hz, where the kick is,
    and the plain mean called that "already there" -- 46 of a 50-track 80s
    batch (2026-10-12) got no sub, Yazoo at -4.4 dB. A bass note at 31 Hz
    does not fill a kick at 63; clipped, 44 of the 50 got some, median
    +1.7 dB."""
    rows = conn.execute(
        "SELECT b.band_hz, b.shape_db FROM bands b "
        "JOIN tracks t ON t.id = b.track_id WHERE t.path = ? "
        f"AND b.band_hz IN ({', '.join(str(b) for b in bands)})",
        (path,)).fetchall()
    deficits = []
    for row in rows:
        target = curve.get(row["band_hz"])
        if target is None or row["shape_db"] is None:
            continue
        deficit = target - row["shape_db"]
        deficits.append(max(deficit, 0.0) if clip_excess else deficit)
    if not deficits:
        return 0.0, "no band data"
    shortfall = float(np.mean(deficits)) + offset
    if shortfall <= 0.5:
        return 0.0, f"already within {shortfall:.1f} dB of the reference"
    return min(shortfall, cap), None


def _air_for(args: argparse.Namespace, conn, path: str, top_curve: dict) -> float:
    """The air one track gets.

    With --auto the --air figure is a ceiling and each track gets its own
    shortfall against the reference over the top octave, 16-20 kHz, as the
    sub does -- unless
    --air-fixed, which gives every track the figure as set. Without it, a
    folder brighter than the reference gets no air at any setting: the 1988
    folder, 4.56 dB brighter, got none on every track.
    """
    if args.air <= 0 or args.air_fixed or not (args.auto and top_curve):
        return args.air
    amount, _ = _auto_amount(conn, path, top_curve, args.air,
                             bands=report.AIR_SHAPE_BANDS)
    return amount


def _body_for(args: argparse.Namespace, conn, path: str, body_curve: dict
              ) -> tuple[float, str | None]:
    """The body lift one track gets, and why. With --auto, --body is a
    ceiling and each track gets what its 63-160 Hz sits UNDER the
    reference, a band over it not paying off one under (as the sub).
    Without it, --body as set."""
    if args.body <= 0:
        return 0.0, None
    if not (args.auto and body_curve):
        return args.body, None
    amount, why = _auto_amount(conn, path, body_curve, args.body,
                               bands=report.BODY_SHAPE_BANDS, clip_excess=True)
    if why is not None:
        why = f"63-160 Hz {why}: no body"
    return amount, why


def _mud_for(args: argparse.Namespace, conn, path: str, mud_curve: dict
             ) -> tuple[float, str | None]:
    """The mud cut one track gets, and why. With --auto, --mud is a
    ceiling and each track gets what its 200-400 Hz sits ABOVE the
    reference -- the sub's shortfall turned round. Without it, --mud as
    set."""
    if args.mud <= 0:
        return 0.0, None
    if not (args.auto and mud_curve):
        return args.mud, None
    rows = conn.execute(
        "SELECT b.band_hz, b.shape_db FROM bands b JOIN tracks t "
        "ON t.id = b.track_id WHERE t.path = ? AND b.band_hz IN "
        f"({', '.join(str(b) for b in report.MUD_SHAPE_BANDS)})", (path,)).fetchall()
    over = [row["shape_db"] - mud_curve[row["band_hz"]] for row in rows
            if row["shape_db"] is not None and row["band_hz"] in mud_curve]
    if not over:
        return 0.0, "no band data for the mud cut"
    excess = float(np.mean(over))
    if excess <= 0.5:
        return 0.0, (f"200-400 Hz already within {excess:+.1f} dB of the "
                     f"reference: no mud cut")
    return min(excess, args.mud), None


def _level_to_target(audio, args, measured: dict):
    """Bring the finished audio to the profile's level. Returns the audio,
    the gain applied, and the resulting true peak.

    Scaling a float buffer is exact, so nothing is lost doing this here
    rather than in a separate pass -- and a separate pass is not available
    anyway, since the lossless gain writer works only on MP3.
    """
    value = measured.get(args.estimator)
    if value is None:
        return audio, 0.0, measured.get("true_peak_dbtp", float("nan"))
    wanted = args.target - value
    peak = measured.get("true_peak_dbtp")
    if peak is not None and peak + wanted > args.peak_ceiling:
        wanted = args.peak_ceiling - peak
    levelled = (audio * (10 ** (wanted / 20))).astype(audio.dtype)
    return levelled, wanted, bs1770.measure(levelled)["true_peak_dbtp"]


def _variant(kind: str, path: Path, label: str, audio) -> dict:
    """One playable rendering of a track, with what the player needs to line
    it up against the others and monitor it fairly."""
    measured = bs1770.measure(audio)
    return {
        "kind": kind, "label": label, "path": str(path),
        "seconds": round(audio.shape[0] / decode.TARGET_RATE, 4),
        "lufs_i": measured["lufs_i"], "s_p95": measured["s_p95"],
        "true_peak_dbtp": measured["true_peak_dbtp"],
    }


DEVICES = {"mps": "the Mac's graphics chip", "cuda": "the graphics card",
           "cpu": "the processor"}


def _timing(results: list[dict], workers: int, seconds: float,
            separating: dict | None, held_back: bool = False) -> str | None:
    """Where a processing run's time went, in words: separating (one track
    at a time, in this process) against processing (`workers` at a time),
    and which one the run waited on. The two overlap, so the slower one
    sets the pace -- and speeding up the other buys nothing."""
    worked = [r["seconds"] for r in results
              if r.get("seconds") is not None and r["status"] != "skipped"]
    if not worked:
        return None
    lines = [f"  Time: {seconds / 60:.1f} min for {len(results)} track(s), "
             f"{seconds / max(1, len(results)):.0f} s a track overall."]
    each = sum(worked) / len(worked)
    lines.append(f"  Processing: {each:.0f} s a track, {workers} at a time "
                 f"-- {each / workers:.0f} s a track of the run.")
    peaks = [r["peak_gb"] for r in results if r.get("peak_gb")]
    memory = render.physical_memory_gb()
    if peaks and memory:
        needed = max(peaks) * workers
        lines.append(f"  Memory: up to {max(peaks):.1f} GB a track, "
                     f"{workers} at a time, on a machine with {memory:.0f} GB.")
        if held_back:
            lines.append("  Long tracks were given room: fewer at a time "
                         "while one ran.")
        elif needed + render.RESERVE_GB > memory:
            lines.append("  That is more than fits beside the system and "
                         "Demucs, so it will have been swapping to disk, "
                         "which slows everything. Fewer at a time would be "
                         "faster.")
    if separating and separating["separated"]:
        split = separating["separate_s"] / separating["separated"]
        where = " and ".join(DEVICES.get(d, d) for d in sorted(separating["devices"]))
        before = separating["done"] - separating["separated"]
        lines.append(f"  Separating: {split:.0f} s a track on {where}, "
                     f"{separating['separated']} track(s)"
                     + (f"; {before} were separated before." if before > 0
                        else "."))
        if stems.gpu_failure():
            lines.append(f"  The graphics chip failed and was given up on "
                         f"for this run: {stems.gpu_failure()}")
        pace = each / workers
        if split > 1.2 * pace:
            lines.append("  Separating set the pace: processing waited on it. "
                         "A second run over these tracks separates nothing.")
        elif pace > 1.2 * split:
            lines.append("  Processing set the pace, not separating.")
        else:
            lines.append("  The two kept pace with each other.")
    return "\n".join(lines)


def _separator(jobs: list[dict], cache_dir: Path, porcelain: bool,
               quiet: bool, keep_full: bool = False):
    """The per-track separation step, as a function the pool pipeline
    calls on each job just before handing it to a worker (render.run's
    `prepare`), so Demucs works on the next track while the workers
    process the ones already done.

    Here in the parent, one track at a time, rather than in the workers:
    each worker would load its own copy of the model, and Demucs on a
    twelve-minute extended mix holds a gigabyte or so while it works. What
    is kept is only what kick detection reads (see `stems.py`), filed
    under the decoded audio, so a second run over the same folder finds
    every track already done.

    With `keep_full` (`--keep-stems`) the four stems a track is separated
    into are kept whole too, for the Stem Mix (`stems.keep_full`), and
    `state["kept"]` collects the audio key of every track whose stems are
    kept -- separated now, or kept already -- so the run can remove the
    rest. A track separated in an earlier run is not separated again only
    to keep its stems: that would make every re-run cost a minute a track.

    A track that cannot be separated is not failed here. The job carries
    the reason, and the worker skips the sub on it and says why -- the
    de-clipping and dynamics it may also want still happen.

    Progress: `phase: "separate"` events, counted, until the first track
    comes back processed (`processing_started`); after that they carry no
    count, so the one progress bar follows processing rather than jumping
    between the two. A failure is reported either way.
    """
    def kicks(job):
        return job.get("stem_kicks") and float(job["amount"]) > 0

    def guide(job):
        return job.get("air_stems") and float(job.get("air", 0.0)) > 0

    wanted = [job for job in jobs
              if job.get("skip") is None and (kicks(job) or guide(job) or job.get("steady"))]
    ids = {id(job) for job in wanted}
    state = {"done": 0, "processing_started": False,
             # For the run's timing line: time spent separating, on how
             # many tracks, and where.
             "separated": 0, "separate_s": 0.0, "devices": set(),
             "kept": set()}

    def prepare(job):
        if id(job) not in ids:
            return
        state["done"] += 1
        status, reason = "ok", None
        try:
            audio = decode.decode(Path(job["path"]))
            # Steadying the tempo reads the drum and bass parts too.
            if stems.has_kick_source(cache_dir, audio, guide=True,
                                     report=bool(job.get("bass_sub") or job.get("steady"))):
                reason = "already separated"
                if keep_full and stems.has_full(cache_dir, audio):
                    state["kept"].add(stems.audio_key(audio))
            else:
                # Keep everything anything reads: separating is the cost.
                # The guide, and the kick report's parts, so checking this
                # folder in the report later separates nothing.
                started = time.monotonic()
                parts = stems.separate(audio, decode.TARGET_RATE, "demucs")
                state["separate_s"] += time.monotonic() - started
                state["separated"] += 1
                state["devices"].add(stems.last_device.get("name", "?"))
                stems.store_kick_source(cache_dir, audio, decode.TARGET_RATE,
                                        parts["drums"],
                                        [parts["vocals"], parts["other"]],
                                        bass=parts["bass"])
                if keep_full:
                    stems.keep_full(cache_dir, audio, decode.TARGET_RATE, parts)
                    state["kept"].add(stems.audio_key(audio))
                # Demucs' graphics-chip cache is gigabytes after a long
                # track, held beside the workers unless handed back.
                del parts
                intro.release_memory()
        except Exception as exc:  # per track, like every other stage
            status = "error"
            reason = f"{type(exc).__name__}: {exc}"[:300]
            job["stem_error"] = reason
        if porcelain:
            event = {"event": "progress", "phase": "separate",
                     "name": job["name"], "path": job["path"],
                     "status": status, "reason": reason}
            if not state["processing_started"]:
                event.update(done=state["done"], total=len(wanted))
            _emit(event)
        elif not quiet:
            sys.stderr.write(f"\r  separating {state['done']}/{len(wanted)}  "
                             f"{job['name'][:50]:<50s}")
            if state["done"] == len(wanted):
                sys.stderr.write("\n")
            sys.stderr.flush()

    prepare.state = state
    return prepare


def _separate_for_kicks(jobs: list[dict], cache_dir: Path, porcelain: bool,
                        quiet: bool) -> None:
    """Every job's separation step in turn, with nothing overlapping it."""
    prepare = _separator(jobs, cache_dir, porcelain, quiet)
    for job in jobs:
        prepare(job)


def _replace_originals(manifest: list, out, porcelain: bool):
    """Swap each processed track into its original's place, originals kept
    in one dated batch. The manifest then points at where the processed
    file now is. (the batch folder, how many were swapped)."""
    batch = replace.new_batch()
    swapped = 0
    for track in manifest:
        variant = next((v for v in track["variants"]
                        if v["kind"] == "processed"), None)
        if variant is None:
            continue
        done, message = replace.replace(Path(track["source"]),
                                        Path(variant["path"]), batch)
        if done:
            swapped += 1
            variant["path"] = track["source"]
            track["replaced"] = True
        else:
            line = f"  {track['name']}: {message}"
            out(line)
            if porcelain:
                _emit({"event": "note", "message": line.strip()})
    if swapped:
        line = (f"  {swapped} original(s) replaced. The originals are kept in "
                f"{batch} -- 'Restore Originals' puts them back.")
        out(line)
        if porcelain:
            _emit({"event": "note", "message": line.strip()})
    return batch, swapped


def cmd_intro(args: argparse.Namespace) -> int:
    """Intro edits: a cold-start track given an intro made from itself.

    Writes copies into --out (default ~/Music/LoudnessLab/Intro Edits);
    the originals are never touched. Separating the song is the slow part,
    about half a minute a track, and it is done once however many lengths
    are asked for.
    """
    if args.serve:
        return _serve_intro(args)
    files: list[Path] = []
    for path in args.path:
        files += decode.find_audio(path) if path.is_dir() else [path]
    if not files:
        sys.stderr.write("error: no audio files found\n")
        return 2
    out_dir = args.out or intro.default_out_dir()
    loop_bars = args.loop_bars
    bad = [b for b in args.bars if b % loop_bars]
    if bad:
        sys.stderr.write(f"error: {', '.join(map(str, bad))} bars is not a whole "
                         f"number of {loop_bars}-bar loops; change --loop-bars\n")
        return 2

    failed = 0
    for index, source in enumerate(files, 1):
        try:
            if args.json:
                print(json.dumps({"event": "file", "name": source.name,
                                  "path": str(source), "index": index,
                                  "total": len(files)}), flush=True)
            else:
                sys.stderr.write(f"{source.name}: separating...\n")
            a = intro.prepare(source, bpm=args.bpm, downbeat_s=args.downbeat,
                              separator=args.separator)
            if args.source_bar is not None:
                chosen = [intro.source_at(a, args.source_bar, loop_bars, args.join_bar)]
            else:
                chosen = intro.candidates(a, loop_bars, count=5, join_bar=args.join_bar)
            if not chosen:
                raise ValueError("the track is too short to take a loop from")
            if args.list_sources:
                _print_sources(source, a, chosen, args.json)
                continue
            lead_in = None
            if args.lead_in:
                found = intro.suggest_lead_in(
                    a, a.suggested_join_bar if args.join_bar is None else args.join_bar)
                lead_in = found[0] if found else None
            for bars in args.bars:
                audio, info = intro.render(a, bars, chosen[0], loop_bars,
                                           args.join_bar, lead_in, args.style)
                target = intro.write_intro(a, source, audio, bars, out_dir,
                                           args.format)
                info.update(source=str(source), output=str(target))
                if args.json:
                    print(json.dumps({"event": "intro", **info}), flush=True)
                else:
                    print(f"{target}")
                    print(f"  {bars} bars at {info['bpm']:.2f} BPM "
                          f"({info['seconds_of_intro']:.1f} s), looping bars "
                          f"{info['source_bar']}-{info['source_bar'] + loop_bars - 1}"
                          f" after the join ({info['source_seconds']:.1f} s in)")
                    for note in info["warnings"]:
                        print(f"  NOTE: {note}")
        except Exception as exc:                   # noqa: BLE001 - one bad file
            failed += 1                            # must not end a batch
            sys.stderr.write(f"error: {source.name}: {exc}\n")
            if args.json:
                print(json.dumps({"event": "error", "path": str(source),
                                  "name": source.name, "message": str(exc)}),
                      flush=True)
    return 1 if failed else 0


def _print_sources(source: Path, a, chosen, as_json: bool) -> None:
    """`--list-sources` for `intro` and `outro`: the best stretches to loop."""
    if as_json:
        print(json.dumps({"event": "sources", "path": str(source), "name": source.name,
                          "sources": [intro.source_fields(s) for s in chosen]}), flush=True)
        return
    print(source.name)
    for rank, s in enumerate(chosen):
        seconds = int(round(s.seconds))
        vocal = "no vocal" if s.vocal_free else f"vocal {s.vocal_db:+.0f} dB"
        print(f"  {'best' if rank == 0 else '    '}  bar {s.bar:<4} {seconds // 60}:{seconds % 60:02d} in  "
              f"{vocal}  repeats {s.repeat:.2f}")


def cmd_outro(args: argparse.Namespace) -> int:
    """Outro edits: a track that ends cold, or fades out, given an outro made
    from itself. The mirror of `intro`: the original is kept up to a bar line
    where its groove ends and a loop of its own instrumental runs from there.

    Writes copies into --out (default ~/Music/LoudnessLab/Outro Edits); the
    originals are never touched. (The app talks to `intro --serve`, which
    answers outro requests too; this is the one-shot form.)
    """
    files: list[Path] = []
    for path in args.path:
        files += decode.find_audio(path) if path.is_dir() else [path]
    if not files:
        sys.stderr.write("error: no audio files found\n")
        return 2
    out_dir = args.out or outro.default_out_dir()
    loop_bars = args.loop_bars
    bad = [b for b in args.bars if b % loop_bars]
    if bad:
        sys.stderr.write(f"error: {', '.join(map(str, bad))} bars is not a whole "
                         f"number of {loop_bars}-bar loops; change --loop-bars\n")
        return 2

    failed = 0
    for index, source in enumerate(files, 1):
        try:
            if args.json:
                print(json.dumps({"event": "file", "name": source.name,
                                  "path": str(source), "index": index,
                                  "total": len(files)}), flush=True)
            else:
                sys.stderr.write(f"{source.name}: separating...\n")
            a = intro.prepare(source, bpm=args.bpm, downbeat_s=args.downbeat,
                              separator=args.separator)
            if args.source_bar is not None:
                chosen = [outro.source_at(a, args.source_bar, loop_bars, args.exit_bar)]
            else:
                chosen = outro.candidates(a, loop_bars, count=5, exit_bar=args.exit_bar)
            if not chosen:
                raise ValueError("the track is too short to take a loop from")
            if args.list_sources:
                _print_sources(source, a, chosen, args.json)
                continue
            for bars in args.bars:
                audio, info = outro.render(a, bars, chosen[0], loop_bars,
                                           args.exit_bar, args.style,
                                           fade_bars=args.fade_bars)
                target = outro.write_outro(a, source, audio, bars, out_dir, args.format)
                info.update(source=str(source), output=str(target))
                if args.json:
                    print(json.dumps({"event": "outro", **info}), flush=True)
                else:
                    print(f"{target}")
                    print(f"  {bars} bars at {info['bpm']:.2f} BPM "
                          f"({info['seconds_of_outro']:.1f} s) after bar {info['exit_bar']} "
                          f"({info['exit_seconds']:.1f} s in), looping bars "
                          f"{info['source_bar']}-{info['source_bar'] + loop_bars - 1}")
                    for note in info["warnings"]:
                        print(f"  NOTE: {note}")
        except Exception as exc:                   # noqa: BLE001 - one bad file
            failed += 1                            # must not end a batch
            sys.stderr.write(f"error: {source.name}: {exc}\n")
            if args.json:
                print(json.dumps({"event": "error", "path": str(source),
                                  "name": source.name, "message": str(exc)}),
                      flush=True)
    return 1 if failed else 0


def _serve_intro(args: argparse.Namespace) -> int:
    """`intro --serve`: JSON requests on stdin, JSON events on stdout, one
    track kept in memory between them (see `intro.Session`), let go after
    sitting idle (see `intro.serve`)."""
    session = intro.Session(out_dir=args.out)

    def emit(event: dict) -> None:
        print(json.dumps(event), flush=True)

    try:
        source = intro.FdLines(sys.stdin.fileno())
    except (AttributeError, ValueError, OSError):      # not a real descriptor (a test)
        source = intro.IterLines(sys.stdin)
    intro.serve(session, source, emit,
                release_after=args.idle_release or None,
                exit_after=args.idle_exit or None)
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    """Put a batch of replaced originals back where they were."""
    restored, problems = replace.restore(args.batch)
    for problem in problems:
        print(f"  {problem}")
    print(f"  {restored} original(s) restored from {args.batch}.")
    if restored:
        print("  The processed files that stood in their place are in its "
              "'undone' folder.")
    return 1 if problems else 0


def _selected_rows(conn, selected: list[str], roots: list[Path],
                   match: list[str] | None) -> list[dict]:
    """The ticked tracks, for a run that measures nothing first, as the
    selection query gives them: those under `roots`, matching `match`,
    with artist, title and BPM from the database where the track was
    measured before and from its tags where not. In the order ticked: with
    nothing sized from the spectrum, the order changes nothing a track
    gets. `conn` holds the `chosen` table of the selection."""
    bases = [str(root).rstrip(os.sep) for root in roots]
    paths = [p for p in dict.fromkeys(selected)
             if any(p == b or p.startswith(b + os.sep) for b in bases)
             and Path(p).is_file()]
    known = {row["path"]: dict(row) for row in conn.execute(
        "SELECT path, artist, title, bpm, duration_s FROM tracks "
        "WHERE status = 'ok' AND path IN (SELECT path FROM chosen)")}

    def tags(path: str) -> dict:
        # A file ffprobe cannot read is the render's to report, as it
        # would any other failure.
        try:
            meta = decode.probe(Path(path))
        except Exception:
            meta = {}
        return {"path": path, "artist": meta.get("artist"),
                "title": meta.get("title"), "bpm": meta.get("bpm"),
                "duration_s": meta.get("duration_s")}

    missing = [p for p in paths if p not in known]
    # ffprobe is a process a file: several at once.
    with ThreadPoolExecutor(max_workers=8) as pool:
        known.update(zip(missing, pool.map(tags, missing)))
    rows = [known[p] for p in paths]
    if match:
        wanted = [m.lower() for m in match]
        rows = [r for r in rows if any(
            w in (r["artist"] or "").lower() or w in (r["title"] or "").lower()
            or w in r["path"].lower() for w in wanted)]
    return rows


def _write_manifest(path: Path, args: argparse.Namespace,
                    tracks: list) -> None:
    """A record of the run that a player can read.

    Every variant of a track is written from the SAME decode at the same
    rate, so they are sample-aligned with each other by construction and a
    player can switch between them mid-bar without seeking. That property is
    the reason this file exists; a player given an original MP3 and a
    processed FLAC would have to find the encoder delay itself.
    """
    payload = {
        "version": 1,
        "rate": decode.TARGET_RATE,
        "aligned": True,
        "settings": {key: getattr(args, key) for key in profiles.FIELDS
                     if key != "description" and hasattr(args, key)},
        "profile": args.profile,
        "tracks": tracks,
    }
    path.write_text(json.dumps(payload, indent=2, default=str))


def _policy_preview(outcomes: list) -> str:
    """What the policy does across the library, folder by folder.

    Per-track rows say what happens to a track. This says what happens to a
    library, which is what makes a policy something you can agree to in
    advance rather than audit afterwards.
    """
    if not outcomes:
        return "  Nothing to summarise."
    grouped: dict = {}
    for folder, amount, reason in outcomes:
        bucket = grouped.setdefault(folder, {"sub": [], "none": 0, "gated": 0})
        if amount is not None and amount > 0:
            bucket["sub"].append(amount)
        elif reason and "barely moves" in reason:
            bucket["gated"] += 1
        else:
            bucket["none"] += 1

    width = max(10, min(38, max(len(f) for f in grouped)))
    lines = ["POLICY PREVIEW  (what the sub does, folder by folder)",
             "-" * 78,
             f"  {'folder'.ljust(width)}{'n':>5}{'level only':>12}{'sub':>6}"
             f"{'gated':>7}{'median':>8}{'max':>7}"]
    for folder in sorted(grouped):
        bucket = grouped[folder]
        subs = bucket["sub"]
        total = len(subs) + bucket["none"] + bucket["gated"]
        median = f"{float(np.median(subs)):+.1f}" if subs else "-"
        largest = f"{max(subs):+.1f}" if subs else "-"
        lines.append(f"  {folder[-width:]:<{width}}{total:>5}{bucket['none']:>12}"
                     f"{len(subs):>6}{bucket['gated']:>7}{median:>8}{largest:>7}")
    lines += ["",
              "  'level only' is a track already at the reference, so it needs no",
              "  sub -- it may still have had range, attack or air work, which",
              "  is the table above. 'gated' is one whose sub octave holds a floor",
              "  rather",
              "  than a bassline. Neither is a failure; both are the policy",
              "  declining to act, which is most of what a good policy does."]
    return "\n".join(lines)


def _label(args: argparse.Namespace, amount: float | None = None) -> str:
    parts = []
    if getattr(args, "declip", None):
        parts.append("declipped")
    amount = args.amount if amount is None else amount
    if amount > 0:
        parts.append(f"sub{amount:+.1f}dB")
    if args.punch > 0:
        parts.append(f"punch{args.punch:+.0f}dB")
    return " ".join(parts) or "unchanged"


def _settings(args: argparse.Namespace) -> dict | None:
    """Merge profile and flags, or print the reason it cannot be done."""
    try:
        available = profiles.load(args.profiles)
        settings = profiles.resolve(available, args.profile)
    except profiles.ProfileError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return None
    for key in profiles.FIELDS:
        if key == "description":
            continue
        if hasattr(args, key):
            setattr(args, key, profiles.setting(getattr(args, key), settings, key))
    return settings


def cmd_profiles(args: argparse.Namespace) -> int:
    try:
        print(profiles.describe(profiles.load(args.profiles)))
    except profiles.ProfileError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    return 0


def _emit(payload: dict) -> None:
    """One JSON object on stdout, flushed, for a caller that is not a person."""
    sys.stdout.write(json.dumps(payload, default=str) + "\n")
    sys.stdout.flush()


def _identity(artist: str | None, title: str | None, path: str) -> str:
    """What makes two rows the same record.

    Artist and title, with case, punctuation and spacing thrown away,
    because "Earth, Wind & Fire - Let's Groove" and "Earth Wind and Fire -
    Lets Groove" are the same song off two compilations. An untagged file
    falls back to its own path, which is unique -- so a track with no tags
    is never mistaken for another track with no tags.
    """
    if not (artist or title):
        return path
    joined = f"{artist or ''}\x1f{title or ''}".lower()
    return "".join(c for c in joined if c.isalnum() or c == "\x1f")


def _pair(before: float | None, after: float | None) -> str:
    """"6.2>9.0" in seven characters, or the one figure there is.

    Two numbers in one column because the pair is the point: a range or a
    crest that did not move says the stage declined, and a column showing
    only the result cannot tell that from one that never needed to act.
    """
    if before is None:
        return "-"
    if after is None:
        return f"{before:.1f}"
    return f"{before:.1f}>{after:.1f}"


def _resident_stems(paths: list[str], out_dir: Path, fmt: str) -> set[str]:
    """The names (lowercased, no extension) of the files in `paths` that
    live in `out_dir` with the extension `fmt` writes -- the ones an output
    of the same name would be written over."""
    try:
        folder = out_dir.resolve()
    except OSError:
        return set()
    ext = "." + write.extension(fmt)
    return {Path(p).stem.lower() for p in paths
            if Path(p).suffix.lower() == ext and Path(p).resolve().parent == folder}


def _clear_of(stem: str, resident: set[str]) -> str:
    """`stem`, or "<stem> (levelled)" where an output under `stem` would
    be written over a track this run is reading."""
    return f"{stem} (levelled)" if stem.lower() in resident else stem


def _unique_stem(stem: str, folder: str, taken: set[str]) -> str:
    """A name no other track in this batch will write to.

    Everything lands in one output folder, and a library of compilations is
    full of files called "01 Track". Two of those would have written to the
    same path, one over the other, and the run would have reported both as
    written -- a silent loss of exactly the kind this project exists to
    avoid. The folder they came from is the natural way to tell them apart,
    and a counter after that, because two folders can share a label too.
    """
    candidate = stem
    if candidate.lower() in taken and folder:
        candidate = f"{stem} ({Path(folder).name or folder})"
    suffix = 2
    while candidate.lower() in taken:
        candidate = f"{stem} ({suffix})"
        suffix += 1
    taken.add(candidate.lower())
    return candidate


def cmd_subbass(args: argparse.Namespace) -> int:
    """PROTOTYPE: kick-synchronised sub-bass, for listening to.

    Lossy and irreversible, unlike everything else here, so it writes into
    a separate folder and picks the tracks that measure thinnest rather
    than processing everything.
    """
    porcelain = getattr(args, "porcelain", False)

    def out(line: str = "") -> None:
        """Human output, silenced under --porcelain.

        Nothing but JSON may reach stdout there: one unparseable line and
        the caller driving the progress bar is finished.
        """
        if not porcelain:
            print(line)

    def fail(message: str, code: int = 2) -> int:
        if porcelain:
            _emit({"event": "error", "message": message})
        else:
            print(message)
        return code

    if _settings(args) is None:
        return 2
    if (not args.auto and args.amount <= 0 and args.punch <= 0
            and not args.declip and args.target_lra <= 0
            and args.transient <= 0 and args.air <= 0
            and getattr(args, "mud", 0) <= 0 and getattr(args, "body", 0) <= 0
            and not args.no_compare and not getattr(args, "stem_mix", None)
            and not getattr(args, "stem_preview", None)):
        # Nothing but levelling. A comparison would be a pair of identical
        # files, since A is level-matched to B, so write the levelled track
        # alone. This used to refuse and point at the gain command, but
        # that works only on MP3: a FLAC, WAV or AAC library had no way to
        # be brought to the target at all.
        out("Only levelling is on, so there is nothing to compare: writing "
            f"each track at {args.target:+.1f} ({args.estimator}).")
        args.no_compare = True
    if getattr(args, "replace_originals", False):
        # The one place processing touches originals, so it has to be
        # asked for twice and cannot be asked for by accident: a finished
        # track at its level (not a comparison's B) and no
        # dry run, which would swap nothing and look as if it had.
        if not args.yes:
            return fail("error: --replace-originals moves every original it "
                        "replaces into ~/Music/LoudnessLab/Replaced "
                        "originals; add --yes to go ahead.")
        if not args.no_compare:
            return fail("error: --replace-originals needs --no-compare: a "
                        "comparison's B is a listening copy, named as one "
                        "and without a level tag.")
        if args.dry_run:
            return fail("error: --replace-originals and --dry-run together "
                        "would replace nothing.")
    wanted_references = _references(args)
    if args.auto and not wanted_references:
        return fail("error: --auto needs a reference corpus. Give --reference, "
                    "or set it in the profile.")
    if args.steady and not getattr(args, "stem_mix", None):
        from . import warp
        if "demucs" not in stems.available():
            return fail("error: steadying the tempo reads the drum part, which "
                        "needs Demucs, not installed here.\nDouble-click "
                        "'Measure Kick Detection.command' once to install it, or "
                        "run: .venv/bin/pip install demucs")
        if not warp.have_engine(warp.DEFAULT_ENGINE):
            return fail("error: steadying the tempo needs clang++ to build its "
                        "stretcher once. Run: xcode-select --install")
    if (args.stem_kicks or (args.air_stems and args.air > 0)) \
            and not getattr(args, "stem_mix", None) \
            and "demucs" not in stems.available():
        return fail("error: the drum stem and the air guide need Demucs, which "
                    "is not installed here.\nDouble-click "
                    "'Measure Kick Detection.command' once to install it, or "
                    "run: .venv/bin/pip install demucs")
    if args.format not in write.FORMATS:
        # argparse already restricts this. The guard is for a caller that
        # built the namespace itself: without it the first worker raises,
        # and the run reports a per-track failure on every track instead of
        # one sentence about the setting.
        return fail(f"error: unknown format {args.format!r}; one of "
                    f"{', '.join(write.FORMATS)}")
    database = args.db or (Path("scans") / f"{_slug(args.path[0])}.db")
    database.parent.mkdir(parents=True, exist_ok=True)
    out_dir = args.out or Path("subbass-preview")

    # The app's ticked list: paths, one per line. A file rather than a flag
    # per track because a batch is hundreds of them, and a file is also
    # what a caller already has.
    selected: list[str] | None = None
    if args.select:
        try:
            selected = [line for line in args.select.read_text().splitlines()
                        if line.strip()]
        except OSError as exc:
            return fail(f"error: could not read --select {args.select}: {exc}")
        if not selected:
            return fail(f"error: --select {args.select} lists no tracks.")

    stem_preview = getattr(args, "stem_preview", None)
    stem_choice = None
    if stem_preview or getattr(args, "stem_mix", None):
        # One track, by ear: the app's Stem Mix (stemmix.py).
        if selected is None or len(set(selected)) != 1:
            return fail("error: --stem-preview and --stem-mix work on one "
                        "track; give it with --select.")
        if stem_preview and "demucs" not in stems.available():
            return fail("error: the stem mix needs Demucs, which is not "
                        "installed here.\nDouble-click 'Measure Kick "
                        "Detection.command' once to install it, or run: "
                        ".venv/bin/pip install demucs")
        if getattr(args, "stem_mix", None):
            try:
                stem_choice = json.loads(args.stem_mix.read_text())
                stemmix.read_info(Path(stem_choice["bundle"]))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return fail(f"error: could not read the stem mix "
                            f"{args.stem_mix}: {exc}")

    start = time.monotonic()
    if porcelain:
        reporter = _progress_json("measure")
    elif args.quiet:
        reporter = None
    else:
        reporter = _progress_printer(start)
    # With a selection, measure the selected tracks and nothing else. The
    # folders still scope the processing below, but a host that ticked one
    # track out of a 5,000-track library should not wait for all 5,000 to be
    # measured first. Not under --auto: a reference named by label is one of
    # the folders given, and its numbers have to be current.
    narrow = selected is not None and not args.auto
    roots = [Path(p) for p in selected] if narrow else list(args.path)
    # A reference given as a folder is measured too, if it is not one of
    # the folders being processed -- it only has to be in the library, and
    # choosing a new one should not first need a separate Measure. Only
    # measured: the processing scope below is still `args.path`.
    for wanted in (wanted_references if args.auto else []):
        chosen = reference_folder(wanted)
        if chosen is None:
            continue
        if not chosen.is_dir():
            return fail(f"--auto needs a reference folder; {str(chosen)!r} "
                        f"is not a folder on this Mac.")
        if not any(chosen == Path(r).resolve() or Path(r).resolve() in chosen.parents
                   for r in roots):
            roots.append(chosen)
    # Nothing sized from a reference -- no --auto -- means nothing is read
    # from the measurements but each track's tags: the levelling takes the
    # track's level from the render's own decode. So a selection skips the
    # measure pass, which is a decode and a full loudness and spectrum
    # reading a track, the render's own over again (2026-11-01: 11-19 s of
    # a 7.7-minute track's ~60). The tracks are worked through as ticked.
    # Not when --limit cuts the selection: which tracks make the cut is the
    # thinnest-first order the app's queue shows, and that comes from the
    # measurements -- the ticked list arrives sorted by path, so cutting it
    # unmeasured took the first N alphabetically instead.
    cut = args.limit is not None and args.limit < len(set(selected or ()))
    unmeasured = selected is not None and not args.auto and not cut
    if unmeasured:
        counts = {"found": len(selected), "skipped": len(selected),
                  "analysed": 0, "errors": 0}
    else:
        counts = analyze.run(roots=roots, db_path=database, jobs=args.jobs,
                             progress=reporter)
    if porcelain:
        _emit({"event": "measured",
               "seconds": round(time.monotonic() - start, 3), **counts})
    elif not args.quiet:
        sys.stderr.write("\n")

    conn = db.connect(database)
    try:
        bands = ", ".join(str(b) for b in report.LOW_SHAPE_BANDS)
        # Restrict to the folders actually named. The database is shared --
        # the reference corpus has to live in it too -- so without this the
        # selection ranged over every track it held and happily processed
        # records from albums the command never mentioned.
        scope, params = [], []
        for root in args.path:
            base = str(root).rstrip(os.sep)
            scope.append("(t.path = ? OR t.path LIKE ?)")
            params += [base, base + os.sep + "%"]
        clause = " AND (" + " OR ".join(scope) + ")" if scope else ""
        if args.match:
            tests = []
            for pattern in args.match:
                like = f"%{pattern.lower()}%"
                tests.append("(LOWER(COALESCE(t.artist, '')) LIKE ? "
                             "OR LOWER(COALESCE(t.title, '')) LIKE ? "
                             "OR LOWER(t.path) LIKE ?)")
                params += [like, like, like]
            clause += " AND (" + " OR ".join(tests) + ")"
        if selected is not None:
            # A temporary table rather than an IN list: a batch can be
            # thousands of tracks and SQLite has a cap on bound variables
            # that a long enough list walks straight into.
            conn.execute("CREATE TEMP TABLE chosen (path TEXT PRIMARY KEY)")
            conn.executemany("INSERT OR IGNORE INTO chosen VALUES (?)",
                             [(p,) for p in selected])
            clause += " AND t.path IN (SELECT path FROM chosen)"
        rows = conn.execute(
            f"SELECT t.path, t.artist, t.title, t.bpm, t.duration_s, AVG(b.shape_db) AS low "
            f"FROM tracks t JOIN bands b ON b.track_id = t.id "
            f"WHERE t.status = 'ok' AND b.band_hz IN ({bands}) "
            f"AND b.shape_db IS NOT NULL{clause} "
            f"GROUP BY t.id ORDER BY low ASC LIMIT ?", (*params, args.limit)
        ).fetchall()
        in_scope = conn.execute(
            "SELECT COUNT(*) FROM tracks t WHERE t.status = 'ok'"
            + (" AND (" + " OR ".join(scope) + ")" if scope else ""),
            [v for root in args.path
             for v in (str(root).rstrip(os.sep),
                       str(root).rstrip(os.sep) + os.sep + "%")]).fetchone()[0]
        analysed = in_scope
        if unmeasured:
            rows = _selected_rows(conn, selected, args.path, args.match)[:args.limit]
            analysed = len(rows)
        reference_name, curve = (None, {})
        top_curve = {}
        if args.auto:
            reference_name, curve, missing = _reference_curve_of(
                conn, wanted_references)
            if missing is not None:
                if reference_folder(missing) is not None:
                    return fail(
                        f"--auto needs a reference folder; "
                        f"{missing.strip()!r} has no measured tracks "
                        f"in it -- no audio files, or none could be read.")
                return fail(
                    f"--auto needs a reference folder; {missing!r} "
                    f"matched none (or matched several).\nName one of the "
                    f"folders that report lowend --by folder lists.")
            if args.air > 0 and not args.air_fixed:
                # Same idea as the sub's shortfall, over the band air is
                # measured in: --air becomes the ceiling per track gets
                # sized up to, rather than a flat amount every track gets
                # regardless of how much brighter the reference already is.
                _, top_curve, _ = _reference_curve_of(
                    conn, wanted_references, bands=report.AIR_SHAPE_BANDS)
        mud_curve = {}
        if args.auto and args.mud > 0:
            _, mud_curve, _ = _reference_curve_of(
                conn, wanted_references, bands=report.MUD_SHAPE_BANDS)
        body_curve = {}
        if args.auto and args.body > 0:
            _, body_curve, _ = _reference_curve_of(
                conn, wanted_references, bands=report.BODY_SHAPE_BANDS)
        amounts = {}
        air_amounts = {}
        mud_amounts = {row["path"]: _mud_for(args, conn, row["path"], mud_curve)
                       for row in rows}
        body_amounts = {row["path"]: _body_for(args, conn, row["path"], body_curve)
                        for row in rows}
        if args.auto:
            for row in rows:
                amounts[row["path"]] = _auto_amount(conn, row["path"], curve,
                                                    args.max_amount,
                                                    offset=args.sub_offset,
                                                    clip_excess=True)
                air_amounts[row["path"]] = (
                    _air_for(args, conn, row["path"], top_curve), None)
    finally:
        conn.close()
    if not rows:
        if args.match:
            return fail(
                f"no track matched {', '.join(repr(m) for m in args.match)} "
                f"among {analysed} analysed.\nMatching is a case-insensitive "
                f"substring of the artist, title or path.", 1)
        return fail("nothing analysed to work from", 1)

    labels = report._folder_labels([r["path"] for r in rows])
    jobs, duplicates = [], 0
    seen: set[str] = set()
    taken: set[str] = set()
    # Names of the tracks that already sit in the output folder, in the
    # output's format. Their output would be written over them: the file
    # being read, gone with no copy kept, and its tags with it -- they are
    # read off the source after the encode, by when it is the new file
    # (2026-11-01: 37 files in ~/Music/LoudnessLab, picked up again from
    # there, came out with no tags at all). Any track whose output would
    # take one of these names writes beside it instead.
    resident = _resident_stems([r["path"] for r in rows], out_dir, args.format)
    for row in rows:
        # The same record twice in one batch is one decode, one encode and
        # one lossy generation wasted -- and two files in the output that
        # differ only by which compilation they came off. A library of
        # disco compilations is mostly the same forty songs, so this is the
        # normal case rather than an odd one.
        #
        # Not when replacing originals, though: then every copy IS the
        # library, and the copy skipped stays at its old level while its
        # twin is levelled -- the one that plays is as likely to be either.
        # 2026-11-14: four songs left 2-3 dB hot on Extreme SSD because a
        # Downloads copy came first in the batch.
        if args.skip_duplicates and not getattr(args, "replace_originals", False):
            key = _identity(row["artist"], row["title"], row["path"])
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
        amount, skip = amounts.get(row["path"], (args.amount, None))
        air_amount, _ = air_amounts.get(row["path"], (args.air, None))
        mud_amount, mud_note = mud_amounts.get(row["path"], (0.0, None))
        body_amount, body_note = body_amounts.get(row["path"], (0.0, None))
        # Why the sub got what it got, kept even when air un-skips the
        # track below: it used to be dropped there, and a track already
        # at the reference showed "+0.00 dB" with no reason (Mary Jane
        # Girls, Basement Jaxx, 2026-09-27).
        sub_note = skip
        # `skip` short-circuits the whole track in render.one() -- right,
        # back when the sub was the only thing --auto could size, wrong
        # now that air is a second one. A track can easily be fine on bass
        # and still short on top end; skipping it there would silently
        # skip air too, on tracks air auto-sizing exists to help.
        if air_amount > 0 or mud_amount > 0 or body_amount > 0:
            skip = None
        # Nor is the sub the only thing a track is processed for. A run
        # that writes finished tracks levels every one of them last
        # (render.py), and de-clipping, range and transients are sized per
        # track as they run: skipping here left a track the sub had no use
        # for at its old level, beside the rest at the target (2026-11-02).
        if ((args.no_compare and not args.dry_run) or args.declip
                or args.target_lra > 0 or args.transient > 0 or args.steady):
            skip = None
        name = " - ".join(p for p in (row["artist"], row["title"]) if p) \
            or Path(row["path"]).stem
        jobs.append({
            "path": row["path"], "name": name, "seconds": row["duration_s"],
            "stem": _unique_stem(_clear_of(Path(row["path"]).stem, resident),
                                 labels.get(row["path"], ""), taken),
            "folder": labels.get(row["path"], "(root)"),
            "amount": amount, "skip": skip, "sub_note": sub_note,
            "label": _label(args, amount),
            "freq": args.freq, "decay": args.decay,
            "punch": args.punch, "punch_decay": args.punch_decay,
            "declip": bool(args.declip), "declip_max": args.declip_max,
            "min_activity": args.min_activity,
            "target_lra": args.target_lra,
            "max_attenuation": args.max_attenuation,
            "transient": args.transient, "min_crest": args.min_crest,
            "air": air_amount, "air_tune": args.air_tune,
            "mud": mud_amount, "mud_note": mud_note,
            "body": body_amount, "body_note": body_note,
            "stem_kicks": bool(args.stem_kicks), "bpm": row["bpm"],
            "steady": bool(args.steady),
            "bass_sub": bool(args.stem_kicks and args.bass_sub),
            "air_stems": bool(args.air_stems),
            "stem_cache": str(args.stem_cache or database.parent / "stem-cache"),
            "target": args.target, "estimator": args.estimator,
            "peak_ceiling": args.peak_ceiling, "peak_limit": args.peak_limit,
            "compare": not args.no_compare, "dry_run": bool(args.dry_run),
            "out_dir": str(out_dir), "fmt": args.format,
        })
    if not jobs:
        return fail("every selected track was a duplicate of another in the "
                    "same batch", 1)

    if stem_preview:
        # Prepared, not processed: the layers the app plays, and nothing in
        # the output folder.
        job = {**jobs[0], "bass_sub": bool(args.bass_sub)}
        if porcelain:
            _emit({"event": "progress", "phase": "separate", "done": 0,
                   "total": 1, "name": job["name"], "path": job["path"]})
        try:
            info = stemmix.prepare(
                job, stem_preview,
                step=(lambda message: _emit({"event": "stem_step", "message": message}))
                if porcelain else (lambda message: out(f"  {message}")))
        except Exception as exc:
            return fail(f"error: could not prepare the stem mix: "
                        f"{type(exc).__name__}: {exc}"[:500], 1)
        if porcelain:
            _emit({"event": "stem_preview", "out": str(stem_preview),
                   "name": job["name"], "path": job["path"],
                   "seconds": round(time.monotonic() - start, 3)})
        else:
            out(f"stem mix prepared in {stem_preview} "
                f"({len(info['files'])} layers, {info['seconds']:.0f} s)")
        return 0
    if stem_choice is not None:
        for job in jobs:
            # What was chosen by ear, in place of what the settings would
            # size: the sub and air are the bundle's layers at the chosen
            # amounts, and nothing is separated again.
            job.update(stem_mix=stem_choice, stem_mix_file=str(args.stem_mix),
                       skip=None, stem_kicks=False,
                       bass_sub=False, air_stems=False,
                       amount=float(stem_choice.get("sub_db", 0.0)),
                       air=float(stem_choice.get("air_db", 0.0)),
                       label=_label(args, float(stem_choice.get("sub_db", 0.0)))
                       .replace("unchanged", "").strip() + " stem mix")
            job["label"] = job["label"].strip()

    if porcelain:
        # `selected` is what the app reads; `total` is kept for anything
        # already reading that. The app showed "0 track(s) to process" on
        # every run until this carried both.
        _emit({"event": "selected", "total": len(jobs), "selected": len(jobs),
               "analysed": analysed,
               "duplicates": duplicates, "reference": reference_name,
               "format": write.label(args.format), "out": str(out_dir)})
    out(f"{len(rows)} of {analysed} track(s) under the given path(s) selected"
        + (" by --match" if args.match else ""))
    if duplicates:
        out(f"  {duplicates} duplicate(s) skipped -- same artist and title "
            f"already in this batch.")
    if args.auto:
        out(f"reference: {reference_name}")
    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
    if args.profile:
        out(f"profile: {args.profile}")
    heading = ((f"sub=auto (per track"
                + (f", {args.sub_offset:+.1f} dB over the reference"
                   if args.sub_offset else "") + ")") if args.auto
               else f"sub={args.amount:+.1f} dB")
    air_heading = ((f"air<=+{args.air:.0f} dB (per track)"
                    if args.auto and not args.air_fixed
                    else f"air+{args.air:.0f} dB")
                   + (" following vocals and instruments" if args.air_stems else ""))
    out(f"KICK PROTOTYPE  {heading} in "
        f"{subbass.SUB_LOW_HZ:.0f}-{subbass.SUB_HIGH_HZ:.0f} Hz  "
        f"punch={args.punch:+.1f} dB in "
        f"{subbass.PUNCH_LOW_HZ / 1000:.0f}-{subbass.PUNCH_HIGH_HZ / 1000:.0f} kHz"
        + (f"  declip<={args.declip_max:.0f} dB" if args.declip else "")
        + (f"  range->{args.target_lra:.0f} LU" if args.target_lra > 0 else "")
        + (f"  attack+{args.transient:.0f} dB" if args.transient > 0 else "")
        + (f"  {air_heading} from {args.air_tune / 1000:.1f}k"
           if args.air > 0 else "")
        + ("  kicks from the drum stem" if args.stem_kicks else "")
        + (", and the bassline" if args.stem_kicks and args.bass_sub else ""))
    out("=" * 104)
    out("  Lossy and irreversible, unlike the gain pass. Originals are never")
    out(f"  touched; these are new {write.label(args.format)} files to "
        f"listen to and compare.")
    out()
    if not args.summary_only:
        out("  'shape' is the mean 1/3-octave level relative to the track's own")
        out("  broadband, in the same units as report lowend, so it can be read")
        out("  against the correction curve. 'added' is the energy put into the")
        out("  octave; the two differ because one is a mean of decibels and the")
        out("  other a sum of energies.")
    if not args.summary_only and args.declip:
        out()
        out("  'clips' is how many runs of clipped samples were arced back over,")
        out("  and 'lift' the median height those restored peaks gained -- over the")
        out("  runs, not over the file's own peak, which on an MP3 of a clipped")
        out("  master is set by codec overshoot and hardly moves. The lift is not a")
        out("  volume increase: it is headroom the levelling takes straight back")
        out("  out. De-clipping runs FIRST, on the file as it arrived.")
    workers = args.jobs or render.default_jobs()
    if workers > 1:
        # Before the table, not after: this used to go to stderr as the
        # work started, which on a terminal put it between the column
        # headings and the first row.
        out(f"  {workers} tracks at a time.")
    if not args.summary_only:
        out()
        out(f"  {'artist / title':<40s}{'kicks/min':>10s}{'shape was':>11s}"
            f"{'now':>8s}{'added':>8s}{'trim':>7s}{'dBTP':>7s}"
            f"{'match':>8s}{'limit':>7s}{'snap':>7s}"
            + (f"{'clips':>7s}{'lift':>7s}" if args.declip else "")
            + (f"{'LRA':>10s}" if args.target_lra > 0 else "")
            + (f"{'crest':>10s}" if args.transient > 0 else "")
            + (f"{'air':>7s}" if args.air > 0 else ""))

    blank = (f"{'':>10}{'':>11}{'':>8}{'':>8}{'':>7}{'':>7}{'':>8}{'':>7}{'':>7}"
             + (f"{'':>7}{'':>7}" if args.declip else "")
             + (f"{'':>10}" if args.target_lra > 0 else "")
             + (f"{'':>10}" if args.transient > 0 else "")
             + (f"{'':>7}" if args.air > 0 else ""))

    def report_one(done: int, total: int, result: dict) -> None:
        if porcelain:
            _emit({"event": "progress", "phase": "process",
                   "done": done, "total": total,
                   "name": result["name"], "path": result["path"],
                   "status": result["status"],
                   "reason": result.get("reason"),
                   "sub_db": result.get("applied_db"),
                   "clips_restored": (result.get("clip") or {}).get("restored"),
                   "lra_before": (result.get("range") or {}).get("lra_before"),
                   "lra_after": (result.get("range") or {}).get("lra_after"),
                   "crest_before": (result.get("transient") or {}).get("crest_before"),
                   "crest_after": (result.get("transient") or {}).get("crest_after"),
                   "air_db": (result.get("air") or {}).get("measured_db"),
                   "limit_db": (result.get("limit") or {}).get("reduction_db"),
                   "mud_db": (result.get("mud") or {}).get("measured_db"),
                   "body_db": (result.get("body") or {}).get("measured_db")})
            return
        if result["status"] == "error":
            print(f"  {result['name'][:39]:<40s}  FAILED: {result['reason']}")
        elif result["status"] == "skipped":
            print(f"  {result['name'][:39]:<40s}{blank}  {result['reason']}")
        elif not args.summary_only:
            note = "" if result["reason"] is None else f"  {result['reason']}"
            clip = result.get("clip") or {"restored": 0, "lift_db": 0.0}
            ranged = result.get("range") or {}
            shaped = result.get("transient") or {}
            print(f"  {result['name'][:39]:<40s}"
                  f"{result['kicks_per_minute']:>10.0f}"
                  f"{result['shape_before']:>11.1f}{result['shape_after']:>8.1f}"
                  f"{result['applied_db']:>+8.2f}{result['safety_trim_db']:>+7.2f}"
                  f"{result['peak_dbtp']:>+7.2f}{result['match_db']:>+8.2f}"
                  f"{-(result.get('limit') or {}).get('reduction_db', 0.0):>+7.2f}"
                  f"{result['snap_db']:>+7.2f}"
                  + (f"{clip['restored']:>7d}{clip['lift_db']:>+7.2f}"
                     if args.declip else "")
                  + (f"{_pair(ranged.get('lra_before'), ranged.get('lra_after')):>10s}"
                     if args.target_lra > 0 else "")
                  + (f"{_pair(shaped.get('crest_before'), shaped.get('crest_after')):>10s}"
                     if args.transient > 0 else "")
                  + (f"{(result.get('air') or {}).get('measured_db', 0.0):>+7.2f}"
                     if args.air > 0 else "")
                  + note)

    prepare = None
    if stem_choice is None and (args.stem_kicks or (args.air_stems and args.air > 0)
                                or args.steady):
        prepare = _separator(jobs, Path(jobs[0]["stem_cache"]), porcelain,
                             args.quiet,
                             keep_full=bool(getattr(args, "keep_stems", False) and not args.dry_run))

        def reported(done, total, result, _report=report_one, _state=prepare.state):
            _state["processing_started"] = True
            _report(done, total, result)
    started_processing = time.monotonic()
    results = render.run(jobs, workers=workers,
                         progress=reported if prepare else report_one,
                         prepare=prepare)
    timing = _timing(results, workers, time.monotonic() - started_processing,
                     prepare.state if prepare else None,
                     held_back=workers > 1 and len(jobs) > 1 and any(
                         render.job_gb(j) > render.WORKER_GB for j in jobs))

    written = sum(1 for r in results if r["status"] == "ok")
    outcomes = [(r["folder"], r["amount"], r.get("reason") if r["status"] != "ok"
                 else None) for r in results]
    clips = [r["clip"] for r in results
             if r["status"] == "ok" and r.get("clip") is not None]
    ranges = [r["range"] for r in results
              if r.get("range") and r["status"] != "error"]
    shapes = [r["transient"] for r in results
              if r.get("transient") and r["status"] != "error"]
    airs = [r["air"] for r in results
            if r.get("air") and r["status"] != "error"]
    manifest = [r["manifest"] for r in results if r.get("manifest")]

    out()
    if args.declip:
        out(declip.summarise(clips))
        out()
    if args.target_lra > 0 or args.transient > 0:
        out(expand.summarise(ranges if args.target_lra > 0 else [],
                             shapes if args.transient > 0 else []))
        out()
    if args.air > 0:
        out(air.summarise(airs))
        out()
    out(_policy_preview(outcomes))
    out()
    if timing:
        out(timing)
        out()
        if porcelain:
            _emit({"event": "note", "message": timing})
    if getattr(args, "keep_stems", False) and not args.dry_run and stem_choice is None and jobs:
        # Only the latest run's stems are kept: about 100 MB a track.
        stems.prune_full(Path(jobs[0]["stem_cache"]),
                         prepare.state["kept"] if prepare else set())
    manifest_path = None
    if args.dry_run:
        out(f"  DRY RUN -- nothing written. {written} track(s) would be "
            f"processed.")
        if porcelain:
            _emit({"event": "done", "dry_run": True, "written": 0,
                   "selected": len(jobs), "out": str(out_dir),
                   "errors": sum(1 for r in results if r["status"] == "error"),
                   "seconds": round(time.monotonic() - start, 3)})
        return 0
    replaced_in = None
    if getattr(args, "replace_originals", False) and manifest:
        replaced_in, swapped = _replace_originals(manifest, out, porcelain)
        if not swapped:
            replaced_in = None
    if manifest:
        manifest_path = out_dir / "manifest.json"
        _write_manifest(manifest_path, args, manifest)
    if porcelain:
        _emit({"event": "done", "written": written,
               "replaced_in": str(replaced_in) if replaced_in else None, "selected": len(jobs),
               "skipped": sum(1 for r in results if r["status"] == "skipped"),
               "errors": sum(1 for r in results if r["status"] == "error"),
               "manifest": str(manifest_path) if manifest_path else None,
               "out": str(out_dir),
               "seconds": round(time.monotonic() - start, 3)})
        return 0
    kind = write.label(args.format)
    if args.no_compare:
        out(f"  {written} file(s) written to {out_dir}/ as {kind}, levelled to "
            f"{args.target:+.1f} on {args.estimator}.")
        out("  That levelling happens here because the gain command cannot "
            "do it:")
        out("  global_gain exists only in an MP3 bitstream.")
    else:
        out(f"  {written} pair(s) written to {out_dir}/ as {kind}: 'A original'")
        out(f"  and 'B sub'. B is the finished track, levelled to "
            f"{args.target:+.1f} on {args.estimator};")
        out("  A is the original LEVEL-MATCHED to it, so the comparison is")
        out("  about the sound and not about which is louder. 'match' is")
        out("  B's levelling gain.")
        out()
        out("  Knowing which is which biases you. Have someone else shuffle")
        out("  the names, or at least listen to B first on half of them.")
    out("  Listen against the originals before deciding this is worth a")
    out("  generation. Re-run the level pass afterwards: adding energy moves")
    out("  loudness, so whatever happens last has to be the levelling.")
    return 0



def cmd_gain(args: argparse.Namespace) -> int:
    """Lossless gain. Dry run unless --apply is given.

    Analyses anything not already measured, so pointing this at a folder is
    enough -- no separate scan step, and no database path to keep in step
    with it.
    """
    settings = _settings(args)
    if settings is None:
        return 2
    if settings.get("declip"):
        # A silent no-op is the failure mode this project keeps guarding
        # against: the profile says declip, the gain pass cannot, and without
        # this the library comes out levelled and still clipped.
        print("NOTE: this profile asks for de-clipping, which the gain pass "
              "cannot do.")
        print("  Lossless gain moves global_gain in the bitstream and never "
              "touches a sample,")
        print("  so a restored peak has nowhere to live. De-clipping needs a "
              "decode:")
        print(f"  ./loudness-lab subbass <path> --profile "
              f"{args.profile or 'the same profile'} --declip --no-compare")
        print("  Levelling below is unaffected and still correct.")
        print()
    if args.in_place and args.out:
        sys.stderr.write("error: choose --out or --in-place, not both\n")
        return 2
    out_dir = None if args.in_place else (args.out or Path("gained"))
    database = args.db or (
        Path("scans") / f"{_slug(args.path[0])}.db" if args.path
        else Path("library.db"))
    database.parent.mkdir(parents=True, exist_ok=True)

    if args.path and not args.undo and not args.no_analyze:
        start = time.monotonic()
        counts = analyze.run(
            roots=args.path, db_path=database, jobs=args.jobs,
            progress=None if args.quiet else _progress_printer(start))
        if not args.quiet:
            sys.stderr.write("\n")
        if counts["analysed"] or counts["errors"]:
            print(f"measured {counts['analysed']} new file(s), "
                  f"{counts['skipped']} already current, "
                  f"{counts['errors']} error(s)")
            print()

    conn = db.connect(database)
    try:
        if args.undo:
            counts = apply_gain.undo(conn, args.path or None)
            print(f"undone {counts['undone']}  failed {counts['failed']}  "
                  f"skipped {counts['skipped']}")
            return 1 if counts["failed"] else 0

        proposals = apply_gain.propose(conn, args.path, args.estimator,
                                       args.target, out_dir,
                                       peak_ceiling=args.peak_ceiling)
        if not proposals:
            print("no .mp3 files found under those paths")
            return 1

        unsupported = apply_gain.unsupported_audio(args.path)
        usable = [p for p in proposals if p.ok]
        blocked = [p for p in proposals if not p.ok]
        moving = [p for p in usable if p.plan.steps != 0]

        if args.profile:
            print(f"profile: {args.profile}")
        print(f"LOSSLESS GAIN  estimator={args.estimator}  "
              f"target={args.target:+.1f}  step={mp3gain.DB_PER_STEP:.3f} dB")
        print("=" * 100)
        print("  Rewrites global_gain in the audio frames. No decode, no re-encode,")
        print("  no generation loss. The ID3 region -- including Serato's GEOB cue")
        print("  points and beatgrids -- is copied through untouched.")
        print()
        print(f"  {'artist / title':<44s}{'now':>8s}{'want':>8s}"
              f"{'applied':>9s}{'off by':>8s}  note")
        for proposal in sorted(usable, key=lambda p: p.wanted_db)[:args.limit]:
            name = " - ".join(x for x in (proposal.artist, proposal.title) if x) \
                or proposal.path.name
            note = ""
            if proposal.peak_capped_from is not None:
                note = (f"held to {args.peak_ceiling:+.1f} dBTP "
                        f"(wanted {proposal.peak_capped_from:+.1f} dB)")
            if proposal.plan.clamped:
                note = (f"clamped at {proposal.plan.headroom_down_db:+.2f} dB "
                        f"by {proposal.plan.lowest_count} granule(s) at "
                        f"global_gain {proposal.plan.lowest_gain}")
            if proposal.plan.steps == 0:
                note = note or "already within half a step"
            print(f"  {name[:43]:<44s}{proposal.measured:8.1f}"
                  f"{proposal.wanted_db:+8.1f}{proposal.plan.applied_db:+9.2f}"
                  f"{proposal.residual_db:+8.2f}  {note}")
        if len(usable) > args.limit:
            print(f"  ... {len(usable) - args.limit} more")

        if usable:
            residuals = [abs(p.residual_db) for p in usable]
            print()
            print(f"  {len(moving)} of {len(usable)} files would change. "
                  f"Quantisation error: median "
                  f"{sorted(residuals)[len(residuals) // 2]:.2f} dB, "
                  f"worst {max(residuals):.2f} dB.")
            protected = sum(1 for p in usable if p.plan.protected_frames)
            if protected:
                print(f"  {protected} file(s) carry frame CRCs; those are "
                      f"recomputed on write.")
            capped = [p for p in usable if p.peak_capped_from is not None]
            if capped:
                print(f"  {len(capped)} file(s) held back by the "
                      f"{args.peak_ceiling:+.1f} dBTP ceiling rather than "
                      f"being pushed into clipping.")
            clamped = [p for p in usable if p.plan.clamped]
            if clamped:
                print(f"  {len(clamped)} file(s) clamped: a granule sits too "
                      f"close to global_gain 0 to shift the")
                print("  whole file uniformly. Empty granules are already "
                      "ignored, so these carry")
                print("  data. Attenuating only the rest would change the "
                      "track's own dynamics,")
                print("  which is the one thing this tool will not do.")
        if unsupported:
            total = sum(unsupported.values())
            listed = ", ".join(f"{suffix} x{count}" for suffix, count
                               in sorted(unsupported.items(), key=lambda kv: -kv[1]))
            print()
            print(f"  {total} audio file(s) are NOT mp3 and will be left "
                  f"untouched: {listed}")
            print("  The global_gain trick only exists in the MPEG Layer III")
            print("  bitstream. Levelling everything else while leaving these")
            print("  alone makes the library systematically uneven, so handle")
            print("  them separately before you rely on the result.")
        if blocked:
            print()
            print(f"  {len(blocked)} file(s) cannot be processed:")
            for proposal in blocked[:10]:
                print(f"    {proposal.path.name}: {proposal.problem}")

        if not args.apply:
            print()
            print("  DRY RUN -- nothing was written. Add --apply to write.")
            if out_dir is not None:
                print(f"  Output would go to: {out_dir}/")
            return 0

        if args.in_place and not args.yes:
            print()
            print("  --in-place rewrites your originals. It is reversible with")
            print("  `gain --undo`, but re-run with --yes to confirm.")
            return 2

        counts = apply_gain.apply(conn, proposals, in_place=args.in_place)
        print()
        print(f"written {counts['written']}  unchanged {counts['unchanged']}  "
              f"skipped {counts['skipped']}  failed {counts['failed']}")
        if counts["failed"]:
            for proposal in proposals:
                if proposal.problem and proposal.plan is not None:
                    print(f"  {proposal.path.name}: {proposal.problem}")
            return 1
        if not args.in_place:
            print(f"Originals untouched. Modified copies are in: {out_dir}/")
        else:
            print(f"Originals were rewritten. {database} is now the ONLY way")
            print("to undo this -- back it up before you need it.")
        print("Serato's stored auto-gain and waveform overview for these tracks")
        print("are now stale -- let it re-analyse them, and turn its own")
        print("auto-gain off if you want this tool to own loudness.")
        return 0
    finally:
        conn.close()


def _slug(path: Path) -> str:
    """A filesystem-safe name derived from a folder, for default outputs."""
    name = path.name or path.parent.name or "library"
    slug = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return (slug or "library")[:60]


def cmd_scan(args: argparse.Namespace) -> int:
    """Analyse a folder and print every report, in one command.

    Saves the same text to a file, because the reports are long and the whole
    point of them is to be read side by side and shared.
    """
    destination = args.db or Path("scans") / f"{_slug(args.path[0])}.db"
    transcript = args.out or destination.with_suffix(".txt")
    destination.parent.mkdir(parents=True, exist_ok=True)
    transcript.parent.mkdir(parents=True, exist_ok=True)

    start = time.monotonic()
    counts = analyze.run(
        roots=args.path, db_path=destination, jobs=args.jobs,
        force=args.force, limit=args.limit,
        progress=None if args.quiet else _progress_printer(start),
    )
    if not args.quiet:
        sys.stderr.write("\n")

    conn = db.connect(destination)
    try:
        sections = [
            f"SCAN  {', '.join(str(p) for p in args.path)}",
            f"      {counts['analysed']} analysed, {counts['skipped']} already "
            f"current, {counts['errors']} errors, in "
            f"{(time.monotonic() - start) / 60:.1f} min",
            "",
            report.loudness_report(conn),
            "",
            report.folders_report(conn),
            "",
            report.lowend_report(conn, reference=args.reference,
                                 group_by="folder"),
        ]
        if counts["errors"]:
            sections += ["", report.errors_report(conn)]
    finally:
        conn.close()

    text = "\n".join(sections)
    print(text)
    transcript.write_text(text + "\n")
    print(f"\nDatabase: {destination}")
    print(f"Reports:  {transcript}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    conn = db.connect(args.db)
    try:
        if args.kind == "loudness":
            print(report.loudness_report(conn))
        elif args.kind == "lowend":
            print(report.lowend_report(conn, reference=args.reference,
                                       group_by=args.by))
        elif args.kind == "folders":
            print(report.folders_report(conn))
        elif args.kind == "tracks":
            print(report.tracks_report(conn, estimator=args.estimator,
                                       target=args.target, limit=args.limit))
        else:
            print(report.errors_report(conn))
    finally:
        conn.close()
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    query = {
        "tracks": ("SELECT t.path, t.artist, t.title, t.album, t.year, t.genre, "
                   "t.bpm, t.musical_key, t.codec, t.source_channels, "
                   "t.bitrate_kbps, t.duration_s, l.* "
                   "FROM tracks t LEFT JOIN loudness l ON l.track_id = t.id "
                   "WHERE t.status = 'ok' ORDER BY t.path"),
        "bands": ("SELECT t.path, t.year, b.band_hz, b.ltas_db, b.shape_db, "
                  "b.p10_db, b.p90_db, b.side_mid_db "
                  "FROM bands b JOIN tracks t ON t.id = b.track_id "
                  "ORDER BY t.path, b.band_hz"),
    }[args.what]
    conn = db.connect(args.db)
    try:
        rows = conn.execute(query).fetchall()
        if not rows:
            print("nothing to export", file=sys.stderr)
            return 1
        with open(args.out, "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(rows[0].keys())
            writer.writerows(tuple(row) for row in rows)
        print(f"wrote {len(rows)} rows to {args.out}")
    finally:
        conn.close()
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """Check the environment, and optionally a library path, before a long run.

    Printing this is the fastest way to diagnose a machine I cannot see.
    """
    print(f"loudness-lab {__version__}")
    print()
    print("Environment")
    print(f"  python           {sys.version.split()[0]}  ({sys.executable})")
    in_venv = sys.prefix != sys.base_prefix
    print(f"  virtualenv       {'yes' if in_venv else 'no (using system python)'}")
    for module in ("numpy", "scipy"):
        try:
            print(f"  {module:<16} {__import__(module).__version__}")
        except ImportError:
            print(f"  {module:<16} MISSING -- run ./setup.sh")
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if path is None:
            print(f"  {tool:<16} MISSING -- brew install ffmpeg")
            continue
        version = subprocess.run([tool, "-version"], capture_output=True,
                                 text=True).stdout.split()[2]
        print(f"  {tool:<16} {version}  ({path})")
    print(f"  cpus             {os.cpu_count()}  "
          f"(default --jobs {analyze.default_jobs()})")

    if not args.path:
        print()
        print("Pass one or more folders to check them too:")
        print('  ./loudness-lab doctor "/Volumes/Card/Dance Music/Dance"')
        return 0

    worst = 0
    for index, path in enumerate(args.path):
        print()
        worst = max(worst, _doctor_library(path, first=(index == 0)))
    if len(args.path) > 1:
        print()
        print(f"To analyse all {len(args.path)} folders into one database:")
        quoted = " ".join(f'"{p}"' for p in args.path)
        print(f"  ./loudness-lab analyze {quoted} --db library.db")
    return worst


def _doctor_library(path: Path, first: bool = True) -> int:
    """Check one folder. Returns non-zero if it is unusable."""
    print(f"Library  {path}")
    if not path.exists():
        print("  NOT FOUND. If the path has spaces it needs quoting, and if "
              "it is an external\n  volume, check it is still mounted.")
        return 1
    if not os.access(path, os.R_OK):
        print("  EXISTS BUT IS NOT READABLE by this user.")
        return 1

    found = decode.survey(path)
    files = found["audio"]

    if found["single_file"]:
        print("  this is a single FILE, not a folder. Pass the folder that")
        print("  contains your music to analyse all of it.")
    if found["errors"]:
        print(f"  {len(found['errors'])} folder(s) could not be read:")
        for problem in found["errors"][:5]:
            print(f"    {problem}")
        print("  macOS may be withholding access: System Settings > Privacy &")
        print("  Security > Files and Folders (or Full Disk Access) for your")
        print("  terminal app.")

    if not files:
        print("  no audio files found under this path")
        if found["skipped"]:
            print("  but these other file types are present:")
            for suffix, count in sorted(found["skipped"].items(),
                                        key=lambda kv: -kv[1])[:10]:
                print(f"    {suffix:<8} {count}")
        print(f"  recognised audio types: {', '.join(sorted(decode.AUDIO_SUFFIXES))}")
        return 1

    counts, total = {}, 0
    for audio in files:
        counts[audio.suffix.lower()] = counts.get(audio.suffix.lower(), 0) + 1
        try:
            total += audio.stat().st_size
        except OSError:
            pass
    where = f" across {found['folders']} folders" if found["folders"] > 1 else ""
    print(f"  {len(files)} audio files{where}, {total / 1e9:.2f} GB")
    for suffix, count in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"    {suffix:<8} {count}")
    if found["skipped"]:
        ignored = sorted(found["skipped"].items(), key=lambda kv: -kv[1])[:6]
        print("  ignored (not recognised as audio): "
              + ", ".join(f"{suffix} x{count}" for suffix, count in ignored))

    # Only decode a probe file for the first folder; the point is to prove the
    # codec path works and estimate throughput, not to repeat it per folder.
    if not first:
        return 0

    print("  decoding ONE file as a check -- doctor does not analyse anything")
    probe_file = files[0]
    try:
        meta = decode.probe(probe_file)
        started = time.monotonic()
        samples = decode.decode(probe_file)
        elapsed = time.monotonic() - started
    except Exception as exc:
        print(f"    {probe_file.name}: FAILED: {exc}")
        return 1
    seconds = samples.shape[0] / decode.TARGET_RATE
    print(f"    {probe_file.name}")
    print(f"    ok: {meta['codec']}, {meta['source_channels']}ch, "
          f"{meta['source_rate']} Hz, {seconds / 60:.1f} min")
    if elapsed > 0:
        speed = seconds / elapsed
        minutes = len(files) * (seconds / speed) / analyze.default_jobs() / 60
        estimate = ("under a minute" if minutes < 1
                    else f"{minutes:.0f} min" if minutes < 90
                    else f"{minutes / 60:.1f} h")
        print(f"    decoded at {speed:.0f}x realtime; this folder is roughly "
              f"{estimate}")
        if speed < 20:
            print("    that is slow for a decode -- if this sits on an SD card "
                  "or network\n    volume, copying it to the internal disk "
                  "first will be much faster")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="loudness-lab",
        description="Measure a music library's loudness and low-end. Read-only: "
                    "this tool never writes to an audio file.")
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("analyze", help="analyse a folder into a database")
    run.add_argument("path", type=Path, nargs="+",
                     help="one or more files or folders to walk")
    run.add_argument("--db", type=Path, default=Path("library.db"))
    run.add_argument("--jobs", type=int, default=None,
                     help=f"worker processes (default: {analyze.default_jobs()} here)")
    run.add_argument("--force", action="store_true",
                     help="re-analyse files that are already current")
    run.add_argument("--limit", type=int, default=None,
                     help="stop after this many files, for a quick trial run")
    run.add_argument("--quiet", action="store_true")
    run.add_argument("--porcelain", action="store_true",
                     help="one JSON object per line on stdout, for the Mac "
                          "app rather than for reading")
    run.set_defaults(func=cmd_analyze)

    show = subparsers.add_parser("report", help="print a report")
    show.add_argument("kind",
                      choices=("loudness", "lowend", "folders", "tracks", "errors"))
    show.add_argument("--db", type=Path, default=Path("library.db"))
    show.add_argument("--estimator", default="s_p95", choices=report.ESTIMATORS,
                      help="tracks: which loudness statistic to normalise on")
    show.add_argument("--target", type=float, default=-14.0,
                      help="tracks: target level in LUFS")
    show.add_argument("--limit", type=int, default=40, help="tracks: rows to print")
    show.add_argument("--by", choices=("era", "folder"), default="era",
                      help="lowend: group by year-derived era (default) or by "
                           "the folder each track sits in. Use folder when the "
                           "library is compilations, whose year tags are "
                           "reissue dates")
    show.add_argument("--reference", default=report.REFERENCE_ERA,
                      help="lowend: the era or folder the others are measured "
                           "against; folders match on a unique substring")
    show.set_defaults(func=cmd_report)

    scan = subparsers.add_parser(
        "scan", help="analyse a folder and print every report in one command")
    scan.add_argument("path", type=Path, nargs="+",
                      help="one or more files or folders to walk")
    scan.add_argument("--db", type=Path, default=None,
                      help="default: scans/<folder-name>.db")
    scan.add_argument("--out", type=Path, default=None,
                      help="where to save the reports (default: alongside the db)")
    scan.add_argument("--jobs", type=int, default=None)
    scan.add_argument("--force", action="store_true")
    scan.add_argument("--limit", type=int, default=None)
    scan.add_argument("--reference", default=report.REFERENCE_ERA)
    scan.add_argument("--quiet", action="store_true")
    scan.set_defaults(func=cmd_scan)

    sub = subparsers.add_parser(
        "subbass", help="PROTOTYPE: kick-synchronised sub-bass (lossy, writes FLAC)")
    sub.add_argument("path", type=Path, nargs="+")
    sub.add_argument("--profile", default=None,
                     help="a named settings bundle; see the profiles command")
    sub.add_argument("--profiles", type=Path, default=None,
                     help="where profiles live (default: ./profiles.json)")
    sub.add_argument("--db", type=Path, default=None)
    sub.add_argument("--out", type=Path, default=None,
                     help="where the FLACs go (default: subbass-preview/)")
    sub.add_argument("--amount", type=float, default=None,
                     help="dB to add in the 31.5-63 Hz octave")
    sub.add_argument("--target", type=float, default=None,
                     help="level the written file to this, on --estimator. "
                          "Only with --no-compare: a comparison pair is "
                          "matched to itself instead")
    sub.add_argument("--estimator", default=None, choices=report.ESTIMATORS)
    sub.add_argument("--peak-ceiling", type=float, default=None)
    sub.add_argument("--peak-limit", type=float, default=None, metavar="DB",
                     help="where the peak ceiling would stop levelling short "
                          "of --target, take up to this many dB off the "
                          "peaks instead (default "
                          f"{profiles.FIELDS['peak_limit']:.0f} dB; 0 is off). Peaks "
                          "--declip put back are limited too")
    sub.add_argument("--punch", type=float, default=None,
                     help="dB of attack emphasis on each kick, in "
                          "2-6 kHz (default: 0, off). Adds no energy: the band "
                          "is renormalised, so this redistributes rather than "
                          "boosts")
    sub.add_argument("--punch-decay", type=float, default=None,
                     help="ms the attack emphasis decays over (default: 8)")
    sub.add_argument("--freq", type=float, default=subbass.DEFAULT_FREQ_HZ)
    sub.add_argument("--decay", type=float, default=subbass.DEFAULT_DECAY_S)
    sub.add_argument("--auto", action="store_true", default=None,
                     help="set the sub amount -- and, if --air is on, the air "
                          "amount too -- per track from its own measured "
                          "shortfall against --reference, rather than using "
                          "one figure for everything")
    sub.add_argument("--reference", default=None, metavar="TEXT",
                     help="--auto: the folder whose low end is the target")
    sub.add_argument("--reference-folder", dest="references", action="append",
                     default=None, metavar="PATH",
                     help="--auto: another reference folder, pooled with "
                          "--reference into one target; repeat for more")
    sub.add_argument("--min-activity", type=float, default=None,
                     help="skip a track whose sub octave swings less than this "
                          f"many dB (default: {subbass.MIN_LOW_ACTIVITY_DB:.0f}). "
                          "Static rumble measures about 11, a real groove about "
                          "44; values in between are a judgement call")
    sub.add_argument("--max-amount", type=float, default=None,
                     help="--auto: cap on the per-track amount (default: 6)")
    sub.add_argument("--declip", action="store_true", default=None,
                     help="restore peaks that were clipped before the file "
                          "reached us, before anything else is done to it")
    sub.add_argument("--declip-max", type=float, default=None,
                     metavar="DB",
                     help="cap on how far --declip may lift one peak "
                          f"(default {profiles.FIELDS['declip_max']:.0f} dB)")
    sub.add_argument("--target-lra", type=float, default=None, metavar="LU",
                     help="widen the loudness range to this, by pulling the "
                          "quiet passages down (never by pushing the loud "
                          "ones up -- there is no headroom there). 0 is off. "
                          "A DJ caution: a track that drops 8 LU in the "
                          "breakdown disappears under the next record")
    sub.add_argument("--max-attenuation", type=float, default=None,
                     metavar="DB",
                     help="cap on how far --target-lra may pull a quiet "
                          f"passage down (default "
                          f"{profiles.FIELDS['max_attenuation']:.0f} dB)")
    sub.add_argument("--transient", type=float, default=None, metavar="DB",
                     help="dB of emphasis at each onset, for attacks a fast "
                          "limiter flattened. Acts only where the signal is "
                          "rising, so it cannot breathe the way an expander "
                          "does. 0 is off")
    sub.add_argument("--min-crest", type=float, default=None, metavar="DB",
                     help="--transient: skip a track whose peak-to-loudness "
                          "ratio already reaches this, because nothing "
                          f"flattened it (default "
                          f"{profiles.FIELDS['min_crest']:.0f} dB)")
    sub.add_argument("--air", type=float, default=None, metavar="DB",
                     help="dB of generated harmonics added to the top octave "
                          "(16-20 kHz), for "
                          "a top end a shelf cannot help because a codec "
                          "emptied it. This one INVENTS -- the harmonics "
                          "were never in the recording. 0 is off. --auto: "
                          "this becomes the per-track cap, sized from the "
                          "track's own measured shortfall against "
                          "--reference in that same band, same as the sub")
    sub.add_argument("--mud", type=float, default=None, metavar="DB",
                     help="dB taken out of 200-400 Hz, deepest where the band "
                          "builds up and nothing in sparse passages. 0 is off. "
                          "--auto: the per-track cap, each track getting what "
                          "its 200-400 Hz sits above --reference")
    sub.add_argument("--body", type=float, default=None, metavar="DB",
                     help="dB added to 63-160 Hz, evenly: the weight of the "
                          "kick and bass, between the sub and the mud. 0 is "
                          "off. --auto: the per-track cap, each track getting "
                          "what its 63-160 Hz sits under --reference")
    sub.add_argument("--air-tune", type=float, default=None, metavar="HZ",
                     help="--air: the frequency the harmonics are generated "
                          "from, upward (default "
                          f"{profiles.FIELDS['air_tune'] / 1000:.1f} kHz). "
                          "Lower is fuller and costs less peak; higher is "
                          "more sizzle and costs a great deal more")
    sub.add_argument("--steady", action="store_true", default=None,
                     help="steady the tempo first: each track's drums are "
                          "measured, and a live drummer who drifts (kicks "
                          "15 ms or more off one tempo) is warped onto one "
                          "steady tempo, keeping the feel, before every other "
                          "stage. Cues move with the audio and the beatgrid "
                          "becomes steady (MP3 to MP3). A drum machine or a "
                          "tight drummer is left as it is. Needs Demucs. On "
                          "in the disco-70s profile")
    sub.add_argument("--stem-kicks", action="store_true", default=None,
                     help="find the kicks on a Demucs drum stem instead of "
                          "the full mix, where the bassline sets them off "
                          "too, and skip the sub on a track whose kicks do "
                          "not agree with its BPM tag. Needs Demucs. Each "
                          "track is separated once and kept")
    sub.add_argument("--stem-cache", type=Path, default=None, metavar="DIR",
                     help="--stem-kicks: where separated drum parts are kept "
                          "(default: stem-cache/ beside the database)")
    sub.add_argument("--sub-offset", type=float, default=None, metavar="DB",
                     help="--auto: dB added to each track's measured "
                          "shortfall, for more (or, negative, less) sub "
                          "than matching the reference gives. Still capped "
                          "at --max-amount")
    sub.add_argument("--air-fixed", action="store_true", default=None,
                     help="--auto: give every track the --air amount rather "
                          "than sizing it against the reference. Without "
                          "this a folder brighter than the reference gets "
                          "no air at any setting")
    sub.add_argument("--bass-sub", action="store_true", default=None,
                     help="--stem-kicks: part of the sub follows the bassline, "
                          "a tone an octave under the bass notes (on a note "
                          "under 56 Hz, in step with it), shared with the "
                          "kicks as the low end already is")
    sub.add_argument("--air-stems", action="store_true", default=None,
                     help="--air: put the air where vocals and instruments "
                          "carry the top end, not hi-hats and cymbals, from "
                          "a Demucs separation. --air is then the amount "
                          "where the guide is fully open. Needs Demucs")
    sub.add_argument("--summary-only", action="store_true",
                     help="print only the policy preview, not a row per track")
    sub.add_argument("--dry-run", action="store_true",
                     help="report what would be done and write nothing")
    sub.add_argument("--match", action="append", default=None, metavar="TEXT",
                     help="only tracks whose artist, title or path contains "
                          "TEXT (case-insensitive). Repeatable; any match "
                          "counts. Without it the thinnest tracks are chosen")
    sub.add_argument("--limit", type=int, default=10,
                     help="how many of the thinnest tracks to do (default: 10)")
    sub.add_argument("--no-compare", action="store_true",
                     help="write only the processed file, not a level-matched "
                          "A/B pair")
    sub.add_argument("--replace-originals", action="store_true",
                     help="after each track is written, put it where its "
                          "original was. Originals are moved, never deleted, "
                          "into ~/Music/LoudnessLab/Replaced originals/<date "
                          "and time>, and `restore` puts a batch back. Needs "
                          "--no-compare and --yes; a track written in another "
                          "format than its original is left alone")
    sub.add_argument("--yes", action="store_true",
                     help="confirm --replace-originals")
    sub.add_argument("--format", default=write.DEFAULT_FORMAT,
                     choices=sorted(write.FORMATS),
                     help="what to write: flac (lossless, the default), "
                          "mp3 (320 kbps, and the only one Serato's cue "
                          "points travel through) or aac (256 kbps in an "
                          "m4a). A and B of a pair always match, so the "
                          "comparison is never about the codec")
    sub.add_argument("--select", type=Path, default=None, metavar="FILE",
                     help="restrict to the paths listed in FILE, one per "
                          "line -- what the Mac app's ticked list sends. "
                          "Applied BEFORE --limit, so unticking a track "
                          "promotes the next one into range")
    sub.add_argument("--stem-preview", type=Path, default=None, metavar="DIR",
                     help="the one --select track: split it into stems and "
                          "write, into DIR, the layers the Mac app's Stem "
                          "Mix plays live -- the stems, the sub and the air "
                          "as the chain would add them. Writes no track")
    sub.add_argument("--keep-stems", action="store_true",
                     help="keep the four stems of every track this run "
                          "separates, whole, for the app's Stem Mix, and "
                          "remove those kept for any track not in this run "
                          "(about 100 MB a track while kept). The app's "
                          "Process asks for it; a one-track run does not.")
    sub.add_argument("--stem-mix", type=Path, default=None, metavar="FILE",
                     help="the one --select track, processed from a stem "
                          "mix chosen in the app: FILE names the prepared "
                          "layers and the stem levels, sub and air chosen. "
                          "The stages before the sub ran when it was "
                          "prepared; levelling and writing are as usual")
    sub.add_argument("--skip-duplicates", action="store_true",
                     help="do a record only once per batch, matching on "
                          "artist and title with case and punctuation "
                          "ignored. A library of compilations is mostly the "
                          "same songs twice. Ignored with "
                          "--replace-originals: there every copy is the "
                          "library, and the one skipped stays unlevelled")
    sub.add_argument("--jobs", type=int, default=None,
                     help=f"tracks at a time (default: {render.default_jobs()} "
                          "here). Each one holds several decoded copies in "
                          "memory, so this is bounded by RAM, not cores")
    sub.add_argument("--quiet", action="store_true")
    sub.add_argument("--porcelain", action="store_true",
                     help="one JSON object per line on stdout, for the Mac "
                          "app rather than for reading")
    sub.set_defaults(func=cmd_subbass)

    gain = subparsers.add_parser(
        "gain", help="apply lossless gain by rewriting global_gain (mp3 only)")
    gain.add_argument("path", type=Path, nargs="*",
                      help="files or folders that have already been analysed")
    gain.add_argument("--profile", default=None,
                     help="a named settings bundle; see the profiles command")
    gain.add_argument("--profiles", type=Path, default=None,
                     help="where profiles live (default: ./profiles.json)")
    gain.add_argument("--db", type=Path, default=None,
                      help="default: scans/<folder-name>.db")
    gain.add_argument("--no-analyze", action="store_true",
                      help="fail on unmeasured files instead of measuring them")
    gain.add_argument("--jobs", type=int, default=None)
    gain.add_argument("--quiet", action="store_true")
    gain.add_argument("--estimator", default=None, choices=report.ESTIMATORS)
    gain.add_argument("--target", type=float, default=None)
    gain.add_argument("--peak-ceiling", type=float, default=None,
                      help="never let true peak exceed this, in dBTP "
                           "(default: -1.0)")
    gain.add_argument("--out", type=Path, default=None,
                      help="write modified copies here (default: gained/)")
    gain.add_argument("--in-place", action="store_true",
                      help="rewrite the originals instead; reversible with --undo")
    gain.add_argument("--apply", action="store_true",
                      help="actually write; without it this is a dry run")
    gain.add_argument("--yes", action="store_true",
                      help="confirm --apply --in-place")
    gain.add_argument("--undo", action="store_true",
                      help="reverse in-place changes recorded in the database")
    gain.add_argument("--limit", type=int, default=40)
    gain.set_defaults(func=cmd_gain)

    made = subparsers.add_parser(
        "intro", help="give a cold-start track an intro made from itself")
    made.add_argument("path", type=Path, nargs="*",
                      help="audio files, or folders of them")
    made.add_argument("--idle-release", type=float, default=intro.IDLE_RELEASE_S,
                      metavar="SECONDS",
                      help="with --serve: let go of the held track after this long "
                           "idle, freeing its memory (0 never; default 600)")
    made.add_argument("--idle-exit", type=float, default=intro.IDLE_EXIT_S,
                      metavar="SECONDS",
                      help="with --serve: exit after this long idle (0 never; default 1800)")
    made.add_argument("--serve", action="store_true",
                      help="read JSON requests on stdin and answer on stdout, "
                           "keeping one separated track in memory; for the app")
    made.add_argument("--bars", type=int, nargs="+", default=[16],
                      choices=intro.LENGTHS,
                      help="intro length(s) in bars; several make several "
                           "files from one separation (default: 16)")
    made.add_argument("--loop-bars", type=int, default=intro.DEFAULT_LOOP_BARS,
                      choices=intro.LOOP_BARS,
                      help="length of the loop that is tiled (default: 4)")
    made.add_argument("--source-bar", type=int, default=None,
                      help="loop from this bar after the first one, instead "
                           "of the best stretch; see --list-sources")
    made.add_argument("--join-bar", type=int, default=None,
                      help="the bar line the song arrives at; everything before "
                           "it is replaced by the intro (default: where the "
                           "full groove lands; 0 keeps the whole opening)")
    made.add_argument("--style", choices=("full", "build", "beat", "underlay"), default="build",
                      help="underlay: keep the song's own opening and lay the loop's "
                           "drums and bass under it; beat: only the song's own drums and bass, every repeat, "
                           "a groove to run the intro on; build: the drums first, then the bass, then the rest "
                           "of the band, so the intro builds into the song; "
                           "full: the whole instrumental from the start")
    made.add_argument("--lead-in", action="store_true",
                      help="end the intro on the song's own break or fill, when it "
                           "has one that fits, instead of on the loop's last bar")
    made.add_argument("--list-sources", action="store_true",
                      help="print the best stretches to loop and stop")
    made.add_argument("--bpm", type=float, default=None,
                      help="the tempo, if the file has no BPM tag")
    made.add_argument("--downbeat", type=float, default=None, metavar="SECONDS",
                      help="where the first bar line is, if the guess is wrong")
    made.add_argument("--format", choices=list(write.FORMATS), default=None,
                      help="default: the original's (MP3, AAC or FLAC)")
    made.add_argument("--separator", choices=list(stems.BACKENDS), default=None,
                      help="default: MLX where installed, else PyTorch")
    made.add_argument("--out", type=Path, default=None,
                      help="default: ~/Music/LoudnessLab/Intro Edits")
    made.add_argument("--json", action="store_true",
                      help="one JSON object per line, for a program")
    made.set_defaults(func=cmd_intro)

    ended = subparsers.add_parser(
        "outro", help="give a track that ends cold, or fades out, an outro made from itself")
    ended.add_argument("path", type=Path, nargs="+",
                       help="audio files, or folders of them")
    ended.add_argument("--bars", type=int, nargs="+", default=[16],
                       choices=outro.LENGTHS,
                       help="outro length(s) in bars; several make several "
                            "files from one separation (default: 16)")
    ended.add_argument("--loop-bars", type=int, default=outro.DEFAULT_LOOP_BARS,
                       choices=outro.LOOP_BARS,
                       help="length of the loop that is tiled (default: 4)")
    ended.add_argument("--source-bar", type=int, default=None,
                       help="loop from this bar, instead of the best stretch; "
                            "see --list-sources")
    ended.add_argument("--exit-bar", type=int, default=None,
                       help="the bar line the song leaves at; everything after "
                            "it is replaced by the outro (default: where the "
                            "groove ends)")
    ended.add_argument("--style", choices=outro.STYLES, default="strip",
                       help="strip: the band leaves one part at a time and the "
                            "drums end it; beat: only the song's own drums and "
                            "bass, every repeat, a groove to mix out on; "
                            "full: the whole instrumental throughout")
    ended.add_argument("--fade-bars", type=float, default=0.0, metavar="BARS",
                       help="fade the outro away over its last BARS bars "
                            "(default: 0, it stops on the bar line)")
    ended.add_argument("--list-sources", action="store_true",
                       help="print the best stretches to loop and stop")
    ended.add_argument("--bpm", type=float, default=None,
                       help="the tempo, if the file has no BPM tag")
    ended.add_argument("--downbeat", type=float, default=None, metavar="SECONDS",
                       help="where the first bar line is, if the guess is wrong")
    ended.add_argument("--format", choices=list(write.FORMATS), default=None,
                       help="default: the original's (MP3, AAC or FLAC)")
    ended.add_argument("--separator", choices=list(stems.BACKENDS), default=None,
                       help="default: MLX where installed, else PyTorch")
    ended.add_argument("--out", type=Path, default=None,
                       help="default: ~/Music/LoudnessLab/Outro Edits")
    ended.add_argument("--json", action="store_true",
                       help="one JSON object per line, for a program")
    ended.set_defaults(func=cmd_outro)

    show_profiles = subparsers.add_parser(
        "profiles", help="list the available settings bundles")
    show_profiles.add_argument("--profiles", type=Path, default=None)
    show_profiles.set_defaults(func=cmd_profiles)

    check = subparsers.add_parser(
        "doctor", help="check the environment and a library path")
    check.add_argument("path", type=Path, nargs="*",
                       help="optional folders to check for readable audio")
    check.set_defaults(func=cmd_doctor)

    back = subparsers.add_parser(
        "restore", help="put a batch of replaced originals back")
    back.add_argument("batch", type=Path,
                      help="a folder in ~/Music/LoudnessLab/Replaced originals")
    back.set_defaults(func=cmd_restore)

    dump = subparsers.add_parser("export", help="dump results to CSV")
    dump.add_argument("--db", type=Path, default=Path("library.db"))
    dump.add_argument("--out", type=Path, required=True)
    dump.add_argument("--what", choices=("tracks", "bands"), default="tracks")
    dump.set_defaults(func=cmd_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        # `| head` closing the pipe is normal, not an error. Redirect stdout
        # to devnull so Python's interpreter shutdown does not complain too.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted; results so far are saved\n")
        return 130
    except Exception as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
