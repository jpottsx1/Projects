"""Air: harmonics where a shelf has nothing to lift.

This one is different from everything else here and the difference matters.
Every other stage restores something the measurement says was taken away:
a clipped peak, a flattened attack, a squashed chorus, an octave that a
1979 cutting lathe could not hold. This stage INVENTS. It generates
harmonics that were never in the recording, from content that was, and
mixes them in.

That is what an Aphex Aural Exciter does and why it exists. A high shelf
multiplies what is in the band, so where a band is empty -- a lossy codec
cut it, a tape rolled off -- a shelf raises the noise under it and nothing
else. A harmonic generator takes the octave BELOW and folds its overtones
upward, so 5 kHz of material becomes 10 and 15 and 20 kHz of new content.
Musically related to the source, which is why it reads as detail rather
than as hiss.

Because it invents, it is off by default and it is a taste control. What
it is NOT allowed to be is dishonest: the report says how much energy was
added and where, so "subtle" can be checked rather than assumed.

Aliasing is the whole engineering problem. A non-linearity generates
harmonics without end, and every one above Nyquist folds back down as an
inharmonic product -- which is grit, not air, and lands in exactly the
region being polished. Measured on a 7 kHz tone at 48 kHz: the 4th and
5th harmonics fold to 20 kHz and 13 kHz at -29.6 and -38.8 dB. Run the
non-linearity at 4x and filter on the way back and those become -91.1 and
-97.7 dB. Sixty decibels, for one resampling either side.

The 4x up and down is `soxr` (libsoxr) rather than scipy's
`resample_poly` -- same job, a purpose-built C resampler instead of
scipy's general one, and about 4x faster on a full track, measured.
`TestAliasing` in `tests/test_air.py` is what actually enforces the
sixty decibels above; it passes unchanged, so re-measuring the exact
pair for this resampler was not worth guessing at a different
methodology.
"""

from __future__ import annotations

import numpy as np
import soxr
from scipy.signal import butter, sosfilt, sosfiltfilt

from . import bs1770

DEFAULT_AIR_DB = 0.0            # off
# Where the source material is taken from. The harmonics land an octave
# and more above this, so 3.5 kHz feeds 7 kHz upward -- presence and air,
# not the sibilance region, which is what a lower tune would emphasise.
DEFAULT_TUNE_HZ = 3500.0
# The band the amount is measured in: the top octave. The control means
# "raise this band by N dB", a statement that can be checked afterwards
# rather than a mix knob. It was 8-20 kHz, and that band is mostly hi-hats:
# on a tape-rolled-off track, +1 dB "of 8-20 kHz" lifted 16-20 kHz by 27 dB
# and 8-12 kHz by 0.3 -- so the number said nothing about what changed,
# and sizing it against a reference read Night Fever's bright hi-hats as
# "top end enough" (2026-09-28). Measured per unit in the top octave:
#
#                      +12 dB costs: peak    8-12 kHz
#   tape roll-off                   -0.04     +0.01
#   codec cut at 16 kHz             -0.16     +0.02
#   full, bright top end           +10.64     +2.74
#
# so sized per track, the tracks missing a top octave get plenty for
# nothing, and a bright one gets little, where it would cost.
BAND_LOW_HZ = 16000.0
BAND_HIGH_HZ = 20000.0
OVERSAMPLE = 4
# Asymmetry. A symmetric curve gives odd harmonics only, which is the
# harder, hollower sound; the offset tips it so even orders come through
# too, and the second harmonic is the one that reads as sweetness.
BIAS = 0.35
# Measured, not picked. The band energy is normalised, so drive does not
# change how much air comes out -- it changes what it COSTS in peak, and
# that cost is a U. Asking +3 dB on a fixture with everything above 16 kHz
# removed:
#
#   drive   0.25   0.50   0.75   1.00   1.50   2.00   3.00
#   peak +  2.50   2.11   2.47   2.79   3.34   3.77   4.33
#
# with the 16-22 kHz content flat at -45.1 to -45.4 throughout. Half is
# the floor of that curve: low enough that the residue is mostly second
# harmonic and therefore smooth, high enough that it does not need a large
# mix gain to reach the target.
DRIVE = 0.5
# Below this there is nothing up there to make harmonics FROM, and what
# the stage would be exciting is the noise floor.
MIN_SOURCE_DBFS = -60.0
# How far air may raise the track's peak, whatever amount is asked for. The
# harmonics grow with the square of the source, so on a track that already
# has a top octave the gain that lifts it runs to hundreds and turns every
# bright hit into a spike. Measured 2026-12-06, +5.5 dB on every track of a
# disco folder: a medley peaking at +2.4 dBFS came out at +31, and the
# levelling turned it down 23 dB to fit. Where this stops the amount short,
# the report says what the band got.
MAX_PEAK_RISE_DB = 1.0


def _band(x: np.ndarray, rate: int, low: float, high: float) -> np.ndarray:
    """Just the band the amount is measured in."""
    top = min(high, rate * 0.49)
    if top <= low:
        return np.zeros_like(x)
    return sosfiltfilt(butter(4, [low, top], btype="band", fs=rate,
                              output="sos"), x, axis=0)


def _band_energy(x: np.ndarray, rate: int, low: float, high: float) -> float:
    band = _band(x, rate, low, high)
    return float(np.mean(band * band))


def _blank(note: str | None = None) -> dict:
    return {"applied": False, "amount_db": 0.0, "measured_db": 0.0,
            "tune_hz": None, "peak_change_db": 0.0, "lufs_change_db": 0.0,
            "guided": False, "peak_limited": False, "note": note}


# The oversampled middle runs a block at a time. At 4x, a four-minute
# stereo track is 92 million samples an array, 740 MB in float64, and the
# whole-track version peaked at 2 GB a track -- with two tracks in flight
# and Demucs beside them, enough to send a Mac to swap (measured here: 21.6
# s and +2025 MB for four minutes). Each block carries MARGIN_S of the
# track either side, so the resampler's filters see what they would have
# seen on the whole track, and the margins are cut away after; the tanh
# between is sample by sample. The result is the whole-track one to within
# rounding (tests/test_air).
BLOCK_S = 20.0
MARGIN_S = 0.25


def _harmonics(source: np.ndarray, rate: int, drive: float, bias: float
               ) -> np.ndarray:
    """What the curve adds to `source` that is not `source`: up, distort,
    remove the linear part, down. Block by block; see BLOCK_S."""
    n = source.shape[0]
    block, margin = int(BLOCK_S * rate), int(MARGIN_S * rate)
    out = np.zeros(source.shape, dtype=np.float64)
    # Subtract the curve's own small-signal gain, leaving only what is
    # genuinely non-linear. Without this the stage is mostly a high shelf
    # with a little distortion on it: tanh is very nearly linear near the
    # origin, so the "harmonic" path carries a scaled copy of the source,
    # it adds COHERENTLY with the dry signal, and the amount overshoots --
    # measured, +1 dB asked for came back as +3.13. It also makes the
    # whole argument for the stage false, since a shelf would then do the
    # same thing.
    #
    # The gain to remove is the derivative at zero: d/du tanh(drive*u +
    # bias) = drive * (1 - tanh^2(bias)).
    linear = drive * (1 - np.tanh(bias) ** 2)
    offset = np.tanh(bias)
    for start in range(0, n, block):
        stop = min(n, start + block)
        lo, hi = max(0, start - margin), min(n, stop + margin)
        up = soxr.resample(source[lo:hi], rate, rate * OVERSAMPLE, quality="VHQ")
        # tanh(drive*up + bias) - tanh(bias) - linear*up, in place: a
        # block's worth of memory, once.
        shaped = up * drive
        shaped += bias
        np.tanh(shaped, out=shaped)
        shaped -= offset
        up *= linear
        shaped -= up
        del up
        down = soxr.resample(shaped, rate * OVERSAMPLE, rate, quality="VHQ")
        del shaped
        piece = down[start - lo:start - lo + (stop - start)]
        out[start:start + piece.shape[0]] = piece
    return out


def gain_from_stats(before: float, cross: float, added: float,
                    amount_db: float) -> float:
    """The mix gain that lifts the band by `amount_db`, from the three sums
    `_air_plan` keeps: what the stem mix sizes its air slider with, and
    what `excite` uses. The app's `StemMix.quadraticGain` is this."""
    if added <= 0:
        return 0.0
    wanted = before * (10 ** (amount_db / 10) - 1.0)
    return float((-cross + np.sqrt(cross * cross + added * wanted)) / added)


def gain_under_peak(x: np.ndarray, harmonics: np.ndarray,
                    rise_db: float = MAX_PEAK_RISE_DB) -> float:
    """The most gain `harmonics` can have before `x` plus them peaks more
    than `rise_db` above `x`'s own peak. Exact, sample by sample: each one
    has the ceiling less itself to spare, in the direction it is pushed."""
    if not x.size:
        return float("inf")
    ceiling = float(np.abs(x).max()) * 10 ** (rise_db / 20)
    most, block = float("inf"), 1 << 20
    for start in range(0, x.shape[0], block):
        push = harmonics[start:start + block]
        room = ceiling - x[start:start + block] * np.sign(push)
        size = np.abs(push)
        moved = size > 1e-9    # less than that is not a push, and overflows
        if moved.any():
            most = min(most, float((room[moved] / size[moved]).min()))
    return most


def _air_plan(x: np.ndarray, rate: int, tune_hz: float, drive: float,
              bias: float, guide: np.ndarray | None) -> dict:
    """Everything `excite` works out before the amount: the harmonics
    (guided, where there is a guide) and the band sums the gain is solved
    from -- `before`, `cross`, `added` unguided, as the gain is set, and
    `guided_cross`, `guided_added` for what the band then actually does.
    `{"note": why}` where there is nothing to make air from."""
    source = sosfiltfilt(butter(4, tune_hz, btype="high", fs=rate,
                                output="sos"), x, axis=0)
    level = float(np.sqrt(np.mean(source * source))) if source.size else 0.0
    if level <= 10 ** (MIN_SOURCE_DBFS / 20):
        return {"note": f"nothing above {tune_hz / 1000:.1f} kHz to make "
                        f"harmonics from"}

    # Up, distort, down. The resampler filters on the way back, which is
    # what keeps the folded harmonics out; see the module docstring for
    # what it costs not to.
    #
    # soxr rather than scipy's resample_poly: same job (polyphase, filtered
    # resampling), a purpose-built C library instead of scipy's general
    # one -- about 4x faster on a full track, measured. `VHQ` because this
    # is exactly the aliasing suppression the module docstring measured and
    # the margin costs little next to that 4x.
    harmonics = _harmonics(source, rate, drive, bias)
    # Memory: every array here is the whole track, 180 MB for four minutes
    # of stereo float64. A track peaked at 3.7 GB on Jeff's Mac with four at
    # a time, and swapped, so each is let go as soon as it is done with.
    del source

    # Again, and causally this time. An asymmetric curve rectifies, so it
    # produces DC and a spray of difference tones BELOW the tune frequency
    # -- and those are the ones that sound like distortion rather than
    # like air. Only what the stage generated upward survives this.
    harmonics = sosfilt(butter(4, tune_hz, btype="high", fs=rate,
                               output="sos"), harmonics, axis=0)

    dry = _band(x, rate, BAND_LOW_HZ, BAND_HIGH_HZ)
    wet = _band(harmonics, rate, BAND_LOW_HZ, BAND_HIGH_HZ)
    before, added = _mean_product(dry, dry), _mean_product(wet, wet)
    if added <= 0 or before <= 0:
        return {"note": "no usable band energy to work with"}
    # Solve for the gain exactly rather than assuming the two are
    # uncorrelated. They are not: the second harmonic of 4-8 kHz material
    # lands at 8-16 kHz, where the source already lives, so there is a
    # cross term and it does not vanish. Treating the addition as
    # incoherent undershot by about 18% at every setting -- +3.0 dB asked
    # for came back as +2.45.
    #
    #   (dry + g*wet)^2 = dry^2 + 2*g*cross + g^2*wet^2 = dry^2 * 10^(a/10)
    #
    # which is a quadratic in g with one positive root.
    cross = _mean_product(dry, wet)
    plan = {"before": before, "cross": cross, "added": added}

    if guide is not None:
        harmonics *= np.asarray(guide, dtype=np.float64)[:, None]
        # The band filter is linear, so the band of the result is the dry
        # band plus the band of what was added: filter only the guided
        # harmonics, not the whole result again.
        wet = _band(harmonics, rate, BAND_LOW_HZ, BAND_HIGH_HZ)
        cross, added = _mean_product(dry, wet), _mean_product(wet, wet)
    del dry, wet
    plan.update(harmonics=harmonics, guided_cross=cross, guided_added=added,
                # On the harmonics as they go in, so after the guide.
                max_gain=gain_under_peak(x, harmonics))
    return plan


def excite(x: np.ndarray, rate: int, amount_db: float = DEFAULT_AIR_DB,
           tune_hz: float = DEFAULT_TUNE_HZ,
           drive: float = DRIVE, bias: float = BIAS,
           guide: np.ndarray | None = None,
           measure=None) -> tuple[np.ndarray, dict]:
    """Add `amount_db` of generated harmonics to the top octave (16-20 kHz).

    The amount is measured, not mixed: the harmonic signal is scaled so the
    band actually rises by the figure asked for -- or by as much as fits
    under MAX_PEAK_RISE_DB -- and the report says what it rose by. A mix control that means "some" is how an exciter ends up
    used at three times the intended depth.

    `guide`, per sample 0 to 1 (see `stems.load_air_guide`), is where the
    air goes. The gain is set exactly as without it, and the harmonics are
    then scaled by it: where the guide is open the track gets precisely the
    air `amount_db` would give it unguided, and less where the drums carry
    the top end. Subtler overall by design; `measured_db` is what the band
    rose by across the whole track.
    """
    if amount_db <= 0:
        return x, _blank("no air asked for")
    report = _blank()
    report["tune_hz"] = float(tune_hz)
    plan = _air_plan(x, rate, tune_hz, drive, bias, guide)
    if "note" in plan:
        report["note"] = plan["note"]
        return x, report
    harmonics, before = plan.pop("harmonics"), plan["before"]
    gain = gain_from_stats(before, plan["cross"], plan["added"], amount_db)
    if gain > plan["max_gain"]:
        gain, report["peak_limited"] = plan["max_gain"], True
    if guide is not None:
        report["guided"] = True
        report["guide_mean"] = float(np.mean(guide))
    cross, added = plan["guided_cross"], plan["guided_added"]
    # (dry + g*wet)^2 again, from the three sums already in hand.
    after = before + 2 * gain * cross + gain * gain * added
    harmonics *= gain
    harmonics += x
    y = harmonics.astype(x.dtype)
    del harmonics

    # `measure` lets the chain hand in one that remembers: the result is
    # measured again straight after this, and each is a whole-track
    # loudness and true-peak pass (about 5 s on a long track).
    measure = measure or bs1770.measure
    was, now = measure(x), measure(y)
    report.update({
        "applied": True,
        "amount_db": float(amount_db),
        # What the band actually did, which is the number worth reading.
        "measured_db": float(10 * np.log10(after / before)) if before > 0 else 0.0,
        "peak_change_db": _delta(now["true_peak_dbtp"], was["true_peak_dbtp"]),
        "lufs_change_db": _delta(now["lufs_i"], was["lufs_i"]),
    })
    return y, report


def _mean_product(a: np.ndarray, b: np.ndarray) -> float:
    """mean(a * b) without the whole-track product array."""
    return float(np.einsum("ij,ij->", a, b) / a.size) if a.ndim == 2 else \
        float(np.dot(a, b) / a.size)


def _delta(after: float | None, before: float | None) -> float:
    if after is None or before is None:
        return 0.0
    return float(after - before)


def summarise(reports: list[dict]) -> str:
    done = [r for r in reports if r.get("applied")]
    if not reports:
        return "  Air: not asked for."
    if not done:
        return (f"  Air: nothing to work from on any of {len(reports)} "
                f"track(s).")
    asked = np.median([r["amount_db"] for r in done])
    got = np.median([r["measured_db"] for r in done])
    loud = np.median([r["lufs_change_db"] for r in done])
    return (f"  Air: {len(done)} of {len(reports)} excited. top octave up "
            f"{got:+.2f} dB against {asked:+.1f} asked, loudness "
            f"{loud:+.2f} dB.\n"
            f"    These harmonics were not in the recording. This is the one "
            f"stage here that\n"
            f"    invents rather than restores, so listen before committing "
            f"a folder to it.")
