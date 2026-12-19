"""Stems: a separated drum part to detect kicks on.

Deliberately narrow. The use of a separator here is to FIND things, not
to process them (`subbass --stem-kicks`): `subbass.detect_kicks` looks for kick
onsets in 30-100 Hz of the full mix, which is exactly where the bassline
lives too. A disco octave bass plucks a sharp attack on every off-beat in
that band, and a detector keyed on attack sharpness cannot tell it from a
kick. On a drum stem the bassline has been taken out before the detector
ever sees it.

Nothing separated is ever mixed into the output. The stem decides WHERE
the sub goes; the sub is still added to the untouched original. So a
separation artifact can move a kick marker, and that is all it can do --
it cannot leak into the audio. That is what makes an imperfect separator
safe to use here, and every separator is imperfect.

Two backends:

- `demucs` (htdemucs) is the intended one: better separation, and it runs
  on the GPU on Apple Silicon. Its weights come from dl.fbaipublicfiles.com.
- `spleeter` (4stems) is older and worse, and is here because it is what
  could be measured where this was written: its weights are a GitHub
  release. If the drum stem helps with Spleeter's separation, it will not
  help less with a better one.

Neither is in requirements.txt: PyTorch (or TensorFlow) is a large
install, and only `subbass --stem-kicks` uses a stem. `available()` says
which backends can run, rather than failing halfway through a batch.

Separating is by far the slowest thing the tool does, so what it produced
is kept (`store_kick_source` / `load_kick_source`). Not the stems -- except
the latest run's, for the Stem Mix (`keep_full`, below) -- only
what kick detection reads, which is the drum part's mono sum below a few
hundred hertz. Four full stereo stems of a five-minute track are about
450 MB; this is at most 2.2 MB (five minutes of noise, the worst case for
the compression), and a second run over the same folder with different
settings separates nothing.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import soxr

STEMS = ("drums", "bass", "other", "vocals")
BACKENDS = ("demucs", "demucs-mlx", "spleeter")
# Both models were trained at 44.1 kHz. Feeding them anything else is not
# an error they report -- it is just a worse separation.
MODEL_RATE = 44100

# What the kick source is kept at. `detect_kicks` reads 30-100 Hz and an
# envelope smoothed at 60 Hz, so a few kilohertz holds everything it looks
# at. Measured over the eight synthetic scenarios in
# tools/measure_stem_kicks.py, reading back from 2 kHz found the same kicks
# as the stem itself, every one within 0.42 ms. 8 kHz did too, at four
# times the size.
KICK_SOURCE_RATE = 2000

# The air guide: where the top end is carried by vocals and instruments
# rather than by drums. Measured in the band the exciter works from, as an
# energy envelope at a frame rate far below audio -- the guide moves with
# phrases and hits, not with waveforms.
GUIDE_BAND_HZ = (2000.0, 10000.0)
GUIDE_RATE = 100                # frames a second
GUIDE_SMOOTH_HZ = 8.0           # envelope smoothing: ~20 ms rise and fall

# What the kick report reads besides: the drum part fine enough for the
# machine check, which compares kicks up to 2 kHz (8 kHz holds to 4), and
# the bass part, which it reads only below 120 Hz (the kick source's 2 kHz
# is plenty). Half precision: these are measured, never heard, and float16
# keeps some 60 dB of detail at any level. Kept in the SAME file as what
# processing reads, so a song is separated once, by whichever runs first.
REPORT_DRUMS_RATE = 8000
REPORT_BASS_RATE = KICK_SOURCE_RATE

# Where the app keeps them: stem-cache/ beside its database, which it
# keeps in ~/Music/LoudnessLab (ContentView.databaseURL). The kick report
# uses the same place by default, so a folder checked there is not
# separated again when it is processed, or the other way round.
SHARED_CACHE = Path.home() / "Music" / "LoudnessLab" / "stem-cache"

_loaded: dict[str, object] = {}
# Where the last Demucs separation ran: "mps" (the Mac's GPU), "cuda" or
# "cpu". Read by the processing run's timing line.
last_device: dict[str, str] = {}


def gpu_failure() -> str | None:
    """Why the Mac's GPU was given up on this run, if it was."""
    return _loaded.get("mps_failed")


def available() -> list[str]:
    """The backends whose libraries are importable here."""
    found = []
    if importlib.util.find_spec("demucs") and importlib.util.find_spec("torch"):
        found.append("demucs")
    if importlib.util.find_spec("demucs_mlx") and importlib.util.find_spec("mlx"):
        found.append("demucs-mlx")
    if importlib.util.find_spec("spleeter"):
        found.append("spleeter")
    return found


def _stereo(x: np.ndarray) -> np.ndarray:
    return np.column_stack([x, x]) if x.ndim == 1 else x


# How Demucs is run. The defaults are Demucs's own: a random shift of up
# to half a second, 25% overlap between its 7.8 s pieces, one piece at a
# time on the GPU. `tools/separation_speed.py` measures the alternatives
# on the Mac that will use them -- several pieces at once (`batch`), no
# random shift, less overlap -- and these change only when it says so.
# No random shift: measured on Jeff's Mac (2026-09-29, 3 songs, 9 min of
# music), 4% faster and the SAME kicks every run -- Demucs's own shift
# moved 2.4% of them between runs. Batching gained nothing (2 or 4 pieces
# at once took as long; 8 swapped, 16x slower), less overlap and half
# precision were 3-4x slower on the graphics chip. It is already busy.
DEMUCS = {"batch": 1, "shifts": 0, "overlap": 0.25}


def _demucs_mlx(x: np.ndarray, batch: int = 2, shifts: int = 0,
                overlap: float = 0.25) -> dict[str, np.ndarray]:
    """The same htdemucs, rewritten for Apple's MLX (the `demucs-mlx`
    package): said to be 2.6x faster than PyTorch on the graphics chip
    with the same stems. Jeff asked about it (2026-09-29); the separation
    speed test puts it beside `_demucs` on his Mac before processing uses
    it. Normalised exactly as `_demucs` is: the MLX package's own
    `separate_tensor` does not, and a quiet track would separate as a
    different recording. `batch` 2 is the package's own recommendation."""
    from demucs_mlx import Separator

    key = f"demucs-mlx {batch} {shifts} {overlap}"
    if key not in _loaded:
        _loaded[key] = Separator(model="htdemucs", shifts=shifts,
                                 overlap=overlap, batch_size=batch)
    separator = _loaded[key]
    wav = np.ascontiguousarray(x.T, dtype=np.float32)
    ref = wav.mean(0)
    mean, std = float(ref.mean()), float(ref.std()) or 1.0
    _, parts = separator.separate_tensor((wav - mean) / std)
    last_device["name"] = "mlx"
    return {name: (np.asarray(part) * std + mean).T.astype(np.float32)
            for name, part in parts.items()}


def _demucs(x: np.ndarray, model=None, batch: int | None = None,
            shifts: int | None = None, overlap: float | None = None,
            half: bool = False) -> dict[str, np.ndarray]:
    import torch
    from demucs.apply import apply_model

    if model is None:
        if "demucs" not in _loaded:
            from demucs.pretrained import get_model
            _loaded["demucs"] = get_model("htdemucs")
        model = _loaded["demucs"]
    wav = torch.from_numpy(np.ascontiguousarray(x.T, dtype=np.float32))
    # Demucs normalises its input itself in its own CLI; do the same, or a
    # quiet track is separated as though it were a different recording.
    ref = wav.mean(0)
    mean, std = float(ref.mean()), float(ref.std()) or 1.0

    batch = DEMUCS["batch"] if batch is None else batch
    shifts = DEMUCS["shifts"] if shifts is None else shifts
    overlap = DEMUCS["overlap"] if overlap is None else overlap

    def run(device: str):
        model.to(device).eval()
        with torch.no_grad():
            normalised = ((wav - mean) / std)[None]
            if batch > 1 or shifts == 0 or half:
                return separate_in_batches(model, normalised, device,
                                           overlap=overlap, batch=batch,
                                           half=half)[0]
            return apply_model(model, normalised, device=device, shifts=shifts,
                               split=True, overlap=overlap, progress=False)[0]

    if torch.backends.mps.is_available() and "mps_failed" not in _loaded:
        # Apple's GPU backend has lacked operations Demucs uses in some
        # PyTorch releases. Slower is better than stopping a batch -- but
        # once it has failed, the rest of the run goes straight to the CPU
        # rather than paying for a failed try on every track, and the
        # reason is kept for the run's timing line to say.
        try:
            out = run("mps")
            last_device["name"] = "mps"
        except (RuntimeError, NotImplementedError) as exc:
            _loaded["mps_failed"] = f"{type(exc).__name__}: {exc}"[:200]
            out = run("cpu")
            last_device["name"] = "cpu"
    else:
        last_device["name"] = "cuda" if torch.cuda.is_available() else "cpu"
        out = run(last_device["name"])
    out = out * std + mean
    return {name: out[i].cpu().numpy().T.astype(np.float32)
            for i, name in enumerate(model.sources)}


def separate_in_batches(model, mix, device, overlap: float = 0.25,
                        batch: int = 4, half: bool = False):
    """Demucs's own split-and-blend, with `batch` pieces through the model
    at once instead of one: the same pieces, padded the same way, blended
    with the same triangular weights -- `apply_model(..., shifts=0)`
    exactly, but the GPU gets several pieces per call instead of one.
    `mix` is (1, channels, samples); the result (1, sources, channels,
    samples). Tested against `apply_model` itself (tests/test_stems).

    `half`: the model's arithmetic in 16-bit on the Mac's graphics chip
    (autocast, so operations that need 32 bits keep them). Only there:
    elsewhere it raises, and the speed test reports it as not available."""
    if half and str(device) != "mps":
        raise ValueError("half precision is only tried on the Mac's graphics chip")
    import torch
    from demucs.apply import BagOfModels, TensorChunk
    from demucs.htdemucs import HTDemucs
    from demucs.utils import center_trim

    if isinstance(model, BagOfModels):
        members = list(zip(model.models, model.weights))
    else:
        members = [(model, [1.0] * len(model.sources))]
    estimates, totals = 0.0, [0.0] * len(model.sources)
    for member, weights in members:
        member.to(device).eval()
        out = _split_batched(member, mix, device, overlap, batch,
                             torch, TensorChunk, HTDemucs, center_trim, half)
        for k, weight in enumerate(weights):
            out[:, k] *= weight
            totals[k] += weight
        estimates = estimates + out
    for k in range(estimates.shape[1]):
        estimates[:, k] /= totals[k]
    return estimates


def _split_batched(model, mix, device, overlap, batch, torch, TensorChunk,
                   HTDemucs, center_trim, half=False):
    channels, length = mix.shape[1], mix.shape[2]
    out = torch.zeros(1, len(model.sources), channels, length, device=mix.device)
    sum_weight = torch.zeros(length, device=mix.device)
    segment_length = int(model.samplerate * model.segment)
    stride = int((1 - overlap) * segment_length)
    weight = torch.cat([torch.arange(1, segment_length // 2 + 1, device=device),
                        torch.arange(segment_length - segment_length // 2, 0, -1,
                                     device=device)])
    weight = weight / weight.max()
    pieces = []
    for offset in range(0, length, stride):
        chunk = TensorChunk(mix, offset, segment_length)
        valid = (model.valid_length(chunk.length)
                 if hasattr(model, "valid_length") else chunk.length)
        pieces.append((offset, chunk, valid))

    def flush(group):
        stacked = torch.cat([chunk.padded(valid).to(device)
                             for _, chunk, valid in group], dim=0)
        with torch.no_grad():
            if half:
                with torch.autocast(device_type="mps", dtype=torch.float16):
                    results = model(stacked)
                results = results.float()
            else:
                results = model(stacked)
        for (offset, chunk, _), result in zip(group, results):
            trimmed = center_trim(result[None], chunk.length)
            n = trimmed.shape[-1]
            out[..., offset:offset + n] += (weight[:n] * trimmed).to(mix.device)
            sum_weight[offset:offset + n] += weight[:n].to(mix.device)

    group = []
    for piece in pieces:
        # Only pieces padded to the same length go through together.
        if group and (len(group) == batch or group[0][2] != piece[2]):
            flush(group)
            group = []
        group.append(piece)
    if group:
        flush(group)
    return out / sum_weight


def _spleeter(x: np.ndarray) -> dict[str, np.ndarray]:
    if "spleeter" not in _loaded:
        from spleeter.separator import Separator
        _loaded["spleeter"] = Separator("spleeter:4stems")
    out = _loaded["spleeter"].separate(x.astype(np.float32))
    return {name: np.asarray(out[name], dtype=np.float32) for name in STEMS}


def separate(x: np.ndarray, rate: int, backend: str = "demucs",
             model=None, options: dict | None = None) -> dict[str, np.ndarray]:
    """Split a track into drums, bass, other and vocals.

    Every stem comes back at `rate` and exactly as long as `x`, so a sample
    offset found in a stem is the same offset in the original. That is the
    property the kick detector depends on; a stem a few samples short would
    put every burst a few samples early.

    `model` is for tests: a Demucs model to use instead of loading htdemucs.
    `options` overrides `DEMUCS` for this call (batch, shifts, overlap):
    what the separation speed test compares.
    """
    if backend not in BACKENDS:
        raise ValueError(f"unknown separator {backend!r}; one of {BACKENDS}")
    if backend not in available():
        raise RuntimeError(
            f"{backend} is not installed in this environment "
            f"(available: {', '.join(available()) or 'none'})")
    source = _stereo(np.asarray(x, dtype=np.float64))
    n = source.shape[0]
    at_model = (soxr.resample(source, rate, MODEL_RATE, quality="VHQ")
                if rate != MODEL_RATE else source)
    if backend == "demucs":
        stems = _demucs(at_model, model, **(options or {}))
    elif backend == "demucs-mlx":
        stems = _demucs_mlx(at_model, **(options or {}))
    else:
        stems = _spleeter(at_model)

    out = {}
    for name in STEMS:
        stem = stems[name].astype(np.float64)
        if rate != MODEL_RATE:
            stem = soxr.resample(stem, MODEL_RATE, rate, quality="VHQ")
        if stem.shape[0] < n:
            stem = np.pad(stem, ((0, n - stem.shape[0]), (0, 0)))
        out[name] = stem[:n].astype(np.float32)
    return out


def audio_key(x: np.ndarray) -> str:
    """What a stored kick source is filed under: a hash of the decoded audio.

    Of the audio and not of the file, because Serato rewrites a file's tags
    whenever a cue point moves. A key over the file's bytes would throw
    the separation away every time that happened, for audio that had not
    changed at all.
    """
    return hashlib.sha1(np.ascontiguousarray(x, dtype=np.float32).tobytes()).hexdigest()


def _cache_path(cache_dir: Path, key: str) -> Path:
    return Path(cache_dir) / key[:2] / f"{key}.npz"


def _band_envelope(y: np.ndarray, rate: int) -> np.ndarray:
    """Energy in GUIDE_BAND_HZ, smoothed and sampled at GUIDE_RATE."""
    from scipy.signal import butter, sosfiltfilt
    mono = np.asarray(y, dtype=np.float64)
    mono = mono.mean(axis=1) if mono.ndim == 2 else mono
    band = sosfiltfilt(butter(4, GUIDE_BAND_HZ, btype="band", fs=rate,
                              output="sos"), mono)
    env = sosfiltfilt(butter(2, GUIDE_SMOOTH_HZ, btype="low", fs=rate,
                             output="sos"), band * band)
    step = rate // GUIDE_RATE
    return np.maximum(env[::step], 0.0).astype(np.float32)


def _mono(y: np.ndarray) -> np.ndarray:
    y = np.asarray(y, dtype=np.float64)
    return y.mean(axis=1) if y.ndim == 2 else y


def store_kick_source(cache_dir: Path, x: np.ndarray, rate: int,
                      drums: np.ndarray,
                      others: list[np.ndarray] | None = None,
                      bass: np.ndarray | None = None) -> Path:
    """Keep what `detect_kicks` needs from a drum stem of `x` -- and, given
    the other stems (`others`: vocals, other), the air guide too, and given
    the `bass`, what the kick report reads (`load_report_parts`)."""
    mono = _mono(drums)
    small = soxr.resample(mono, rate, KICK_SOURCE_RATE, quality="VHQ")
    path = _cache_path(cache_dir, audio_key(x))
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written aside and renamed, so a run stopped mid-write cannot leave a
    # truncated file that the next run reads as a stem.
    partial = path.with_name(path.stem + ".partial.npz")
    extra = {}
    if others is not None:
        extra = {"guide_drums": _band_envelope(drums, rate),
                 "guide_tonal": _band_envelope(sum(others), rate)}
    if bass is not None:
        extra["report_drums"] = soxr.resample(
            mono, rate, REPORT_DRUMS_RATE, quality="VHQ").astype(np.float16)
        extra["report_bass"] = soxr.resample(
            _mono(bass), rate, REPORT_BASS_RATE, quality="VHQ").astype(np.float16)
    # What was kept before and is not given now -- the air guide, when the
    # report adds its parts to what processing separated -- is kept.
    earlier = {}
    if path.exists():
        with np.load(path) as stored:
            earlier = {k: stored[k] for k in stored.files}
    np.savez_compressed(partial, **{**earlier, **extra,
                                    "drums": small.astype(np.float32),
                                    "length": np.int64(x.shape[0]),
                                    "rate": np.int64(rate)})
    partial.replace(path)
    return path


def load_kick_source(cache_dir: Path, x: np.ndarray,
                     rate: int) -> np.ndarray | None:
    """The stored drum source for `x`, as a (n, 2) array at `rate` exactly
    as long as `x`, or None if this audio was never separated."""
    path = _cache_path(cache_dir, audio_key(x))
    if not path.exists():
        return None
    with np.load(path) as stored:
        small = stored["drums"].astype(np.float64)
    mono = soxr.resample(small, KICK_SOURCE_RATE, rate, quality="VHQ")
    n = x.shape[0]
    mono = np.pad(mono, (0, max(0, n - mono.size)))[:n]
    return np.column_stack([mono, mono]).astype(np.float32)


def has_kick_source(cache_dir: Path, x: np.ndarray, guide: bool = False,
                    report: bool = False) -> bool:
    """Whether `x` was separated -- and, with `guide`, whether the air guide
    was kept too, and with `report`, what the kick report reads. What was
    kept before either existed has only the drums, so asking for them
    separates once more."""
    path = _cache_path(cache_dir, audio_key(x))
    if not path.exists():
        return False
    if not (guide or report):
        return True
    with np.load(path) as stored:
        return ((not guide or "guide_tonal" in stored.files)
                and (not report or "report_bass" in stored.files))


def load_report_parts(cache_dir: Path, x: np.ndarray,
                      rate: int) -> dict[str, np.ndarray] | None:
    """{"drums", "bass"} for the kick report, each (n, 2) at `rate` exactly
    as long as `x`, or None if not kept."""
    path = _cache_path(cache_dir, audio_key(x))
    if not path.exists():
        return None
    with np.load(path) as stored:
        if "report_bass" not in stored.files:
            return None
        kept = {"drums": (stored["report_drums"], REPORT_DRUMS_RATE),
                "bass": (stored["report_bass"], REPORT_BASS_RATE)}
        out = {}
        for name, (small, at) in kept.items():
            mono = soxr.resample(small.astype(np.float64), at, rate, quality="VHQ")
            mono = np.pad(mono, (0, max(0, x.shape[0] - mono.size)))[:x.shape[0]]
            out[name] = np.column_stack([mono, mono]).astype(np.float32)
    return out


def load_air_guide(cache_dir: Path, x: np.ndarray,
                   rate: int) -> np.ndarray | None:
    """Per sample of `x`, 0 to 1: the share of the 2-10 kHz energy that
    vocals and instruments carry rather than drums. None if not kept.

    The exciter multiplies its harmonics by this, so air lands where the
    top end is a voice, a string, a synth -- and backs off where it is
    hi-hats and cymbals, which are bright already and which an exciter
    turns to grit.
    """
    path = _cache_path(cache_dir, audio_key(x))
    if not path.exists():
        return None
    with np.load(path) as stored:
        if "guide_tonal" not in stored.files:
            return None
        tonal = stored["guide_tonal"].astype(np.float64)
        drums = stored["guide_drums"].astype(np.float64)
    total = tonal + drums
    share = np.where(total > 0, tonal / np.maximum(total, 1e-30), 0.0)
    frames = np.arange(share.size) * (rate // GUIDE_RATE)
    return np.interp(np.arange(x.shape[0]), frames, share).astype(np.float32)


def keep_extra(cache_dir: Path, x: np.ndarray, arrays: dict[str, np.ndarray]) -> Path:
    """Add `arrays` to what is kept for `x`, keeping everything already
    there: for a measuring tool's own summaries of a separation
    (tools/measure_drift.py keeps its bleed envelopes here), so a song is
    still separated once whichever tool runs first."""
    path = _cache_path(cache_dir, audio_key(x))
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.stem + ".partial.npz")
    earlier = {}
    if path.exists():
        with np.load(path) as stored:
            earlier = {k: stored[k] for k in stored.files}
    np.savez_compressed(partial, **{**earlier, **arrays})
    partial.replace(path)
    return path


def load_extra(cache_dir: Path, x: np.ndarray,
               names: tuple[str, ...]) -> dict[str, np.ndarray] | None:
    """The arrays `keep_extra` kept for `x` under `names`, or None unless
    every one of them was."""
    path = _cache_path(cache_dir, audio_key(x))
    if not path.exists():
        return None
    with np.load(path) as stored:
        if not all(n in stored.files for n in names):
            return None
        return {n: stored[n] for n in names}


# The full stems, kept for the Stem Mix (stemmix.prepare) so a track the
# latest processing run separated opens without separating again. Under
# `full/<audio key>/` in the cache: one 24-bit stereo FLAC a stem, each
# scaled under full scale (a stem can peak over it) with the scale in
# full.json. About 100 MB for five minutes of music, so only the latest
# run's are kept (`subbass --keep-stems` prunes the rest). 24 bits is
# exact enough: the mix's residual is taken against these very stems, so
# at 0 dB on every fader the track still sums back exactly.
FULL_DIR = "full"
FULL_INFO = "full.json"


def _full_dir(cache_dir: Path, key: str) -> Path:
    return Path(cache_dir) / FULL_DIR / key


def keep_full(cache_dir: Path, x: np.ndarray, rate: int,
              parts: dict[str, np.ndarray]) -> Path:
    """Keep the four stems of `x` whole, for the Stem Mix."""
    key = audio_key(x)
    target = _full_dir(cache_dir, key)
    partial = target.with_name(key + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    scale = {}
    for name in STEMS:
        y = _stereo(np.asarray(parts[name], dtype=np.float32))
        peak = float(np.max(np.abs(y))) if y.size else 0.0
        scale[name] = peak / 0.999 if peak > 0.999 else 1.0
        command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "f32le",
                   "-ar", str(rate), "-ac", "2", "-i", "-", "-c:a", "flac",
                   "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
                   str(partial / f"{name}.flac")]
        result = subprocess.run(command, input=(y / np.float32(scale[name]))
                                .astype("<f4").tobytes(), capture_output=True)
        if result.returncode != 0:
            shutil.rmtree(partial, ignore_errors=True)
            raise RuntimeError(result.stderr.decode(errors="replace").strip()[:200])
    (partial / FULL_INFO).write_text(json.dumps(
        {"rate": rate, "frames": int(x.shape[0]), "scale": scale}))
    shutil.rmtree(target, ignore_errors=True)
    partial.replace(target)
    return target


def has_full(cache_dir: Path, x: np.ndarray) -> bool:
    return (_full_dir(cache_dir, audio_key(x)) / FULL_INFO).exists()


def load_full(cache_dir: Path, x: np.ndarray,
              rate: int) -> dict[str, np.ndarray] | None:
    """The four stems `keep_full` kept for `x`, each (n, 2) float32 at
    `rate` and exactly as long as `x`, or None if they were not kept (or
    were kept at another rate)."""
    folder = _full_dir(cache_dir, audio_key(x))
    try:
        info = json.loads((folder / FULL_INFO).read_text())
    except (OSError, ValueError):
        return None
    if info.get("rate") != rate:
        return None
    n = x.shape[0]
    out = {}
    for name in STEMS:
        result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error",
                                 "-i", str(folder / f"{name}.flac"),
                                 "-f", "f32le", "-ac", "2", "-"],
                                capture_output=True)
        if result.returncode != 0:
            return None
        y = np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)
        y = y * np.float32(info["scale"].get(name, 1.0))
        if y.shape[0] < n:
            y = np.pad(y, ((0, n - y.shape[0]), (0, 0)))
        out[name] = np.ascontiguousarray(y[:n], dtype=np.float32)
    return out


def prune_full(cache_dir: Path, keep: set[str]) -> int:
    """Remove the kept stems of every track not in `keep` (audio keys);
    how many were removed."""
    root = Path(cache_dir) / FULL_DIR
    removed = 0
    for folder in (root.iterdir() if root.is_dir() else []):
        if folder.name not in keep:
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


# What each kept array is sampled at, for `retime_entry`.
_KEPT_RATES = {"drums": KICK_SOURCE_RATE, "guide_drums": GUIDE_RATE,
               "guide_tonal": GUIDE_RATE, "report_drums": REPORT_DRUMS_RATE,
               "report_bass": REPORT_BASS_RATE}


def retime_entry(cache_dir: Path, x: np.ndarray, y: np.ndarray,
                 back: "Callable[[np.ndarray], np.ndarray]") -> bool:
    """File what was kept for `x` under `y` too, `y` being `x` warped onto a
    steady tempo (`steady.py`): every kept part moved onto y's timeline, so
    the stages after the warp find their drum part without separating the
    song again. `back` takes times in y (s) to times in x. Each part is read
    at the place in x its moment came from (linear interpolation at the
    part's own rate: the kick finder reads a drum part at 2 kHz, the air
    guide an envelope at 100 Hz -- a few percent of varispeed is nothing to
    either). What is kept at a rate this does not know is left out, and the
    tool that wants it separates. False if nothing was kept for `x`."""
    path = _cache_path(cache_dir, audio_key(x))
    if not path.exists():
        return False
    with np.load(path) as stored:
        kept = {k: stored[k] for k in stored.files}
    out = {}
    seconds = y.shape[0] / float(kept.get("rate", 48000))
    for name, rate in _KEPT_RATES.items():
        if name not in kept:
            continue
        part = kept[name]
        n = int(round(seconds * rate))
        src = back(np.arange(n) / rate) * rate
        moved = np.interp(src, np.arange(part.shape[0]), part.astype(np.float64))
        out[name] = moved.astype(part.dtype)
    if "drums" not in out:
        return False
    target = _cache_path(cache_dir, audio_key(y))
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.stem + ".partial.npz")
    np.savez_compressed(partial, **out, length=np.int64(y.shape[0]),
                        rate=kept.get("rate", np.int64(48000)))
    partial.replace(target)
    return True
