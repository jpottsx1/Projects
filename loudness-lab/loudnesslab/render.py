"""One track's processing chain, as a function a pool can run.

Everything the chain needs arrives as plain data and everything it reports
leaves as plain data, so a worker process can do the work without opening
the database, resolving a profile, or knowing what a progress bar is. The
selection and the sizing are decided in the parent, where the database
lives; this is only the part that costs minutes.

Like `analyze.analyse_file`, it never raises: a failure comes back as
status='error' so one bad file cannot end a run over a library.
"""

from __future__ import annotations

import multiprocessing
import os
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

import numpy as np

from . import (air, bassline, body, bs1770, declip, decode, expand, limit, mud,
               retime, steady,
               spectrum, stemmix, stems, subbass, write)


def default_jobs() -> int:
    """Half the cores, as the analysis pass uses.

    Each worker here holds several whole decoded tracks at once -- the
    original, the de-clipped intermediate, the processed result and, in a
    comparison run, a level-matched copy of each. A twelve-minute extended
    mix is about 280 MB a copy at 48 kHz stereo float32, so this is bounded
    by memory rather than by cores and saturating the CPU count would cost
    more in swapping than it buys in throughput.

    What it is worth, measured on four cores over four two-and-a-half
    minute tracks: 62.5 s at one worker against 36.1 s at four. A 1.7x
    speedup, not 4x, because the decode and the encode are already
    separate ffmpeg processes and numpy releases the lock in the parts
    that matter.

    The same measurement on six ten-second fixtures went the OTHER way --
    6.1 s at one worker, 7.7 s at four. Spawning a worker re-imports numpy
    and scipy, which costs about a second, and on a short enough track
    that is the whole job. It is left alone rather than tuned around: real
    tracks are minutes long, and a rule fitted to a test fixture is a rule
    fitted to nothing.
    """
    by_cores = max(1, (os.cpu_count() or 2) // 2)
    memory = physical_memory_gb()
    if memory is None:
        return by_cores
    # And no more than fit in memory: WORKER_GB each, after RESERVE_GB for
    # the system and Demucs. Past that the Mac swaps, and everything --
    # separating too -- slows down together. Measured on Jeff's Mac (16
    # GB, 45 tracks, 2026-09-27): four at a time, up to 3.7 GB a track,
    # and processing took 96 s a track where the same work takes about 42
    # without swapping. Separating (38 s a track) set that run's pace, so
    # two at a time loses nothing there. Then with the leaner exciter (50
    # tracks, 45 already separated, afc10da): up to 2.8 GB a track, 80 s a
    # track two at a time, no swapping -- and processing the slow half. So
    # 3.0: three at a time on 16 GB, 9 GB beside the reserve.
    by_memory = max(1, int((memory - RESERVE_GB) // WORKER_GB))
    return min(by_cores, by_memory)


WORKER_GB = 3.0
RESERVE_GB = 5.0
# What a track needs grows with its length. Peak footprint of a full chain
# on Jeff's Mac (2026-12-06): 1.4 GB for 3.1 minutes, 4.0 for 8.8, 9.4 for
# 20. WORKER_GB alone put three 20-minute medleys side by side, 28 GB on a
# 16 GB Mac, and the run had written none of them after a quarter of an hour.
GB_PER_MINUTE = 0.47


def job_gb(job: dict) -> float:
    """The memory to allow for one job, from its length where it is known."""
    return max(WORKER_GB, GB_PER_MINUTE * (job.get("seconds") or 0.0) / 60.0)


def memory_budget_gb(workers: int) -> float | None:
    """What the jobs running at once may add up to. Never less than `workers`
    ordinary tracks, so a width asked for by hand is still what those get."""
    memory = physical_memory_gb()
    if memory is None:
        return None
    return max(memory - RESERVE_GB, workers * WORKER_GB)


def physical_memory_gb() -> float | None:
    """The machine's memory in GB, or None where it cannot be read."""
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2 ** 30
    except (ValueError, OSError, AttributeError):
        return None


def peak_memory_gb() -> float:
    """This process's peak memory so far, in GB. macOS reports it in
    bytes, Linux in kilobytes."""
    import resource
    import sys
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 2 ** 30 if sys.platform == "darwin" else peak / 2 ** 20


def _variant(kind: str, path: Path, label: str, audio,
             measured: dict | None = None) -> dict:
    """One playable rendering of a track, with what the player needs to line
    it up against the others and monitor it fairly. `measured`, where the
    caller already knows it, saves measuring the whole track again."""
    if measured is None:
        measured = bs1770.measure(audio)
    return {
        "kind": kind, "label": label, "path": str(path),
        "seconds": round(audio.shape[0] / decode.TARGET_RATE, 4),
        "lufs_i": measured["lufs_i"], "s_p95": measured["s_p95"],
        "true_peak_dbtp": measured["true_peak_dbtp"],
    }


def _rounded(value) -> float | None:
    return None if value is None else round(float(value), 3)


def _levelled_label(label: str, gain_db: float) -> str:
    """The processed version's name with its levelling in it. The label
    lists what was done to the sound -- sub, punch, de-clipping -- and read
    "unchanged" on a track turned up 15 dB."""
    levelled = f"levelled {gain_db:+.1f} dB"
    return levelled if label == "unchanged" else f"{label}, {levelled}"


def _level_to_target(audio, job: dict, measured: dict):
    """Bring the finished audio to the profile's level. Returns the audio,
    the gain applied, the resulting true peak, and what the limiter did
    (None where it did nothing).

    Scaling a float buffer is exact, so nothing is lost doing this here
    rather than in a separate pass -- and a separate pass is not available
    anyway, since the lossless gain writer works only on MP3.

    Where the ceiling would stop the gain short, up to `peak_limit` dB comes off
    the peaks instead (limit.py). Peaks de-clipping has just put back
    included: left alone, two medleys ended 3-4 dB short of the target for
    a few restored hits (Jeff, 2026-12-06).

    Where `peak_limit` leaves the track short, it is levelled again with
    limit.RESCUE_DB (9 dB) allowed, and the report says what the cap was.
    """
    value = measured.get(job["estimator"])
    if value is None:
        return audio, 0.0, measured.get("true_peak_dbtp", float("nan")), None
    if job.get("peak_limit", 0.0) > 0:
        # The peak already measured, so a track the gain fits is let
        # through without the limiter working out its peaks again.
        known = [p for p in (measured.get("true_peak_dbtp"),
                             measured.get("sample_peak_dbfs")) if p is not None]
        done = limit.level(audio, decode.TARGET_RATE, value, job["target"],
                           job["estimator"], job["peak_ceiling"], job["peak_limit"],
                           peak_dbtp=max(known) if len(known) == 2 else None)
        if done is not None and done[2]["short_of_target"] \
                and job["peak_limit"] < limit.RESCUE_DB:
            # The cap stopped it short: try again allowing RESCUE_DB, so a
            # track whose processing raised its peaks still lands. Kept
            # only if it turns the track up further, which it should.
            again = limit.level(audio, decode.TARGET_RATE, value, job["target"],
                                job["estimator"], job["peak_ceiling"],
                                limit.RESCUE_DB)
            if again is not None and again[1] > done[1]:
                done = (again[0], again[1],
                        {**again[2], "rescued_from_db": float(job["peak_limit"])})
        if done is not None:
            limited, gain_db, report = done
            return limited, gain_db, report["true_peak_dbtp"], report
    wanted = job["target"] - value
    peak = measured.get("true_peak_dbtp")
    if peak is not None and peak + wanted > job["peak_ceiling"]:
        wanted = job["peak_ceiling"] - peak
    levelled = (audio * (10 ** (wanted / 20))).astype(audio.dtype)
    # The oversampling is linear, so a gain moves the true peak by exactly
    # the gain. Measuring the whole track again to learn that cost ~4 s a
    # five-minute track (2026-10-29), as long as encoding it.
    if peak is not None:
        return levelled, wanted, peak + wanted, None
    return levelled, wanted, bs1770.measure(levelled)["true_peak_dbtp"], None


def _mean_low(table: dict) -> float:
    from . import report
    values = [table[b] for b in report.LOW_SHAPE_BANDS if table.get(b) is not None]
    return sum(values) / len(values) if values else float("nan")


def one(job: dict) -> dict:
    """Process one track. Runs in a worker process; never raises. The
    result carries `seconds`, how long the worker spent on it, for the
    run's timing line."""
    started = time.monotonic()
    result = _one(job)
    result["seconds"] = round(time.monotonic() - started, 2)
    # The worker's peak so far: a worker takes several tracks in turn, so
    # this is the most any of them has needed, which is what matters.
    result["peak_gb"] = round(peak_memory_gb(), 2)
    return result


def _front(job: dict, original: np.ndarray, amount: float) -> dict:
    """Every stage before the sub, on the track as it arrived: de-clipping,
    finding the kicks, range, transients, mud and body. What the sub and
    air then work from, and what they were told. `{"result": ...}` where
    the track is skipped here. Shared by a processing run and the stem
    mix's preview (stemmix.py), so the preview starts where a run would."""
    audio = original
    note_skip, skip = None, job.get("skip")
    # First, on the file as it arrived. De-clipping puts peaks BACK, so
    # it needs the audio before anything has attenuated it, and
    # everything after it has to fit under the peak it restores.
    clip = None
    if job["declip"]:
        audio, clip = declip.restore(audio, decode.TARGET_RATE,
                                     max_restore_db=job["declip_max"])
    # Where the kicks are found. On the mix unless asked otherwise; on a
    # drum stem the parent separated before the pool started, keyed by
    # the audio as it ARRIVED -- before de-clipping, which is what the
    # parent had in hand when it separated.
    drums, found, selection = None, None, None
    freq, decay, voice = job["freq"], job["decay"], None
    following, bass_note = None, None
    if job.get("stem_kicks"):
        drums = stems.load_kick_source(Path(job["stem_cache"]), original,
                                       decode.TARGET_RATE)
        if drums is None and amount > 0:
            skip = ("no drum stem to find kicks on"
                    + (f" ({job['stem_error']})" if job.get("stem_error") else ""))
        elif amount > 0:
            # Every drum hit with an attack in the kick band, then only
            # the ones heavy enough to be a kick and on the beat -- and,
            # where no beat grid fits that way, the ones that sound like
            # the kick (subbass.choose_kicks).
            kicks, strengths = subbass.detect_kicks(
                audio, decode.TARGET_RATE, drums)
            kicks, strengths, selection = subbass.choose_kicks(
                drums, decode.TARGET_RATE, kicks, strengths, job.get("bpm"))
            found = (kicks, strengths)
            # Tune the burst to this track's kick, measured where the
            # kick is on its own. The fixed 45 Hz, 0.12 s burst sat a
            # second note under 60-84 Hz kicks and outlasted them.
            voice = subbass.kick_voice(drums, decode.TARGET_RATE, kicks)
            if voice is not None:
                freq, decay = subbass.tuned_burst(*voice)
            # Part of the sub under the bass notes, where the bass
            # carries the low end (bassline.py).
            if job.get("bass_sub"):
                parts = stems.load_report_parts(
                    Path(job["stem_cache"]), original, decode.TARGET_RATE)
                if parts is None:
                    bass_note = ("no bass part kept for this track, so the "
                                 "sub is under the kicks only")
                else:
                    # The deep notes' tone takes its phase from the
                    # track itself, so it lands in step with the note.
                    free, locked, heard = bassline.tones(
                        parts["bass"], decode.TARGET_RATE,
                        audio.shape[0], mix=audio)
                    share = bassline.share(drums, parts["bass"],
                                           decode.TARGET_RATE)
                    following = (free, share, locked)
                    bass_note = bassline.what_it_did(heard, share)
            # No whole-track verdict: the filters have already dropped
            # every hit that does not belong. Too few left is the one
            # reason to go without, and enhance() says that itself.
    # The content check needs the audio, not the per-frame band
    # statistics, so it happens here rather than in the query.
    if amount > 0 and skip is None:
        activity = subbass.low_band_activity(audio, decode.TARGET_RATE)
        if np.isfinite(activity) and activity < job["min_activity"]:
            skip = (f"sub octave barely moves ({activity:.0f} dB) -- "
                    f"a static floor rather than a bassline")
    # Dynamics before the sub, and in this order, because each stage
    # wants the signal the one before it produced. De-clipping goes
    # first and on the file as it arrived; the range stage only
    # attenuates, so doing it early gives everything after it headroom;
    # the transient stage then shapes attacks that are no longer being
    # held down by a loud chorus; and the sub is added last because it
    # is the only one putting in something that was never there.
    ranged = expand._blank_range("not asked for")
    if job.get("target_lra", 0.0) > 0:
        audio, ranged = expand.restore_range(
            audio, decode.TARGET_RATE,
            target_lra=job["target_lra"],
            max_attenuation_db=job.get("max_attenuation",
                                       expand.MAX_ATTENUATION_DB))
    shaped = expand._blank_transient("not asked for")
    if job.get("transient", 0.0) > 0:
        audio, shaped = expand.restore_transients(
            audio, decode.TARGET_RATE,
            amount_db=job["transient"],
            min_crest_db=job.get("min_crest", expand.MIN_CREST_DB))

    # The mud cut, before the sub: the sub adds under a low end that is
    # already cleared, and the cut is sized from the track as it came.
    cleared = mud._blank(job.get("mud_note") or "not asked for")
    if job.get("mud", 0.0) > 0:
        audio, cleared = mud.clear(audio, decode.TARGET_RATE, job["mud"])

    # The body lift, after the mud cut and before the sub: sized from
    # the track as it came, like both of them.
    bodied = body._blank(job.get("body_note") or "not asked for")
    if job.get("body", 0.0) > 0:
        audio, bodied = body.boost(audio, decode.TARGET_RATE, job["body"])

    if skip is not None:
        # A track can want de-clipping, or dynamics, and not want a sub.
        # Where any of those did something there is a new file worth
        # writing, so only the sub is dropped; where nothing was done,
        # say so and move on -- unless the run writes finished tracks,
        # which are all levelled: a track with no bassline to put a sub
        # under still has to come out at the target (2026-11-02).
        amount = 0.0
        levels = not job["compare"] and not job["dry_run"]
        if not (levels or ranged["applied"] or shaped["applied"]
                or cleared["applied"] or bodied["applied"]
                or (clip is not None and clip["restored"])):
            return {"result": {
                "status": "skipped", "reason": skip, "amount": None,
                "clip": clip, "range": ranged, "transient": shaped,
                "air": air._blank("not reached"), "mud": cleared,
                "body": bodied}}
        note_skip = skip

    return {"audio": audio, "amount": amount, "skip": skip,
            "note_skip": note_skip, "clip": clip, "drums": drums,
            "found": found, "selection": selection, "freq": freq,
            "decay": decay, "voice": voice, "following": following,
            "bass_note": bass_note, "ranged": ranged, "shaped": shaped,
            "cleared": cleared, "bodied": bodied}


def _sub_and_air(job: dict, audio: np.ndarray, original: np.ndarray,
                 amount: float, staged: dict, measure_once):
    """The sub, then air: (after, sub report, air report)."""
    freq, decay, drums = staged["freq"], staged["decay"], staged["drums"]
    found, following = staged["found"], staged["following"]
    after, info = subbass.enhance(audio, decode.TARGET_RATE,
                                  amount_db=amount,
                                  freq=freq, decay_s=decay,
                                  punch_db=job["punch"],
                                  punch_decay_ms=job["punch_decay"],
                                  drums=drums, kicks=found,
                                  bassline=following)
    # Air last of the spectral stages, because it generates from what
    # is there and by this point what is there is finished. It is also
    # the only one that can push the file above full scale on its own,
    # so the levelling that follows is what takes that back out.
    aired = air._blank("not asked for")
    if job.get("air", 0.0) > 0:
        guide = None
        if job.get("air_stems"):
            guide = stems.load_air_guide(Path(job["stem_cache"]), original,
                                         decode.TARGET_RATE)
        if job.get("air_stems") and guide is None:
            # Asked to follow the vocals and instruments, and there is
            # nothing to follow: no air, rather than air everywhere,
            # which is the thing that was asked NOT to happen.
            aired = air._blank(
                "no air guide for this track"
                + (f" ({job['stem_error']})" if job.get("stem_error") else ""))
        else:
            after, aired = air.excite(after, decode.TARGET_RATE,
                                      amount_db=job["air"],
                                      tune_hz=job.get("air_tune",
                                                      air.DEFAULT_TUNE_HZ),
                                      guide=guide, measure=measure_once)

    return after, info, aired


def _retime(path: Path, source: Path, tmap, steadied: dict | None, fmt: str,
            job: dict, audio, rate: int, out_rate: int, measured: dict | None) -> None:
    """A warped track's cues and grids moved onto its new timeline
    (retime.py), where the writer carried them (MP3 to MP3). A tag that
    cannot be rewritten safely is not left pointing at the original's
    moments: the file is written again without the markers."""
    if tmap is None or fmt != "mp3" or source.suffix.lower() != ".mp3":
        return
    done = retime.retime_tag(path, steady.mover(tmap), steadied["bpm"],
                             steadied["first_beat_s"], tmap.length_out / decode.TARGET_RATE)
    if "untouched" in done:
        write.write(path.with_suffix(""), audio, rate, source, fmt,
                    keep_markers=False, out_rate=out_rate,
                    lufs=(measured or {}).get("lufs_i"), p95=(measured or {}).get("s_p95"))
        done = {"markers": f"dropped: {done['untouched']}"}
    steadied["tags"] = done


def _one(job: dict) -> dict:
    source = Path(job["path"])
    base = {"path": job["path"], "name": job["name"], "folder": job["folder"]}
    skip = job.get("skip")

    # Decide before decoding where the database already settles it. A policy
    # preview over a whole library should not spend minutes decoding tracks
    # it has already determined need nothing.
    if skip is not None:
        return {**base, "status": "skipped", "reason": skip, "amount": None,
                "range": expand._blank_range("not reached"),
                "transient": expand._blank_transient("not reached"),
                "air": air._blank("not reached")}

    amount = float(job["amount"])
    # The same finished audio was measured twice, by air for its report and
    # here for the levelling: measure each array once. The array is kept
    # with its measurement, so a new one can never reuse a stale entry.
    measured_arrays: dict = {}

    def measure_once(audio_array):
        kept = measured_arrays.get(id(audio_array))
        if kept is None or kept[0] is not audio_array:
            kept = (audio_array, bs1770.measure(audio_array))
            measured_arrays[id(audio_array)] = kept
        return kept[1]
    try:
        # The probe decode() would make anyway, kept for the rate: the file
        # goes back out at the rate it came in at.
        # A file the probe cannot read is decode()'s to report, as before.
        try:
            probed = decode.probe(source)
        except decode.DecodeError:
            probed = {}
        channels = probed.get("source_channels")
        native_rate = probed.get("source_rate") or decode.TARGET_RATE
        audio = original = decode.decode(source, source_channels=channels)
        stem_mix = job.get("stem_mix")
        # Steady the tempo FIRST (steady.py): every stage after it -- the
        # kicks the sub follows, the levelling, the A side of a pair --
        # works on the warped track, so what is heard and written is steady.
        # A stem mix was prepared from the original and is left as it was.
        tmap, steadied = None, None
        if job.get("steady") and stem_mix is None:
            st = steady.apply(original, Path(job["stem_cache"]), job.get("bpm"))
            steadied = {k: v for k, v in st.items() if k not in ("audio", "map")}
            if st["warped"]:
                audio = original = st["audio"]
                tmap = st["map"]
                # The stages after it read the new tempo, not the tag's.
                job = {**job, "bpm": st["bpm"]}
        if stem_mix is not None:
            # A stem mix chosen by ear (stemmix.py): the stages before the
            # sub ran when it was prepared, and the sub and air are its
            # layers at the levels chosen. What was heard is what is written.
            staged = stemmix.commit(job, original, measure_once)
        else:
            staged = _front(job, original, amount)
            if "result" in staged:
                return {**base, **staged["result"]}
        audio, amount, skip = staged["audio"], staged["amount"], staged["skip"]
        note_skip, clip, drums = staged["note_skip"], staged["clip"], staged["drums"]
        found, selection = staged["found"], staged["selection"]
        freq, decay, voice = staged["freq"], staged["decay"], staged["voice"]
        following, bass_note = staged["following"], staged["bass_note"]
        ranged, shaped = staged["ranged"], staged["shaped"]
        cleared, bodied = staged["cleared"], staged["bodied"]
        if stem_mix is not None:
            after, info, aired = staged["after"], staged["info"], staged["aired"]
        else:
            after, info, aired = _sub_and_air(job, audio, original, amount,
                                              staged, measure_once)
        before_bands = {b["band_hz"]: b["shape_db"]
                        for b in spectrum.analyse(original, decode.TARGET_RATE)}
        untouched = after is original
        if untouched:
            # Every stage handed the track back untouched -- a run that only
            # levels. Before and after are one array, so the snap change is
            # zero and the shape is the same, by definition rather than by
            # measurement. Finding kicks and measuring both sides cost ~4 s
            # of a level-only track's ~16 s (2026-10-29) to report that.
            snap_before = snap_after = 0.0
            after_bands = before_bands
        else:
            kicks = (found[0] if found is not None
                     else subbass.detect_kicks(audio, decode.TARGET_RATE, drums)[0])
            # Against the ORIGINAL, not against the de-clipped intermediate:
            # the columns say "was", and what the track was is what arrived.
            # Restored transients belong in the snap figure, not hidden in a
            # baseline that already has them.
            snap_before = subbass.attack_contrast(original, decode.TARGET_RATE, kicks)
            snap_after = subbass.attack_contrast(after, decode.TARGET_RATE, kicks)
            after_bands = {b["band_hz"]: b["shape_db"]
                           for b in spectrum.analyse(after, decode.TARGET_RATE)}
        processed = measure_once(after)
        peak = processed["true_peak_dbtp"]
        out_dir = Path(job["out_dir"])
        fmt = job["fmt"]
        variants = []
        limited = None
        # What the levelling did, for the Results table: nothing in a
        # dry run, which writes nothing.
        levelled = None

        if job["dry_run"]:
            match_db = 0.0
        elif not job["compare"]:
            # Level here, as the final operation. The gain command cannot do
            # it: global_gain only exists in an MP3 bitstream, and what
            # comes out of here may be anything. Without this the pipeline
            # simply ends un-levelled, which is the one state worse than not
            # having started -- part of the library at the target and part
            # several dB hot.
            after, match_db, final, limited = _level_to_target(
                after, job, processed)
            peak = final
            out_audio, out_audio_rate = after, decode.TARGET_RATE
            if untouched and limited is None and native_rate != decode.TARGET_RATE \
                    and tmap is None:
                # Only a gain was asked for, so take it from the file at its
                # own rate: the original times the gain, never resampled to
                # 48 kHz and back. The measuring above stays at 48 kHz,
                # where the BS.1770 coefficients are defined.
                out_audio = decode.decode(source, rate=native_rate,
                                          source_channels=channels) \
                    * np.float32(10 ** (match_db / 20))
                out_audio_rate = native_rate
            # A gain moves every figure here by the gain, so the measurement
            # made before it is the measurement after it, shifted. Measuring
            # the levelled track again cost ~3 s a five-minute track.
            # Not where the limiter took peaks off: that is not a gain, and
            # the limiter measured what it made.
            shifted = limited["measured"] if limited is not None else {
                key: (None if processed.get(key) is None
                      else processed[key] + match_db)
                for key in ("lufs_i", "s_p95", "true_peak_dbtp")}
            # The file's LUFS tag gets its new level, not the original's.
            written = write.write(out_dir / job["stem"], out_audio,
                                  out_audio_rate, source, fmt,
                                  out_rate=native_rate, lufs=shifted["lufs_i"],
                                  p95=shifted["s_p95"])
            _retime(written, source, tmap, steadied, fmt, job, out_audio, out_audio_rate,
                    native_rate, shifted)
            estimator = job["estimator"]
            levelled = {
                "level_estimator": estimator,
                "level_target": job["target"],
                "level_before": _rounded(processed.get(estimator)),
                "level_after": _rounded(shifted.get(estimator)),
                "gain_db": round(float(match_db), 3),
            }
            variants = [_variant("processed", written,
                                 _levelled_label(job["label"], match_db), after,
                                 measured=shifted)]
        else:
            # B is the finished track: levelled to the target exactly as a
            # run without pairs levels it, so what is auditioned is what
            # would be played out. A pair whose B was only matched to A
            # showed the sub, air and body with the levelling blank, and
            # never let the level be heard (2026-11-02).
            b, match_db, peak, limited = _level_to_target(
                after, job, processed)
            b_measured = limited["measured"] if limited is not None else {
                key: (None if processed.get(key) is None
                      else processed[key] + match_db)
                for key in ("lufs_i", "s_p95", "true_peak_dbtp")}
            # A is the original matched to B on integrated loudness, or the
            # comparison just measures which is louder: louder wins every
            # blind test regardless of whether it is better. Where A's
            # peaks stop it short, B
            # comes down to meet it, so the pair stays matched and the Level
            # column says how far short of the target B ended.
            lower_b = 0.0
            a = original
            if b_measured.get("lufs_i") is not None:
                a, _, _, a_limited = _level_to_target(
                    original, {**job, "estimator": "lufs_i",
                               "target": b_measured["lufs_i"]},
                    measure_once(original))
                a_lufs = (a_limited["measured"]["lufs_i"] if a_limited is not None
                          else bs1770.measure(a)["lufs_i"])
                if a_lufs is not None and b_measured["lufs_i"] - a_lufs > 0.05:
                    lower_b = b_measured["lufs_i"] - a_lufs
            # A restored peak stands above full scale by design, and the
            # writer clips what it is given -- which would put back exactly
            # the flat tops this pass just took out. Trim BOTH by the same
            # amount so the level match survives the headroom.
            room = max(float(np.abs(a).max()),
                       float(np.abs(b).max()) * 10 ** (-lower_b / 20))
            trim = -20 * float(np.log10(0.99 / room)) if room > 0.99 else 0.0
            if trim > 0:
                a = (a * 10 ** (-trim / 20)).astype(a.dtype)
            if lower_b + trim > 0:
                b = (b * 10 ** (-(lower_b + trim) / 20)).astype(b.dtype)
                match_db -= lower_b + trim
                peak -= lower_b + trim
                b_measured = {key: (None if value is None
                                    else value - lower_b - trim)
                              for key, value in b_measured.items()}
            # Both written in the SAME format from the same decode, so no
            # codec difference can creep into the comparison.
            a_name = f"{job['stem']} -- A original" + (" steadied" if tmap is not None else "")
            a_path = write.write(out_dir / a_name, a,
                                 decode.TARGET_RATE, source, fmt,
                                 out_rate=native_rate)
            b_path = write.write(out_dir / f"{job['stem']} -- B {job['label']}", b,
                                 decode.TARGET_RATE, source, fmt,
                                 out_rate=native_rate)
            for written_path, x_out in ((a_path, a), (b_path, b)):
                _retime(written_path, source, tmap, steadied, fmt, job, x_out,
                        decode.TARGET_RATE, native_rate, None)
            estimator = job["estimator"]
            levelled = {
                "level_estimator": estimator,
                "level_target": job["target"],
                "level_before": _rounded(processed.get(estimator)),
                "level_after": _rounded(b_measured.get(estimator)),
                "gain_db": round(float(match_db), 3),
            }
            variants = [_variant("original", a_path,
                                 "original, steadied" if tmap is not None else "original", a),
                        _variant("processed", b_path,
                                 _levelled_label(job["label"], match_db), b,
                                 measured=b_measured)]
    except Exception as exc:  # decode/DSP/encode failures are per-file
        return {**base, "status": "error",
                "reason": f"{type(exc).__name__}: {exc}"[:500], "amount": None,
                "range": expand._blank_range("failed"),
                "transient": expand._blank_transient("failed"),
                "air": air._blank("failed")}

    # "no spectral change asked for" contradicts the header on a de-clipping
    # run, where de-clipping IS the change that was asked for.
    reason = note_skip or info["note"]
    if reason == "no spectral change asked for" and (
            job["declip"] or ranged["applied"] or shaped["applied"]
            or aired["applied"]):
        # The note is about the SUB, and on a run whose point was
        # de-clipping, range or attack it reads as a complaint that nothing
        # happened -- on a row that shows what happened.
        reason = None
    if reason is None and selection is not None:
        notes = [subbass.describe_selection(selection, job.get("bpm"))]
        if voice is not None:
            notes.append(f"sub tuned to {freq:.0f} Hz, {decay * 1000:.0f} ms "
                         f"(kick at {voice[0]:.0f} Hz, "
                         f"{voice[1] * 1000:.0f} ms)")
        notes.append(bass_note)
        reason = "; ".join(n for n in notes if n) or None

    manifest = None
    if variants:
        manifest = {
            "source": str(source), "name": job["name"], "folder": job["folder"],
            "sub_db": round(float(info["applied_db"]), 3),
            # What the track was short of the reference -- what the sub
            # was asked for -- and why it got what it got. "+0.93 dB"
            # alone cannot say whether that was all it needed or all it
            # could be given.
            "sub_asked_db": round(float(amount), 3),
            "sub_note": job.get("sub_note") or reason,
            "punch_db": round(float(info["punch_db"]), 3),
            "air_db": round(float(aired.get("measured_db", 0.0)), 3),
            "mud_db": round(float(cleared.get("measured_db", 0.0)), 3),
            "mud_note": cleared.get("note"),
            "body_db": round(float(bodied.get("measured_db", 0.0)), 3),
            "body_note": bodied.get("note"),
            "clips_restored": (clip or {}).get("restored", 0),
            "clip_lift_db": round(float((clip or {}).get("lift_db", 0.0)), 3),
            # dB the limiter took off the tallest peak, 0 where it did not run.
            "limit_db": round(float((limited or {}).get("reduction_db", 0.0)), 3),
            # The profile's cap where the limiter went past it to land the
            # track (limit.RESCUE_DB), None where the profile's cap held.
            "limit_rescued_from_db": (limited or {}).get("rescued_from_db"),
            # The level going into the levelling and coming out, on the
            # estimator levelled on, and the gain between: a level-only
            # run showed nothing else, and its tracks read "unchanged".
            "level_estimator": None, "level_target": None,
            "level_before": None, "level_after": None, "gain_db": None,
            **(levelled or {}),
            # What the first stage did: warped onto a steady tempo, or why
            # not. None where it was not asked for.
            "steady": steadied,
            # The levels chosen by ear, where this track is a stem mix
            # (stemmix.record): the Results row shows them, and Save
            # Finished writes the same mix again from the choice file.
            "stem_mix": (stemmix.record(stem_mix, job.get("stem_mix_file"))
                         if stem_mix is not None else None),
            "variants": variants,
        }
    return {
        **base, "status": "ok", "amount": amount, "reason": reason,
        "clip": clip, "manifest": manifest,
        "range": ranged, "transient": shaped, "air": aired, "mud": cleared,
        "body": bodied,
        "kicks_per_minute": float(info["kicks_per_minute"]),
        "bass_share": float(info.get("bass_share", 0.0)),
        "shape_before": float(_mean_low(before_bands)),
        "shape_after": float(_mean_low(after_bands)),
        "applied_db": float(info["applied_db"]),
        "sub_hz": float(freq), "sub_decay_ms": float(decay * 1000),
        "safety_trim_db": float(info["safety_trim_db"]),
        "peak_dbtp": float(peak),
        "match_db": float(match_db),
        "limit": limited,
        "snap_db": float(snap_after - snap_before),
        "steady": steadied,
    }


def pipeline(items: list, work, workers: int, prepare=None, done=None,
             ahead: int | None = None, weight=None,
             budget: float | None = None) -> list:
    """`work(item)` for every item, `workers` at a time, results in order.

    `prepare(item)`, if given, runs here in this process first, one item
    at a time, and each item goes to the pool the moment it is prepared --
    so the serial part (Demucs, on the GPU, one model) overlaps the
    parallel part (the rest, on the CPU cores) instead of finishing before
    it starts. `done(n, total, result)` is called in order as results
    arrive, so a progress count only goes up and a report prints in the
    order it was asked for, whichever width is used.

    If `prepare` returns something, that is what `work` is given instead of
    the item -- the kick report hands over the decoded audio this way, so
    no worker needs ffmpeg or Demucs. And no more than `ahead` items (two
    per worker by default) are in the pool at once: each can carry a whole
    decoded track, a few hundred megabytes, and a fast `prepare` must not
    queue up a folder's worth of them in memory.

    `weight(item)` against `budget` (both GB) holds an item back -- from
    `prepare` too, since Demucs on a long track is itself gigabytes -- until
    it fits beside what may be running with it. One heavier than the whole
    budget waits for everything before it and then runs alone.

    One worker, or a single item, runs in this process: no pool to start.
    """
    results: list = []
    total = len(items)

    def finished(result):
        results.append(result)
        if done:
            done(len(results), total, result)

    def payload(item):
        given = prepare(item) if prepare else None
        return item if given is None else given

    if workers <= 1 or total <= 1:
        for item in items:
            finished(work(payload(item)))
        return results
    ahead = ahead or 2 * workers
    # "spawn" explicitly rather than the platform default, for the same
    # reason the analysis pass pins it: forking a process that has already
    # loaded numpy/Accelerate is not safe on macOS, and the behaviour under
    # test on Linux should be the behaviour users get.
    pool = ProcessPoolExecutor(max_workers=workers,
                               mp_context=multiprocessing.get_context("spawn"))
    futures = []
    weights: list[float] = []

    def make_room(needed: float) -> None:
        while True:
            # The pool runs `workers` at a time, so at most this many others
            # beside the new one: the heaviest of what is unfinished.
            running = [(f, w) for f, w in zip(futures, weights) if not f.done()]
            beside = sorted((w for _, w in running), reverse=True)[:workers - 1]
            if not beside or needed + sum(beside) <= budget:
                return
            wait([f for f, _ in running], return_when=FIRST_COMPLETED)
            while len(results) < len(futures) and futures[len(results)].done():
                finished(futures[len(results)].result())

    try:
        for item in items:
            needed = weight(item) if weight else 0.0
            if weight and budget is not None:
                make_room(needed)
            weights.append(needed)
            while len(futures) - len(results) >= ahead:
                finished(futures[len(results)].result())
            futures.append(pool.submit(work, payload(item)))
            # Report whatever has finished, in order, without waiting.
            while len(results) < len(futures) and futures[len(results)].done():
                finished(futures[len(results)].result())
        for future in futures[len(results):]:
            finished(future.result())
    finally:
        pool.shutdown()
    return results


def run(jobs: list[dict], workers: int | None = None, progress=None,
        prepare=None) -> list[dict]:
    """Work through `jobs`, in order, `workers` at a time.

    Results come back in the order given whichever width is used, so the
    per-track table reads the same on one core as on eight and a caller
    driving a progress bar sees a count that only goes up. `prepare` is
    the per-job step that must happen here first -- separating -- and is
    overlapped with the pool (see `pipeline`).
    """
    workers = workers or default_jobs()
    return pipeline(jobs, one, workers, prepare, progress,
                    weight=job_gb, budget=memory_budget_gb(workers))
