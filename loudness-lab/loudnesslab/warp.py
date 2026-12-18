"""Warp a live drummer's drift out: the song onto one steady tempo.

Jeff asked (2026-12-17) whether the beats found on the drum stem could be
used to pull a whole song onto one steady BPM, the way DJ.Studio's
"Stabilize" does (it chops a track into beats and stretches or squeezes
each onto its grid; Rubber Band by default). This is that, as a test.

    1. the beats     followed on the drum stem (`measure_drift.measure`):
                     each beat, whether it sat on a real drum onset, and
                     which beat starts a bar
    2. the grid      one steady tempo: the line through the found anchors,
                     so the song keeps its length and its average tempo,
                     placed so the first anchor stays where it is
    3. the time map  each anchor (a found beat, or a found bar line) paired
                     with where it lands on the grid.
                     Before the first anchor and after the last, the audio
                     plays at its own speed (an intro before the drums, a
                     fade after them)
    4. the stretch   Signalsmith Stretch with that map (or Rubber Band's R3,
                     to compare), on the whole original mix. Not on stems: every stem would get the
                     same map, so stretching them apart and summing back
                     buys only Demucs' artifacts. The drum stem is only
                     where the beats are read

Three modes:

    feel    (the default) every found beat is pinned, to the grid PLUS its
            own push or pull against the tempo around it (a line through
            the found beats FEEL_BEATS either side). The drift goes; the
            drummer's feel stays, beat by beat
    beats   every found beat onto the grid: machine-straight
    bars    only found bar lines onto the grid; the beats between ride.
            Tried first as the way to keep the feel, and on Sweet Caroline
            only 68 of its bar lines sat on an onset: between them the drift
            stayed (bar lines 21 ms off a steady tempo after, against 3 ms
            for `beats`). `feel` keeps the feel without needing bar lines

What is NOT an anchor: a beat carried on with no onset under it (a stop, a
fill the follower lost), and a segment that would be stretched more than
`max_stretch` -- a wrong beat, or a tempo change the record means (a
ritardando at the end). Those segments ride between the anchors either side
of them, stretched evenly.

Two engines. Signalsmith Stretch (MIT, so it can ship) is the default:
vendored in `native/vendor`, driven by `native/warp_stretch.cpp` (it has no
time map of its own; that program makes one from short blocks), built with
clang++ on first use. Rubber Band (GPL: not in anything sold without its
commercial licence) is kept as the reference it was measured against.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.io import wavfile

BEATS_PER_BAR = 4

# The peak the audio is handed to Rubber Band at. Rubber Band restarts with
# less gain when its output would pass full scale (Sweet Caroline's MP3
# decodes with overs, peak 1.04, and came back 2.7 dB quieter throughout),
# and its file writer clips at full scale even with --ignore-clipping (noise
# with overs lost 0.5 dB that way). So it never sees full scale: in at this
# peak, out scaled back by the same factor. Stretching raises peaks a few
# dB at most; 6 dB is room.
STRETCH_PEAK = 0.5

# The largest stretch a segment between two anchors may take, as a share of
# the steady tempo. A live drummer's bar drifts a few percent; the drift tool
# measured a synthetic 4% song with single beats 5-20 ms off (about 4% of a
# beat at 120). Beyond 8% it is a beat the follower got wrong, or a change
# of tempo that is the song's own -- not drift.
MAX_STRETCH = 0.08
# Between single beats the same push and pull is a larger share: a beat
# 20 ms late then one 20 ms early is 8% of a beat at 120, all feel. Measured
# on the synthetic drummer: at 8% three of its 151 beats were dropped as
# "wrong", leaving them 34 ms off; a wrong beat is a quarter beat or more.
MAX_STRETCH_BEAT = 0.16
# `feel`: a beat's push or pull is read against a line through the found
# beats FEEL_BEATS either side (two bars: the tempo there, not the song's),
# itself left out, as `measure_drift.push_pull_ms` reads it. A push beyond
# MAX_PUSH_S is not feel -- the drift tool's synthetic drummer is 5-20 ms
# and a wrong beat a quarter of one (120 ms at 120) -- and is not pinned.
FEEL_BEATS = 8
MAX_PUSH_S = 0.06
MODES = ("feel", "beats", "bars")
# A "beat" closer than EXTRA_BEAT of a beat after the one before is not a
# beat: the follower took an off-beat hit. Disco Inferno has two, at 10:10
# and 10:25 (230 ms where a beat is 466): counted as beats, they put every
# later beat in that stretch one beat late on the grid, and the stretch came
# out 4% slow. Beats are numbered by time, not counted (`beat_numbers`).
EXTRA_BEAT = 0.75
# And a "beat" that sits within HALF_OFF of half way between two beats after
# the last one kept, up to HALF_OFF_WITHIN beats after it, is not one either.
# Further on than that, a drummer's drift (4% over 4 beats is 0.16 of a
# beat) could put a real beat there.
HALF_OFF = 0.2
HALF_OFF_WITHIN = 4.0
# `drop_off_beats`: a kick within KICK_NEAR_S of a place is on it; a beat is
# judged on the off-beat by the SLIP_BEATS either side of it too (one
# syncopated kick does not take a beat out; a run on the off-beat does).
KICK_NEAR_S = 0.04
SLIP_BEATS = 4
# `kick_drift_ms`: the window the kicks are read over.
KICK_WINDOW_S = 8.0


@dataclass
class TimeMap:
    source: np.ndarray        # anchor positions in the original, samples
    target: np.ndarray        # where each lands in the output, samples
    length_in: int
    length_out: int
    bpm: float                # the steady tempo
    anchors_offered: int      # found anchors before any were dropped
    dropped: int              # dropped for stretching more than allowed
    # Where the steady grid's beat at the first anchor is in the output,
    # samples: target[0] less that beat's own push (feel mode). The grid a
    # beatgrid tag is written on starts here, not at target[0].
    grid_start: float | None = None

    def __call__(self, at: np.ndarray) -> np.ndarray:
        """Where positions in the original land in the output."""
        src = np.concatenate([[0.0], self.source, [float(self.length_in)]])
        dst = np.concatenate([[0.0], self.target, [float(self.length_out)]])
        return np.interp(at, src, dst)

    def worst_stretch(self) -> float:
        """The largest |ratio - 1| between two anchors."""
        if self.source.size < 2:
            return 0.0
        ratio = np.diff(self.target) / np.diff(self.source)
        return float(np.max(np.abs(ratio - 1.0)))


def beat_numbers(beats: np.ndarray) -> np.ndarray:
    """Each beat's number on the grid, from the time since the last one and
    not from counting: a gap of n beats adds n (a beat the follower skipped
    still has a number). Of two "beats" less than EXTRA_BEAT of a beat apart,
    one is an extra (an off-beat hit) and gets NaN: the one further from a
    whole number of beats after the beat before them. A "beat" half a beat
    off the last one kept (HALF_OFF, within HALF_OFF_WITHIN beats) gets NaN
    too."""
    out = np.full(beats.size, np.nan)
    if beats.size == 0:
        return out
    period = float(np.median(np.diff(beats))) if beats.size > 1 else 1.0

    def off_grid(at: float, since: float) -> float:
        g = (at - since) / period
        return abs(g - round(g))

    out[0] = 0.0
    last = 0                     # index of the last beat kept
    before = None                # index of the one kept before it
    for k in range(1, beats.size):
        gap = (beats[k] - beats[last]) / period
        if EXTRA_BEAT <= gap <= HALF_OFF_WITHIN and abs(gap - np.floor(gap) - 0.5) < HALF_OFF:
            # Half a beat off the last beat kept, a few beats on: not a beat
            # (an off-beat hit after a skipped beat). Numbered, it would be
            # rounded to one side or the other and every beat after it with it.
            continue
        if gap >= EXTRA_BEAT:
            out[k] = out[last] + max(1, int(round(gap)))
            before, last = last, k
            continue
        # Too close: keep whichever sits better on the beat before them.
        if before is None or off_grid(beats[k], beats[before]) >= off_grid(beats[last], beats[before]):
            continue
        g = (beats[k] - beats[before]) / period
        out[k] = out[before] + max(1, int(round(g)))
        out[last] = np.nan
        last = k
    return out


def push(beats: np.ndarray, found: np.ndarray, rate: int,
         index: np.ndarray | None = None) -> np.ndarray:
    """Each found beat against the line through the found beats FEEL_BEATS
    either side of it (itself left out), in samples; NaN where fewer than 4
    of them, or where it is further off than MAX_PUSH_S (a wrong beat).
    `index` is each beat's number (`beat_numbers`), default its position."""
    index = np.arange(beats.size, dtype=np.float64) if index is None else index
    out = np.full(beats.size, np.nan)
    # Neighbours by NUMBER, not by place in the list: once a song has an
    # extra or a skipped beat the two part, and by place the window slid
    # off the beat it was for (Disco Inferno's 12" kept 9 anchors of 1128).
    for i in np.nonzero(found)[0]:
        pick = (np.abs(index - index[i]) <= FEEL_BEATS) & found & (np.arange(beats.size) != i)
        if pick.sum() >= 4:
            slope, icpt = np.polyfit(index[pick], beats[pick], 1)
            off = beats[i] - (slope * index[i] + icpt)
            if abs(off) <= MAX_PUSH_S * rate:
                out[i] = off
    return out


def _near(onsets: np.ndarray, at: np.ndarray, within: float) -> np.ndarray:
    """Whether an onset (sorted) lies within `within` samples of each `at`."""
    if onsets.size == 0:
        return np.zeros(np.shape(at), bool)
    j = np.clip(np.searchsorted(onsets, at), 1, max(onsets.size - 1, 1))
    d = np.minimum(np.abs(onsets[j] - at), np.abs(onsets[j - 1] - at))
    return d < within


def drop_off_beats(beats: np.ndarray, found: np.ndarray, kicks: np.ndarray,
                   period: float, rate: int, phase: int = 0
                   ) -> tuple[np.ndarray, np.ndarray, int, int]:
    """Beats the follower followed on the OFF-beat, taken out.

    Disco's open hi-hat is on every "and", as strong as the beat on the drum
    part, and the follower can slide onto it for a while: Native New Yorker
    at 1:20, where an extra beat half a beat after the last one starts a run
    on the off-beat -- every beat in it numbered as a beat and pinned half a
    beat out. The kick says which is the beat: four on the floor, on it.
    A beat is on the off-beat where, over SLIP_BEATS either side, more of
    them have a kick half a beat away than on them (and at least two do).

    Taken out, not moved onto the kick. Moving was tried first: one beat in
    a run left unmoved, or one moved onto a syncopated kick, sits half a beat
    from its neighbours, and `beat_numbers` cannot tell 1.5 beats from 1 or
    2 -- every beat after it is numbered wrong (Bad Luck's warped copy, 4
    beats moved: bar lines from 8 ms off one tempo to 98; MFSB, by its
    kicks, from 5 ms to 110). Taken out, the beats either side of a run are
    both on the beat, a whole number of beats apart, and the run rides
    between them. A good beat taken out costs one pin, nothing more.
    Returns (beats, found, phase, dropped): `phase` is the downbeat's index
    in what is left. Without kicks (a breakdown), nothing is taken out."""
    beats = np.asarray(beats, dtype=np.float64)
    found = np.asarray(found, dtype=bool)
    kicks = np.sort(np.asarray(kicks, dtype=np.float64))
    if kicks.size == 0 or beats.size == 0:
        return beats, found, phase, 0
    tol = KICK_NEAR_S * rate
    half = period / 2
    on = _near(kicks, beats, tol).astype(int)
    off = (_near(kicks, beats - half, tol) | _near(kicks, beats + half, tol)).astype(int)
    window = np.ones(2 * SLIP_BEATS + 1)
    n_on = np.convolve(on, window, "same")
    n_off = np.convolve(off, window, "same")
    keep = ~((n_off > n_on) & (n_off >= 2))
    kept = np.nonzero(keep)[0]
    if kept.size == 0:
        return beats, found, phase, 0
    # The downbeat's index among what is left: itself, or the beat kept
    # nearest it, a whole number of beats on (`bar_drift_ms` numbers bars
    # from it by time).
    new_phase = int(np.argmin(np.abs(beats[kept] - beats[min(phase, beats.size - 1)])))
    return beats[keep], found[keep], new_phase, int((~keep).sum())


def kick_drift_ms(kicks: np.ndarray, rate: int, length: int, bpm: float,
                  steady: bool) -> dict:
    """How far the KICKS sit off one steady tempo, in ms: per KICK_WINDOW_S
    window, where its kicks fall on a grid at `bpm` (their circular mean,
    folded at one beat; a window with fewer than 6 kicks, or kicks that do
    not agree on one place, is not judged), unwrapped along the song.
    `steady`: the copy should be at `bpm` already, so the windows are read
    against their median; otherwise (the original) against the straight
    line through them, so a drummer whose average tempo is not `bpm` is
    judged on the drift alone.

    The check on a warp that does not lean on the beat-follower: the
    follower run again on the warped drums can lose them as it did on the
    original (Turn the Beat Around read 86 ms after; by its kicks, 5 ms)."""
    kicks = np.asarray(kicks, dtype=np.float64)
    period = 60.0 * rate / bpm
    step = KICK_WINDOW_S * rate
    at, place = [], []
    for a in np.arange(0.0, float(length), step):
        k = kicks[(kicks >= a) & (kicks < a + step)]
        if k.size < 6:
            continue
        z = np.exp(2j * np.pi * k / period).mean()
        if abs(z) < 0.5:
            continue
        # Where its kicks are, not where the window starts: a window the
        # song ends in is short, and its place is read where its kicks are.
        at.append(float(k.mean()))
        place.append(np.angle(z))
    if len(place) < 4:
        return {"median": None, "p90": None, "max": None, "windows": len(place)}
    at = np.array(at)
    place = np.unwrap(np.array(place)) * period / (2 * np.pi)
    if steady:
        off = place - np.median(place)
    else:
        off = place - np.polyval(np.polyfit(at, place, 1), at)
    off = np.abs(off) / rate * 1000
    return {"median": float(np.median(off)), "p90": float(np.percentile(off, 90)),
            "max": float(off.max()), "windows": len(place)}


def time_map(beats: np.ndarray, found: np.ndarray, phase: int, length: int,
             rate: int, mode: str = "feel",
             max_stretch: float | None = None) -> TimeMap | None:
    """The map from the followed beats (`measure_drift.measure`'s "beats",
    "found" and "phase") to a steady grid, in one of MODES. None with fewer
    than two anchors. `max_stretch` defaults to MAX_STRETCH for bar lines
    and MAX_STRETCH_BEAT for beats."""
    if mode not in MODES:
        raise ValueError(f"mode {mode!r}: one of {MODES}")
    if max_stretch is None:
        max_stretch = MAX_STRETCH if mode == "bars" else MAX_STRETCH_BEAT
    beats = np.asarray(beats, dtype=np.float64)
    found = np.asarray(found, dtype=bool)
    index = np.arange(beats.size)
    number = beat_numbers(beats)
    real = np.isfinite(number)
    found = found & real
    offset = np.zeros(beats.size)
    if mode == "bars":
        valid = np.nonzero(real)[0]
        ref = valid[np.argmin(np.abs(valid - phase))]
        on_bar = np.zeros(beats.size, bool)
        on_bar[real] = (number[real] - number[ref]) % BEATS_PER_BAR == 0
        pick = found & on_bar
    elif mode == "beats":
        pick = found.copy()
    else:
        offset = push(beats, found, rate, np.where(real, number, 0.0))
        pick = found & np.isfinite(offset)
    idx = index[pick]
    if idx.size < 2:
        return None
    offered = int(idx.size)
    # The steady beat: a line through the anchors against their numbers, so
    # nothing is pulled more than it must be and the song keeps its average
    # tempo.
    period, _ = np.polyfit(number[idx], beats[idx], 1)

    # The line starts where the drummer's trend puts the first anchor -- its
    # played time less its own push -- so that beat, like every other, lands
    # on the line plus its own push: where it was played. Started from its
    # played time, the first anchor was moved by its push a second time.
    # A beatgrid tag is written on this line (`grid_start`), not at
    # target[0], which carries the first beat's push (2026-12-17).
    start = beats[idx[0]] - offset[idx[0]]

    def grid(i: np.ndarray) -> np.ndarray:
        return start + period * (number[i] - number[idx[0]]) + offset[i]

    # Drop anchors whose segment to the last kept one stretches too far.
    # Kept greedily from the start; a dropped anchor's segment merges into
    # the next, and a next anchor is judged against the last one KEPT.
    keep = [0]
    for j in range(1, idx.size):
        a, b = idx[keep[-1]], idx[j]
        ratio = (grid(b) - grid(a)) / (beats[b] - beats[a])
        if abs(ratio - 1.0) <= max_stretch:
            keep.append(j)
    idx = idx[keep]
    if idx.size < 2:
        return None
    source = beats[idx]
    target = grid(idx)
    tail = length - source[-1]
    length_out = int(round(target[-1] + tail))
    return TimeMap(source=source, target=target, length_in=int(length),
                   length_out=length_out, bpm=60.0 * rate / period,
                   anchors_offered=offered, dropped=offered - int(idx.size),
                   grid_start=float(start))


ENGINES = ("signalsmith", "rubberband")
DEFAULT_ENGINE = "signalsmith"

NATIVE = Path(__file__).resolve().parents[1] / "native"
BUILD_CACHE = Path.home() / "Library" / "Caches" / "LoudnessLab"


def have_rubberband() -> bool:
    return shutil.which("rubberband") is not None


def have_engine(engine: str) -> bool:
    if engine == "rubberband":
        return have_rubberband()
    return shutil.which("clang++") is not None or _signalsmith_built() is not None


def _signalsmith_source_key() -> str:
    """A hash of the stretcher's source and the vendored library: a new
    copy of either builds a new binary."""
    h = hashlib.sha256()
    for f in sorted([NATIVE / "warp_stretch.cpp", *(NATIVE / "vendor").rglob("*.h")]):
        h.update(f.relative_to(NATIVE).as_posix().encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def _signalsmith_built() -> Path | None:
    path = BUILD_CACHE / f"warp_stretch-{_signalsmith_source_key()}"
    return path if path.exists() else None


def signalsmith_binary() -> Path:
    """`native/warp_stretch.cpp` built (clang++ -O3, Accelerate), once per
    version of its source, into BUILD_CACHE."""
    built = _signalsmith_built()
    if built is not None:
        return built
    path = BUILD_CACHE / f"warp_stretch-{_signalsmith_source_key()}"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".building")
    subprocess.run(["clang++", "-std=c++11", "-O3", "-framework", "Accelerate",
                    "-DSIGNALSMITH_USE_ACCELERATE", "-I", str(NATIVE / "vendor"),
                    str(NATIVE / "warp_stretch.cpp"), "-o", str(tmp)],
                   check=True, capture_output=True)
    tmp.replace(path)
    return path


def _map_lines(tmap: TimeMap) -> str:
    return "\n".join(f"{int(round(s))} {int(round(t))}"
                     for s, t in zip(tmap.source, tmap.target)) + "\n"


def stretch(x: np.ndarray, rate: int, tmap: TimeMap,
            engine: str = DEFAULT_ENGINE) -> np.ndarray:
    """`x` (n, channels) stretched with the map, as float32 of exactly
    `tmap.length_out` samples. `engine`: "signalsmith" (MIT, built from
    `native/`) or "rubberband" (GPL, `brew install rubberband`)."""
    if engine not in ENGINES:
        raise ValueError(f"engine {engine!r}: one of {ENGINES}")
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        x = x[:, None]
    gain = STRETCH_PEAK / max(float(np.abs(x).max()), 1e-9)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        mapfile = tmp / "map.txt"
        mapfile.write_text(_map_lines(tmap))
        if engine == "signalsmith":
            src, dst = tmp / "in.f32", tmp / "out.f32"
            np.ascontiguousarray(x * gain, dtype="<f4").tofile(src)
            subprocess.run([str(signalsmith_binary()), str(x.shape[1]), str(rate),
                            str(x.shape[0]), str(tmap.length_out), str(mapfile),
                            str(src), str(dst)], check=True, capture_output=True)
            y = np.fromfile(dst, dtype="<f4").reshape(-1, x.shape[1])
        else:
            if not have_rubberband():
                raise RuntimeError("rubberband is not on PATH (brew install rubberband)")
            src, dst = tmp / "in.wav", tmp / "out.wav"
            wavfile.write(src, rate, x * gain)
            ratio = tmap.length_out / tmap.length_in
            # --ignore-clipping as well as STRETCH_PEAK: should anything still
            # reach full scale, a clipped peak is better than the whole song
            # turned down.
            subprocess.run(["rubberband", "-q", "-3", "--centre-focus", "--ignore-clipping",
                            "-M", str(mapfile), "-t", repr(ratio), str(src), str(dst)],
                           check=True, capture_output=True)
            with warnings.catch_warnings():
                # Rubber Band writes a PEAK chunk scipy does not know.
                warnings.simplefilter("ignore", wavfile.WavFileWarning)
                _, y = wavfile.read(dst)
    y = np.asarray(y, dtype=np.float32) / gain
    if y.ndim == 1:
        y = y[:, None]
    if y.shape[0] < tmap.length_out:
        y = np.pad(y, ((0, tmap.length_out - y.shape[0]), (0, 0)))
    return y[:tmap.length_out]


def residual_ms(beats: np.ndarray, found: np.ndarray, rate: int,
                bars_only: bool = False, phase: int = 0) -> dict:
    """How far the found beats sit off ONE steady tempo (the line through
    them, against their numbers from `beat_numbers`, so an off-beat the
    follower took does not count as a beat), in ms: the drift plus the push
    and pull. `bars_only`: the bar lines alone, the drift without the feel.
    Read before and after a warp to say how much steadier it got."""
    beats = np.asarray(beats, dtype=np.float64)
    found = np.asarray(found, dtype=bool)
    number = beat_numbers(beats)
    use = found & np.isfinite(number)
    if bars_only and use.any():
        real = np.nonzero(np.isfinite(number))[0]
        ref = real[np.argmin(np.abs(real - phase))]
        on_bar = np.zeros(beats.size, bool)
        on_bar[real] = (number[real] - number[ref]) % BEATS_PER_BAR == 0
        use &= on_bar
    i = np.nonzero(use)[0]
    if i.size < 4:
        return {"median": None, "p90": None, "max": None}
    slope, icpt = np.polyfit(number[i], beats[i], 1)
    off = np.abs(beats[i] - (slope * number[i] + icpt)) / rate * 1000
    return {"median": float(np.median(off)), "p90": float(np.percentile(off, 90)),
            "max": float(off.max())}


def bar_drift_ms(beats: np.ndarray, found: np.ndarray, phase: int, rate: int) -> dict:
    """As `residual_ms`, for the bar lines only: the drift without the feel."""
    return residual_ms(beats, found, rate, bars_only=True, phase=phase)
