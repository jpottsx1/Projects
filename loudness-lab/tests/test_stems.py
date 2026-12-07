"""Kick detection on a drum stem.

The scenarios come from tools/measure_stem_kicks.py, which builds tracks
with known kick times. The drum part used here is the TRUE one, from
before the mix -- a perfect separator. That pins what this code does with
a stem; how good a real separator's stem is gets measured by the tool,
not asserted here, because it cannot be run without the model weights.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from scipy.signal import butter, sosfiltfilt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from loudnesslab import air, cli, decode, render, stems, subbass  # noqa: E402
import measure_stem_kicks as fixtures  # noqa: E402

RATE = fixtures.RATE
HAVE_DEMUCS = (importlib.util.find_spec("demucs") is not None
               and importlib.util.find_spec("torch") is not None)


class TestDetectionOnAStem(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mix, cls.drums, cls.truth = fixtures.programme("octave", seconds=20.0)

    def test_the_mix_mistakes_an_octave_bass_for_kicks(self):
        # The reason for the stem. If this starts passing cleanly on the
        # mix, the case for separating has to be made again.
        kicks, _ = subbass.detect_kicks(self.mix, RATE)
        _, precision, _ = fixtures.score(kicks, self.truth)
        self.assertLess(precision, 0.6)

    def test_the_drum_stem_finds_only_the_kicks(self):
        kicks, _ = subbass.detect_kicks(self.mix, RATE, self.drums)
        recall, precision, offset = fixtures.score(kicks, self.truth)
        self.assertGreaterEqual(recall, 0.98)
        self.assertGreaterEqual(precision, 0.98)
        self.assertLess(offset, 10.0)

    def test_a_kick_buried_under_the_bass_is_found_on_the_stem(self):
        mix, drums, truth = fixtures.programme("buried", seconds=20.0)
        on_mix = fixtures.score(subbass.detect_kicks(mix, RATE)[0], truth)[0]
        on_stem = fixtures.score(subbass.detect_kicks(mix, RATE, drums)[0], truth)[0]
        self.assertLess(on_mix, 0.5)
        self.assertGreaterEqual(on_stem, 0.98)

    def test_without_a_stem_nothing_changes(self):
        mix, _, _ = fixtures.programme("groove", seconds=12.0)
        a, sa = subbass.detect_kicks(mix, RATE)
        b, sb = subbass.detect_kicks(mix, RATE, None)
        np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(sa, sb)


class TestTheStemNeverReachesTheAudio(unittest.TestCase):
    def test_only_the_sub_is_added(self):
        """The stem moves the kick markers and nothing else. Hand enhance a
        'stem' full of loud high-frequency noise: if any of it leaked into
        the output, the difference would carry it above the sub octave."""
        mix, drums, truth = fixtures.programme("octave", seconds=20.0)
        rng = np.random.default_rng(1)
        hiss = sosfiltfilt(butter(4, 2000, btype="high", fs=RATE, output="sos"),
                           rng.standard_normal(drums.shape[0]))[:, None] * 0.3
        stem = (drums + hiss).astype(np.float32)
        out, report = subbass.enhance(mix, RATE, amount_db=5.0, drums=stem)
        self.assertEqual(report["kicks"], truth.size)

        # Undo the safety trim, which scales the whole track, then look at
        # what was added.
        added = (out / 10 ** (report["safety_trim_db"] / 20) - mix)[:, 0]
        above = sosfiltfilt(butter(4, 200, btype="high", fs=RATE, output="sos"),
                            added.astype(np.float64))
        ratio_db = 10 * np.log10(np.mean(above ** 2) / np.mean(added.astype(np.float64) ** 2))
        self.assertLess(ratio_db, -40.0)


class TestSeparate(unittest.TestCase):
    def test_an_unknown_backend_is_refused(self):
        with self.assertRaises(ValueError):
            stems.separate(np.zeros((1000, 2)), RATE, "nonsense")

    def test_a_missing_backend_says_so(self):
        with mock.patch.object(stems, "available", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                stems.separate(np.zeros((1000, 2)), RATE, "demucs")

    @unittest.skipUnless(HAVE_DEMUCS, "demucs and torch not installed")
    def test_stems_line_up_with_the_input(self):
        """With an untrained model: this is about plumbing -- rates, lengths,
        channel order -- not separation quality. A stem a few samples short
        would put every sub burst a few samples early."""
        import torch
        from demucs.htdemucs import HTDemucs

        torch.manual_seed(0)
        model = HTDemucs(sources=list(stems.STEMS), samplerate=stems.MODEL_RATE,
                         segment=4, channels=8, t_layers=1)
        rng = np.random.default_rng(0)
        x = (rng.standard_normal((int(3.3 * RATE), 2)) * 0.1).astype(np.float32)
        out = stems.separate(x, RATE, "demucs", model=model)
        self.assertEqual(sorted(out), sorted(stems.STEMS))
        for name, stem in out.items():
            self.assertEqual(stem.shape, x.shape, name)
            self.assertEqual(stem.dtype, np.float32, name)
            self.assertTrue(np.all(np.isfinite(stem)), name)


class TestSelectingTheKicks(unittest.TestCase):
    """select_kicks on drum parts built from what stopped four real tracks:
    a snare with low thump on 2 and 4, a clap, tom fills, scratches, and a
    syncopated kick. Scored against the kicks' known times."""

    def select(self, drums, bpm):
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        kept, _, report = subbass.select_kicks(drums, RATE, kicks, strengths, bpm)
        return kicks, kept, report

    def test_the_other_drums_read_as_kicks_before_and_not_after(self):
        for drift in (0.0, 0.015, 0.03):
            drums, truth, _ = fixtures.backbeat(seed=1, drift=drift)
            found, kept, report = self.select(drums, 104.0)
            self.assertLess(fixtures.score(found, truth)[1], 0.5, drift)
            recall, precision, _ = fixtures.score(kept, truth)
            # Every kick, the syncopated one included: the grid is picked to
            # fit the kicks, so a kick between beats is kept. What gets in
            # with it is the low floor toms of the fills, which are kick
            # weight and on a sixteenth grid -- the trade, measured.
            self.assertEqual(recall, 1.0, drift)
            self.assertGreaterEqual(precision, 0.75, drift)

    def test_what_survives_is_close_to_the_kicks(self):
        # Before: more than two hits for every kick -- snares, claps, toms
        # and scratches as well. After: within a third of the real count.
        drums, truth, _ = fixtures.backbeat(seed=0, drift=0.015)
        found, kept, _ = self.select(drums, 104.0)
        self.assertGreater(found.size, 2 * truth.size)
        self.assertLessEqual(kept.size, 1.35 * truth.size)

    def test_the_grid_is_the_one_the_kicks_sit_on(self):
        # Four-on-the-floor sits on quarters. Kicks on every eighth -- a
        # SAW-style record, or a tag at half the tempo -- on eighths.
        _, drums, truth = fixtures.programme("groove", seed=0)
        bpm = 60 / float(np.median(np.diff(truth)))
        self.assertEqual(self.select(drums, bpm)[2]["grid_step"], 1)
        self.assertEqual(self.select(drums, bpm / 2)[2]["grid_step"], 2)
        self.assertEqual(self.select(drums, bpm / 4)[2]["grid_step"], 4)

    def test_a_loose_fit_is_no_grid_at_all(self):
        # Domino Dancing's best fit was 0.32: a grid that loose drops most
        # of the kicks. Under MIN_GRID_COHERENCE the weight filter works
        # alone rather than trusting it.
        drums, _, _ = fixtures.backbeat(seed=0, drift=0.03)
        _, _, report = self.select(drums, 104.0)
        self.assertLess(report["grid_coherence"], subbass.MIN_GRID_COHERENCE)
        self.assertIsNone(report["grid_step"])
        self.assertEqual(report["off_grid"], 0)

    def test_a_quiet_passage_keeps_its_kicks(self):
        """Weight is judged against the hits nearby. Against the whole
        track, a passage whose kicks sat 15 dB under the rest lost every
        one, and got no sub beside passages given the full amount."""
        _, drums, truth = fixtures.programme("groove", seconds=40.0, seed=0)
        drums = drums.copy()
        drums[20 * RATE:26 * RATE] *= 10 ** (-15 / 20)
        bpm = 60 / float(np.median(np.diff(truth)))
        _, kept, _ = self.select(drums, bpm)
        there = (truth >= 20) & (truth < 26)
        kept_there = kept[(kept >= 20 * RATE) & (kept < 26 * RATE)]
        self.assertEqual(fixtures.score(kept_there, truth[there])[0], 1.0)

    def test_a_breakdown_without_a_kick_does_not_make_its_snares_kicks(self):
        """The other side of judging locally: where there is no kick at
        all, the loudest nearby is a snare. QUIET_SECTION_DB stops the
        comparison dropping that far."""
        drums, truth, other = fixtures.backbeat(seed=0, breakdown=(10.0, 20.0))
        _, kept, _ = self.select(drums, 104.0)
        inside = kept[(kept >= 10.5 * RATE) & (kept < 19.5 * RATE)] / RATE
        # What does get in is a tom fill: with no kick nearby, its higher
        # toms are compared only with the fill, and pass. The cost of
        # judging locally, stated rather than tested away -- the snares,
        # claps and scratches of the breakdown stay out.
        not_toms = [x for x in inside if np.min(np.abs(other["tom"] - x)) > 0.03]
        self.assertEqual(not_toms, [])
        self.assertLessEqual(len(inside), 6)
        self.assertEqual(fixtures.score(kept, truth)[0], 1.0)

    def test_a_kick_under_a_snare_is_kept(self):
        # On 2 and 4 the kick and the snare land together. A filter asking
        # "is this ONLY a kick" dropped those and halved the kicks.
        _, drums, truth = fixtures.programme("buried", seed=0)
        _, kept, _ = self.select(drums, 60 / float(np.median(np.diff(truth))))
        self.assertEqual(fixtures.score(kept, truth)[0], 1.0)

    def test_scratches_and_snares_alone_are_dropped(self):
        drums, _, other = fixtures.backbeat(seed=0)
        _, kept, _ = self.select(drums, 104.0)
        for kind in ("scratch", "snare"):
            # Not the snare that ends each fill: it lands with the lowest
            # floor tom, which has a kick's weight and is on the beat. That
            # is the one wrong hit this lets through, and it is said so in
            # CLAUDE.md rather than tested away.
            alone = [h for h in other[kind]
                     if np.min(np.abs(other["tom"] - h)) > 0.03]
            hits = [h for h in alone if np.min(np.abs(kept / RATE - h)) <= 0.03]
            self.assertEqual(hits, [], kind)

    def test_a_tag_at_half_the_tempo_keeps_every_kick(self):
        # Four-on-the-floor on a half-speed grid lands alternately on and
        # exactly between its beats. Quarters of that tag would keep every
        # other kick; its eighths keep them all.
        _, drums, truth = fixtures.programme("groove", seed=0)
        bpm = 60 / float(np.median(np.diff(truth)))
        _, kept, report = self.select(drums, bpm / 2)
        self.assertEqual(report["grid_step"], 2)
        self.assertEqual(fixtures.score(kept, truth)[:2], (1.0, 1.0))

    def test_a_tag_that_fits_no_grid_falls_back_to_weight_alone(self):
        # Not refused: the kicks that are heavy enough still get their sub.
        _, drums, truth = fixtures.programme("groove", seed=0)
        bpm = 60 / float(np.median(np.diff(truth)))
        for wrong in (bpm * 1.37, bpm * 0.77):
            _, kept, report = self.select(drums, wrong)
            self.assertIsNone(report["grid_bpm"], wrong)
            self.assertEqual(report["off_grid"], 0)
            self.assertEqual(fixtures.score(kept, truth)[:2], (1.0, 1.0))
            self.assertIn("weight alone", subbass.describe_selection(report, wrong))

    def test_without_a_tag_only_the_weight_filter_runs(self):
        drums, _, _ = fixtures.backbeat(seed=0)
        _, _, report = self.select(drums, None)
        self.assertEqual(report["off_grid"], 0)
        self.assertGreater(report["not_kick_shaped"], 0)


def _kicks_at(pitch: float, tail_s: float, seconds: float = 20.0,
              every: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """A drum part of pitched kicks: a short downward sweep settling at
    `pitch`, falling 20 dB in `tail_s`. Returns (stereo part, onsets)."""
    n = int(seconds * RATE)
    t = np.arange(int(1.0 * RATE)) / RATE
    tau = tail_s / np.log(10)
    kick = (np.sin(2 * np.pi * np.cumsum(pitch * (1 + 0.5 * np.exp(-t * 50))) / RATE)
            * np.exp(-t / tau))
    y, onsets = np.zeros(n), []
    for on in np.arange(0, seconds - 1, every):
        i = int(on * RATE)
        onsets.append(i)
        y[i:i + t.size] += kick[: n - i]
    y = y / np.abs(y).max() * 0.8
    return np.stack([y, y], axis=1).astype(np.float32), np.array(onsets)


class TestTuningTheSub(unittest.TestCase):
    """The burst follows the track's kick: 1988 dance records measured
    58-84 Hz kicks falling 20 dB in 74-252 ms, under a fixed 45 Hz burst
    that rang for about 280."""

    def test_the_kick_is_measured(self):
        for pitch, tail in ((55.0, 0.3), (70.0, 0.127), (84.0, 0.115)):
            drums, onsets = _kicks_at(pitch, tail, every=1.2)
            measured = subbass.kick_voice(drums, RATE, onsets)
            self.assertAlmostEqual(measured[0], pitch, delta=1.0)
            self.assertAlmostEqual(measured[1], tail, delta=0.02)

    def test_the_burst_goes_an_octave_under_a_fifth_under_or_onto_the_kick(self):
        self.assertAlmostEqual(subbass.tuned_burst(70.0, 0.127)[0], 35.0)
        self.assertAlmostEqual(subbass.tuned_burst(84.0, 0.115)[0], 42.0)
        # An octave under 58 is 29 Hz: above the floor, raised to the band.
        self.assertAlmostEqual(subbass.tuned_burst(58.0, 0.1)[0], 31.5)
        # Under 56 Hz an octave down is below the floor: a fifth down.
        # Rapture's 50 Hz kick and Sex Shooter's 47 (raised to the band).
        self.assertAlmostEqual(subbass.tuned_burst(50.0, 0.083)[0], 100 / 3)
        self.assertAlmostEqual(subbass.tuned_burst(47.0, 0.041)[0], 31.5)
        self.assertAlmostEqual(subbass.tuned_burst(55.0, 0.1)[0], 110 / 3)
        # Under 42 Hz even a fifth is below the floor: the kick's own pitch.
        self.assertAlmostEqual(subbass.tuned_burst(40.0, 0.1)[0], 40.0)

    def test_a_low_kick_gets_a_note_under_it_not_more_of_its_own(self):
        """By ear (2026-10-14): a sub on a 47-50 Hz kick's own pitch made
        it louder, not deeper. Everywhere a fifth fits, the sub is lower
        than the kick, and lasts about as long as an octave-down one."""
        for pitch in np.arange(42.0, 56.0, 0.5):
            freq, decay = subbass.tuned_burst(pitch, 0.06)
            self.assertLess(freq, pitch - 5, pitch)
            self.assertGreaterEqual(freq, subbass.TUNED_MIN_HZ, pitch)
        # Rapture: 36 ms on the kick before; now about Party All the Time's 55.
        _, decay = subbass.tuned_burst(50.0, 0.083)
        self.assertGreater(decay, 0.05)

    def test_a_hertz_either_side_does_not_double_the_sub(self):
        # Maniac: 63 Hz one run, 62 the next. Both an octave-ish under.
        for pitch in (61.0, 62.0, 63.0, 64.0):
            self.assertLessEqual(subbass.tuned_burst(pitch, 0.07)[0], 32.0, pitch)

    def test_the_burst_is_gone_when_the_kick_is(self):
        freq, decay = subbass.tuned_burst(70.0, 0.127)
        # exp(-t/decay) is down 20 dB at decay * ln(10).
        self.assertAlmostEqual(decay * np.log(10), 0.127, delta=0.001)
        self.assertEqual(subbass.tuned_burst(70.0, 5.0)[1], subbass.TUNED_DECAY_S[1])

    def test_a_short_kick_still_gets_a_sub_long_enough_to_be_a_tone(self):
        """1983 drum machines: kicks fading in 38-82 ms put eight of ten
        tracks on the 30 ms floor -- one cycle of a 32 Hz tone, a thump.
        Now at least TUNED_MIN_CYCLES of the sub's own pitch to -20 dB."""
        for pitch, tail in ((63.0, 0.067), (66.0, 0.048), (43.0, 0.046), (61.0, 0.058)):
            freq, decay = subbass.tuned_burst(pitch, tail)
            cycles = decay * np.log(10) * freq
            self.assertGreaterEqual(cycles, subbass.TUNED_MIN_CYCLES - 1e-9, pitch)
        # Maniac: 63 Hz kick, 67 ms -> a 31.5 Hz sub that lasts ~127 ms.
        freq, decay = subbass.tuned_burst(63.0, 0.067)
        self.assertAlmostEqual(decay * np.log(10), 0.127, delta=0.003)

    def test_too_few_kicks_leave_the_burst_alone(self):
        drums, onsets = _kicks_at(70.0, 0.127)
        self.assertIsNone(subbass.kick_voice(drums, RATE, onsets[:3]))


class TestTheKeptKickSource(unittest.TestCase):
    """What is kept is 8 kHz mono. It has to find the same kicks."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_it_finds_the_same_kicks_as_the_stem_it_came_from(self):
        mix, drums, _ = fixtures.programme("octave", seconds=20.0)
        stems.store_kick_source(self.cache, mix, RATE, drums)
        kept = stems.load_kick_source(self.cache, mix, RATE)
        self.assertEqual(kept.shape, mix.shape)
        direct, _ = subbass.detect_kicks(mix, RATE, drums)
        again, _ = subbass.detect_kicks(mix, RATE, kept)
        self.assertEqual(direct.size, again.size)
        # Within a millisecond: the burst is laid at these offsets.
        self.assertLessEqual(int(np.max(np.abs(direct - again))), RATE // 1000)

    def test_other_audio_is_not_found(self):
        mix, drums, _ = fixtures.programme("octave", seconds=8.0)
        stems.store_kick_source(self.cache, mix, RATE, drums)
        other, _, _ = fixtures.programme("groove", seconds=8.0)
        self.assertIsNone(stems.load_kick_source(self.cache, other, RATE))
        self.assertFalse(stems.has_kick_source(self.cache, other))
        self.assertTrue(stems.has_kick_source(self.cache, mix))


class TestTheStageUsesTheStem(unittest.TestCase):
    """render.one, the per-track chain, with a kept drum source. Decoding
    is stood in for so this runs without ffmpeg; nothing is written."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name)
        self.mix, self.drums, self.truth = fixtures.programme("octave", seconds=20.0)
        self.bpm = 60.0 / float(np.median(np.diff(self.truth)))

    def tearDown(self):
        self.dir.cleanup()

    def job(self, **changes) -> dict:
        job = {"path": "track.mp3", "name": "track", "folder": "f", "stem": "track",
               "amount": 5.0, "skip": None, "label": "sub", "freq": 45.0,
               "decay": 0.12, "punch": 0.0, "punch_decay": 8.0,
               "declip": False, "declip_max": 6.0, "min_activity": 0.0,
               "target_lra": 0.0, "max_attenuation": 6.0, "transient": 0.0,
               "min_crest": 11.0, "air": 0.0, "air_tune": 3500.0,
               "stem_kicks": True, "bpm": self.bpm, "stem_cache": str(self.cache),
               "target": -16.0, "estimator": "s_p95", "peak_ceiling": -1.0,
               "compare": True, "dry_run": True, "out_dir": self.dir.name,
               "fmt": "flac"}
        job.update(changes)
        return job

    def run_one(self, job: dict) -> dict:
        with mock.patch.object(decode, "decode", return_value=self.mix), \
                mock.patch.object(decode, "TARGET_RATE", RATE):
            return render.one(job)

    def test_the_kicks_come_from_the_stem(self):
        stems.store_kick_source(self.cache, self.mix, RATE, self.drums)
        on_stem = self.run_one(self.job())
        on_mix = self.run_one(self.job(stem_kicks=False))
        self.assertEqual(on_stem["status"], "ok", on_stem.get("reason"))
        seconds = self.mix.shape[0] / RATE
        self.assertAlmostEqual(on_stem["kicks_per_minute"] * seconds / 60,
                               self.truth.size, delta=1)
        # The mix reads the octave bass too: that is what this is for.
        self.assertGreater(on_mix["kicks_per_minute"],
                           1.5 * on_stem["kicks_per_minute"])
        self.assertGreater(on_stem["applied_db"], 1.0)

    def test_a_tag_at_half_the_tempo_still_gets_a_sub_on_every_kick(self):
        # Refused, once. Now the grid is the tag's eighths and every kick
        # keeps its burst, and the log says which grid it used.
        stems.store_kick_source(self.cache, self.mix, RATE, self.drums)
        result = self.run_one(self.job(bpm=self.bpm / 2))
        self.assertEqual(result["status"], "ok", result.get("reason"))
        seconds = self.mix.shape[0] / RATE
        self.assertAlmostEqual(result["kicks_per_minute"] * seconds / 60,
                               self.truth.size, delta=1)
        self.assertIn("eighths", result["reason"])

    def test_a_backbeat_track_gets_its_sub(self):
        """The four tracks the first real run skipped: snare thump, fills
        and scratches on the drum stem read as double the tag. Now the
        stage keeps the kicks and goes ahead, and says what it dropped."""
        drums, truth, _ = fixtures.backbeat(seed=0, drift=0.015)
        rng = np.random.default_rng(3)
        mix = (drums + 0.05 * rng.standard_normal(drums.shape)).astype(np.float32)
        self.mix = mix
        stems.store_kick_source(self.cache, mix, RATE, drums)
        result = self.run_one(self.job(bpm=104.0))
        self.assertEqual(result["status"], "ok", result.get("reason"))
        self.assertGreater(result["applied_db"], 1.0)
        self.assertIn("too light", result["reason"])
        seconds = mix.shape[0] / RATE
        used = result["kicks_per_minute"] * seconds / 60
        self.assertLess(used, 1.2 * truth.size)

    def test_where_no_grid_fits_the_stage_sets_other_drums_aside_by_sound(self):
        drums, truth, _ = _tresillo()
        rng = np.random.default_rng(3)
        self.mix = (drums + 0.05 * rng.standard_normal(drums.shape)).astype(np.float32)
        stems.store_kick_source(self.cache, self.mix, RATE, drums)
        result = self.run_one(self.job(bpm=110.0))
        self.assertEqual(result["status"], "ok", result.get("reason"))
        self.assertIn("not the kick's sound", result["reason"])
        used = result["kicks_per_minute"] * self.mix.shape[0] / RATE / 60
        self.assertAlmostEqual(used, truth.size, delta=0.1 * truth.size)

    def test_the_sub_is_tuned_to_a_70_hz_kick(self):
        """Stage level: a 70 Hz kick gets its sub at 35 Hz, and the energy
        that goes in is there -- not at the old fixed 45."""
        drums, onsets = _kicks_at(70.0, 0.127)
        rng = np.random.default_rng(4)
        self.mix = (drums + 0.02 * rng.standard_normal(drums.shape)).astype(np.float32)
        stems.store_kick_source(self.cache, self.mix, RATE, drums)
        result = self.run_one(self.job(bpm=120.0))
        self.assertEqual(result["status"], "ok", result.get("reason"))
        self.assertAlmostEqual(result["sub_hz"], 35.0, delta=1.0)
        self.assertAlmostEqual(result["sub_decay_ms"], 127 / np.log(10), delta=10)
        self.assertIn("tuned to 35 Hz", result["reason"])

        # And the burst that tuning produces lands at 35 Hz.
        out, _ = subbass.enhance(self.mix, RATE, amount_db=5.0,
                                 freq=result["sub_hz"],
                                 decay_s=result["sub_decay_ms"] / 1000,
                                 kicks=(onsets, np.ones(onsets.size)))
        added = (out.astype(np.float64) - self.mix)[:, 0]
        spectrum = np.abs(np.fft.rfft(added))
        freqs = np.fft.rfftfreq(added.size, 1 / RATE)
        band = (freqs > 20) & (freqs < 80)
        self.assertAlmostEqual(float(freqs[band][np.argmax(spectrum[band])]), 35.0,
                               delta=2.0)

    def test_without_the_stem_the_burst_is_the_fixed_one(self):
        result = self.run_one(self.job(stem_kicks=False))
        self.assertEqual(result["sub_hz"], 45.0)
        self.assertAlmostEqual(result["sub_decay_ms"], 120.0)

    def test_every_kick_gets_the_same_burst(self):
        """Bursts scaled by each hit on the drum stem followed the
        separation: Maniac's sub faded out and roared back though the drum
        machine never changes, and on Flashdance four hard hits mid-song
        got full bursts over a fraction for the rest. Now every kept kick
        gets the same."""
        drums, onsets = _kicks_at(70.0, 0.127, seconds=20.0)
        wobble = np.ones(drums.shape[0])
        wobble[: drums.shape[0] // 2] = 10 ** (-9 / 20)       # a drift of 9 dB
        for k in onsets[20:24]:                                # four hard hits
            wobble[k:k + RATE // 4] = 2.0
        drums = (drums * wobble[:, None]).astype(np.float32)
        rng = np.random.default_rng(5)
        self.mix = (drums + 0.02 * rng.standard_normal(drums.shape)).astype(np.float32)
        stems.store_kick_source(self.cache, self.mix, RATE, drums)
        kicks, strengths = subbass.detect_kicks(self.mix, RATE, drums)
        kept, weights, report = subbass.select_kicks(drums, RATE, kicks, strengths, 120.0)
        self.assertTrue(np.all(weights == 1.0))
        self.assertGreater(report["strength_spread_db"], 6.0)
        out, info = subbass.enhance(self.mix, RATE, amount_db=5.0, freq=35.0,
                                    decay_s=0.055, kicks=(kept, weights))
        # Undo the safety trim, which scales the whole track, then look at
        # what was added.
        trim = 10 ** (info["safety_trim_db"] / 20)
        added = (out.astype(np.float64) / trim - self.mix)[:, 0]
        span = int(0.1 * RATE)
        per_kick = np.array([np.sqrt(np.mean(added[k:k + span] ** 2)) for k in kept])
        self.assertLess(per_kick.max() / per_kick.min(), 1.15)

    def test_no_kept_stem_means_no_sub_and_says_why(self):
        result = self.run_one(self.job(stem_error="RuntimeError: out of memory"))
        self.assertEqual(result["status"], "skipped")
        self.assertIn("no drum stem", result["reason"])
        self.assertIn("out of memory", result["reason"])


class TestTheSeparationPass(unittest.TestCase):
    """cli._separate_for_kicks: once per track, before the pool, and never
    fatal. Demucs and ffmpeg are stood in for."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name)
        self.mix, self.drums, _ = fixtures.programme("octave", seconds=6.0)
        self.calls = 0

    def tearDown(self):
        self.dir.cleanup()

    def separate(self, x, rate, backend):
        self.calls += 1
        quiet = np.zeros_like(self.drums)
        return {"drums": self.drums, "vocals": quiet, "other": quiet,
                "bass": quiet}

    def run_pass(self, jobs, separate=None):
        out = io.StringIO()
        with mock.patch.object(decode, "decode", return_value=self.mix), \
                mock.patch.object(decode, "TARGET_RATE", RATE), \
                mock.patch.object(stems, "separate", separate or self.separate), \
                contextlib.redirect_stdout(out):
            cli._separate_for_kicks(jobs, self.cache, porcelain=True, quiet=True)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    @staticmethod
    def job(**changes):
        return {"path": "a.mp3", "name": "a", "amount": 5.0, "skip": None,
                "stem_kicks": True, **changes}

    def test_the_bar_follows_processing_once_it_has_started(self):
        """Separating now overlaps processing, and the app has one bar. So
        separation events are counted only until the first track comes
        back processed; after that they carry no count and the bar is
        processing's -- and a failure is still reported."""
        jobs = [self.job(name=n, path=f"{n}.mp3") for n in "abc"]
        out = io.StringIO()
        with mock.patch.object(decode, "decode", return_value=self.mix), \
                mock.patch.object(decode, "TARGET_RATE", RATE), \
                mock.patch.object(stems, "separate", self.separate), \
                contextlib.redirect_stdout(out):
            prepare = cli._separator(jobs, self.cache, porcelain=True, quiet=True)
            prepare(jobs[0])
            prepare.state["processing_started"] = True
            prepare(jobs[1])
        first, second = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual((first["done"], first["total"]), (1, 3))
        self.assertNotIn("done", second)
        self.assertEqual(second["phase"], "separate")
        self.assertIn("status", second)

    def test_each_track_is_separated_once(self):
        events = self.run_pass([self.job()])
        self.assertEqual(self.calls, 1)
        self.assertTrue(stems.has_kick_source(self.cache, self.mix))
        self.assertEqual([e["phase"] for e in events], ["separate"])
        again = self.run_pass([self.job()])
        self.assertEqual(self.calls, 1, "a kept track was separated again")
        self.assertEqual(again[0]["reason"], "already separated")

    def test_tracks_getting_no_sub_are_not_separated(self):
        self.run_pass([self.job(amount=0.0), self.job(skip="within 0.5 dB")])
        self.assertEqual(self.calls, 0)

    def test_guided_air_is_separated_even_with_no_sub(self):
        self.run_pass([self.job(amount=0.0, stem_kicks=False, air=2.0,
                                air_stems=True)])
        self.assertEqual(self.calls, 1)
        self.assertTrue(stems.has_kick_source(self.cache, self.mix, guide=True))

    def test_a_separation_without_the_guide_is_redone_for_air(self):
        # Separations from before the guide existed kept only the drums.
        stems.store_kick_source(self.cache, self.mix, RATE, self.drums)
        self.assertFalse(stems.has_kick_source(self.cache, self.mix, guide=True))
        self.run_pass([self.job(air=2.0, air_stems=True)])
        self.assertEqual(self.calls, 1)
        self.assertIsNotNone(stems.load_air_guide(self.cache, self.mix, RATE))

    def test_a_failure_is_carried_to_the_track_not_raised(self):
        def broken(x, rate, backend):
            raise RuntimeError("MPS out of memory")
        job = self.job()
        events = self.run_pass([job], separate=broken)
        self.assertEqual(events[0]["status"], "error")
        self.assertIn("out of memory", job["stem_error"])


def _hats_then_voice(seconds: float = 12.0):
    """A drum stem of bright hi-hat noise in the first half only, and a
    'vocal' -- a 3-6 kHz tone cluster -- in the second half only. The mix is
    both. Returns (mix, drums, voice), each stereo."""
    from scipy.signal import butter, sosfilt
    n = int(seconds * RATE)
    rng = np.random.default_rng(7)
    t = np.arange(n) / RATE
    half = n // 2
    hats = sosfilt(butter(4, 6000, btype="high", fs=RATE, output="sos"),
                   rng.standard_normal(n)) * 0.2
    hats[half:] = 0
    voice = sum(np.sin(2 * np.pi * f * t) for f in (3100, 4200, 5300)) * 0.08
    voice[:half] = 0
    st = lambda y: np.stack([y, y], axis=1).astype(np.float32)  # noqa: E731
    return st(hats + voice), st(hats), st(voice)


class TestAirFollowsTheStems(unittest.TestCase):
    """Air where vocals and instruments carry the top end, not hi-hats."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name)
        self.mix, self.drums, self.voice = _hats_then_voice()
        stems.store_kick_source(self.cache, self.mix, RATE, self.drums,
                                [self.voice, np.zeros_like(self.voice)])
        self.half = self.mix.shape[0] // 2

    def tearDown(self):
        self.dir.cleanup()

    def test_the_guide_opens_on_the_voice_and_shuts_on_the_hats(self):
        guide = stems.load_air_guide(self.cache, self.mix, RATE)
        self.assertEqual(guide.shape, (self.mix.shape[0],))
        second = RATE
        self.assertLess(float(np.median(guide[second:self.half - second])), 0.05)
        self.assertGreater(float(np.median(guide[self.half + second:-second])), 0.95)

    def test_the_air_goes_where_the_guide_is_open(self):
        guide = stems.load_air_guide(self.cache, self.mix, RATE)
        out, report = air.excite(self.mix, RATE, amount_db=3.0, guide=guide)
        self.assertTrue(report["guided"])
        added = (out.astype(np.float64) - self.mix)[:, 0]
        second = RATE
        on_hats = float(np.sqrt(np.mean(added[second:self.half - second] ** 2)))
        on_voice = float(np.sqrt(np.mean(added[self.half + second:-second] ** 2)))
        self.assertGreater(on_voice, 20 * on_hats)
        # Unguided, the hats get air as well: the thing this is for.
        plain, _ = air.excite(self.mix, RATE, amount_db=3.0)
        added = (plain.astype(np.float64) - self.mix)[:, 0]
        self.assertGreater(float(np.sqrt(np.mean(added[second:self.half - second] ** 2))),
                           5 * on_hats)

    def test_where_the_guide_is_open_the_air_is_what_plain_air_adds(self):
        """The gain is set as without a guide, then the guide takes air
        away where the drums carry the top end. So where it is open, the
        track gets exactly what the same setting would add unguided -- not
        an average squeezed into fewer passages, which would make them
        hotter than plain air at that setting ever is."""
        guide = stems.load_air_guide(self.cache, self.mix, RATE)
        # Without the peak cap: it stops plain air at the hats' peaks, which
        # the guide keeps air away from, and this is about the gain.
        with mock.patch.object(air, "gain_under_peak", return_value=float("inf")):
            out, guided = air.excite(self.mix, RATE, amount_db=3.0, guide=guide)
            plain_out, plain = air.excite(self.mix, RATE, amount_db=3.0)
        second = RATE
        voice = slice(self.half + second, self.mix.shape[0] - second)
        with_guide = (out.astype(np.float64) - self.mix)[voice, 0]
        without = (plain_out.astype(np.float64) - self.mix)[voice, 0]
        ratio = np.sqrt(np.mean(with_guide ** 2) / np.mean(without ** 2))
        self.assertAlmostEqual(float(ratio), 1.0, delta=0.05)
        # And over the whole track, clearly less than unguided.
        self.assertAlmostEqual(plain["measured_db"], 3.0, delta=0.1)
        self.assertLess(guided["measured_db"], plain["measured_db"] - 0.5)

    def test_no_guide_means_no_air_rather_than_air_everywhere(self):
        empty = Path(self.dir.name) / "elsewhere"
        job = {"path": "t.mp3", "name": "t", "folder": "f", "stem": "t",
               "amount": 0.0, "skip": None, "label": "air", "freq": 45.0,
               "decay": 0.12, "punch": 0.0, "punch_decay": 8.0,
               "declip": False, "declip_max": 6.0, "min_activity": 0.0,
               "target_lra": 0.0, "max_attenuation": 6.0, "transient": 0.0,
               "min_crest": 11.0, "air": 3.0, "air_tune": 3500.0,
               "stem_kicks": False, "air_stems": True, "bpm": None,
               "stem_cache": str(empty), "target": -16.0, "estimator": "s_p95",
               "peak_ceiling": -1.0, "compare": True, "dry_run": True,
               "out_dir": self.dir.name, "fmt": "flac"}
        with mock.patch.object(decode, "decode", return_value=self.mix), \
                mock.patch.object(decode, "TARGET_RATE", RATE):
            result = render.one(job)
            self.assertFalse(result["air"]["applied"])
            self.assertIn("no air guide", result["air"]["note"])
            result = render.one({**job, "stem_cache": str(self.cache)})
        self.assertTrue(result["air"]["applied"])
        self.assertTrue(result["air"]["guided"])


class TestFixedAir(unittest.TestCase):
    """--air-fixed: with --auto sizing the sub, air stays the amount set.
    A folder brighter than the reference otherwise gets none at any
    setting -- the 1988 folder, at +4.56 dB, got none."""

    @staticmethod
    def args(**changes):
        import argparse
        base = {"air": 3.0, "auto": True, "air_fixed": False}
        return argparse.Namespace(**{**base, **changes})

    def air_for(self, args, shortfall):
        reason = None if shortfall > 0 else "already within 0.0 dB of the reference"
        with mock.patch.object(cli, "_auto_amount",
                               return_value=(max(shortfall, 0.0), reason)):
            return cli._air_for(args, conn=None, path="t.mp3",
                                top_curve={8000: -20.0})

    def test_a_bright_track_gets_no_air_when_sized(self):
        self.assertEqual(self.air_for(self.args(), shortfall=-4.56), 0.0)

    def test_fixed_air_ignores_the_reference(self):
        self.assertEqual(self.air_for(self.args(air_fixed=True), shortfall=-4.56), 3.0)
        self.assertEqual(self.air_for(self.args(air_fixed=True), shortfall=1.2), 3.0)

    def test_sized_air_is_the_shortfall(self):
        self.assertEqual(self.air_for(self.args(), shortfall=1.2), 1.2)

    def test_without_auto_air_is_always_as_set(self):
        self.assertEqual(self.air_for(self.args(auto=False), shortfall=-4.56), 3.0)

    def test_the_sub_offset_is_added_before_the_cap(self):
        """Blue Monday, by ear: "more like +3 dB" than matching the
        reference. The offset rides on the measured shortfall."""
        class Rows:
            def __init__(self, shapes):
                self.shapes = shapes
            def execute(self, *_):
                return self
            def fetchall(self):
                return [{"band_hz": b, "shape_db": v} for b, v in self.shapes.items()]
        curve = {40: -10.0, 50: -10.0}
        def amount(shape, offset, cap=11.0):
            return cli._auto_amount(Rows({40: shape, 50: shape}), "t.mp3",
                                    curve, cap, bands=(40, 50), offset=offset)
        self.assertAlmostEqual(amount(-12.0, 0.0)[0], 2.0)     # 2 dB short
        self.assertAlmostEqual(amount(-12.0, 3.0)[0], 5.0)     # ...and +3
        self.assertAlmostEqual(amount(-19.0, 3.0)[0], 11.0)    # capped
        self.assertAlmostEqual(amount(-10.0, 3.0)[0], 3.0)     # at the reference
        self.assertEqual(amount(-10.0, 0.0)[0], 0.0)           # matched: nothing
        self.assertEqual(amount(-12.0, -3.0)[0], 0.0)          # less: nothing left

    def test_a_deep_bass_line_does_not_pay_off_a_thin_kick(self):
        """80s synth-pop: well over the reference at 31.5 Hz (the bass line),
        under it at 50-63 (the kick). The sub clips the surplus; the plain
        mean called Yazoo "already within -4.4 dB" and gave it nothing."""
        class Rows:
            def execute(self, *_):
                return self
            def fetchall(self):
                return [{"band_hz": 31.5, "shape_db": -12.0},   # 11.4 over
                        {"band_hz": 50.0, "shape_db": -9.0},    # 2.2 short
                        {"band_hz": 63.0, "shape_db": -11.6}]   # 3.1 short
        curve = {31.5: -23.4, 50.0: -6.8, 63.0: -8.5}
        bands = (31.5, 50.0, 63.0)
        plain, why = cli._auto_amount(Rows(), "t.mp3", curve, 11.0, bands=bands)
        self.assertEqual(plain, 0.0)
        self.assertIn("already within", why)
        clipped, why = cli._auto_amount(Rows(), "t.mp3", curve, 11.0, bands=bands,
                                        clip_excess=True)
        self.assertAlmostEqual(clipped, (2.2 + 3.1) / 3, places=6)
        self.assertIsNone(why)

    def test_it_is_a_profile_setting(self):
        from loudnesslab import profiles
        self.assertIs(profiles.FIELDS["air_fixed"], False)
        self.assertIs(profiles.FIELDS["air_stems"], False)
        self.assertEqual(profiles.FIELDS["sub_offset"], 0.0)


def _played(by_machine: bool, jitter_ms: float = 12.0, seconds: float = 30.0,
            bpm: float = 120.0, seed: int = 0):
    """Kicks on every beat with a snare on 2 and 4 and off-beat hats. A
    machine plays one kick recording exactly on the grid; a drummer's kicks
    vary a little in pitch, length and level, and land `jitter_ms` (one
    standard deviation) either side of it."""
    rng = np.random.default_rng(seed)
    n, beat = int(seconds * RATE), 60 / bpm
    track = np.zeros(n)
    t = np.arange(int(0.3 * RATE)) / RATE

    def kick(f, decay, level):
        return (np.sin(2 * np.pi * np.cumsum(f * (1 + 0.8 * np.exp(-t * 60))) / RATE)
                * np.exp(-t * decay) + 0.3 * rng.standard_normal(t.size)
                * np.exp(-t * 400)) * level

    sample = kick(55.0, 20.0, 1.0)
    onsets = []
    for i, b in enumerate(np.arange(0, seconds - 1, beat)):
        at = b if by_machine else b + rng.normal(0, jitter_ms / 1000)
        hit = sample if by_machine else kick(55 * (1 + rng.normal(0, 0.04)),
                                            20 * (1 + rng.normal(0, 0.2)),
                                            10 ** (rng.normal(0, 3) / 20))
        fixtures._place(track, at, hit)
        onsets.append(at)
        if i % 2 == 1:
            fixtures._place(track, b, 0.4 * fixtures._snare(int(0.25 * RATE), rng))
        fixtures._place(track, b + beat / 2, 0.2 * fixtures._hat(int(0.08 * RATE), rng))
    track = track / np.abs(track).max() * 0.8
    return np.stack([track, track], axis=1).astype(np.float32), np.array(onsets)


class TestMachineCheck(unittest.TestCase):
    """The two numbers meant to tell a drum machine from a drummer."""

    def measure(self, drums):
        from loudnesslab import machine
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        kept, _, _ = subbass.select_kicks(drums, RATE, kicks, strengths, 120.0)
        _, similarity, onsets = machine.kick_template(drums, RATE, kept)
        return similarity, machine.grid_jitter_ms(onsets, RATE, 120.0)

    def test_a_machine_is_one_sample_exactly_on_the_grid(self):
        similarity, jitter = self.measure(_played(True)[0])
        self.assertGreater(float(np.percentile(similarity, 10)), 0.98)
        self.assertLess(jitter, 0.5)

    def test_a_drummer_is_neither(self):
        similarity, jitter = self.measure(_played(False, jitter_ms=12.0)[0])
        self.assertLess(float(np.percentile(similarity, 10)), 0.95)
        self.assertGreater(jitter, 3.0)

    def test_the_grid_distance_follows_the_timing(self):
        # Median |x| of a normal is about 0.67 sigma; the measure should
        # track the drummer's timing, not the detector's.
        for ms in (5.0, 12.0, 20.0):
            _, jitter = self.measure(_played(False, jitter_ms=ms)[0])
            self.assertAlmostEqual(jitter, 0.67 * ms, delta=0.35 * ms)

    def test_a_tag_slightly_off_the_real_tempo_is_not_timing(self):
        """A BPM tag is rarely exact. A machine at 120.4 BPM tagged 120
        drifts ~3 ms a bar off a fixed grid; the grid is placed locally so
        that drift is followed and the machine still reads as exact."""
        from loudnesslab import machine
        drums, _ = _played(True, bpm=120.4, seconds=60.0)
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        kept, _, _ = subbass.select_kicks(drums, RATE, kicks, strengths, 120.0)
        _, _, onsets = machine.kick_template(drums, RATE, kept)
        self.assertLess(machine.grid_jitter_ms(onsets, RATE, 120.0), 1.0)

    def test_alignment_undoes_the_detectors_looseness(self):
        from loudnesslab import machine
        drums, onsets = _played(True)
        truth = (onsets * RATE).astype(int)
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        kept, _, _ = subbass.select_kicks(drums, RATE, kicks, strengths, 120.0)
        # Shift every onset by a different few samples, as a loose detector
        # would: the aligned onsets come back to one consistent offset.
        wobble = np.random.default_rng(1).integers(-60, 60, kept.size)
        _, _, aligned = machine.kick_template(drums, RATE, kept + wobble)
        offsets = np.array([a - truth[np.argmin(np.abs(truth - a))] for a in aligned])
        # One consistent offset (where the detector puts an attack's start),
        # to within a few samples, for nearly every kick.
        close = np.abs(offsets - np.median(offsets)) <= 3
        self.assertGreaterEqual(float(close.mean()), 0.95)



def _kit_with_heavy_toms(seconds: float = 40.0, bpm: float = 110.0, seed: int = 0):
    """A kick on every beat, a LinnDrum-style snare ON the kick on 2 and 4
    -- half as loud again as the kick, as late-80s snares often are --
    and a low tom -- as heavy as the kick, in its band -- on the "and" of
    every other beat: a Latin-freestyle pattern of the Domino Dancing kind.
    Returns (drums, kick times, tom times)."""
    rng = np.random.default_rng(seed)
    n, beat = int(seconds * RATE), 60 / bpm
    track = np.zeros(n)
    kicks, toms = [], []
    for i, b in enumerate(np.arange(0.5, seconds - 1, beat)):
        fixtures._place(track, b, 0.9 * fixtures._kick(int(0.3 * RATE), rng))
        kicks.append(b)
        if i % 2 == 1:
            fixtures._place(track, b, 1.35 * fixtures._thump_snare(int(0.3 * RATE), rng))
        else:
            fixtures._place(track, b + beat / 2, 0.9 * fixtures._tom(int(0.35 * RATE), 64))
            toms.append(b + beat / 2)
    track = track / np.abs(track).max() * 0.8
    return (np.stack([track, track], axis=1).astype(np.float32),
            np.array(kicks), np.array(toms))


class TestTheKicksOwnSound(unittest.TestCase):
    """`select_kicks(by_sound=True)`: hits that do not sound like the
    track's kick go before the grid is fitted."""

    def select(self, drums, bpm, by_sound=True):
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        return subbass.select_kicks(drums, RATE, kicks, strengths, bpm,
                                    by_sound=by_sound)

    def test_the_other_drums_go_and_the_kicks_stay(self):
        drums, truth, other = fixtures.backbeat(seconds=60.0)
        before, _, _ = self.select(drums, 104.0, by_sound=False)
        kept, _, report = self.select(drums, 104.0)
        self.assertLess(fixtures.score(before, truth)[1], 0.85)
        recall, precision, _ = fixtures.score(kept, truth)
        self.assertGreaterEqual(precision, 0.98)
        self.assertGreaterEqual(recall, 0.97)
        self.assertGreater(report["not_the_kick"], 10)

    def test_the_grid_is_then_fitted_to_the_kicks(self):
        # Unfiltered, the toms and scratches pull the fit onto sixteenths;
        # the kicks themselves sit on eighths (the syncopated "and" of 2).
        drums, _, _ = fixtures.backbeat(seconds=60.0)
        _, _, before = self.select(drums, 104.0, by_sound=False)
        _, _, after = self.select(drums, 104.0)
        self.assertEqual(before["grid_step"], 4)
        self.assertEqual(after["grid_step"], 2)

    def test_a_kick_under_a_snare_is_the_same_sound(self):
        # Why the comparison is made in the kick's band only: across
        # 30-2000 Hz a snare this loud takes the match to about 0.5.
        drums, truth, _ = _kit_with_heavy_toms()
        kept, _, _ = self.select(drums, 110.0)
        on_snare = truth[1::2]
        self.assertGreaterEqual(fixtures.score(kept, on_snare)[0], 0.98)

    def test_a_tom_as_heavy_as_the_kick_is_not_the_kick(self):
        # The kick is the most common heavy sound; the tom is as heavy but
        # half as often, and must not become the template.
        drums, truth, toms = _kit_with_heavy_toms()
        before, _, _ = self.select(drums, None, by_sound=False)
        kept, _, _ = self.select(drums, None)
        self.assertGreater(fixtures.score(before, toms)[0], 0.9)
        self.assertLess(fixtures.score(kept, toms)[0], 0.05)
        self.assertGreaterEqual(fixtures.score(kept, truth)[0], 0.98)

    def test_a_kick_found_a_few_ms_early_is_still_the_kick(self):
        """What the 1988/1990 reports showed: a snare or clap on 2 and 4
        moves where the detector puts those kicks' start, by more than
        half a cycle, and at 3 ms of alignment they matched their own
        copies at -0.34 -- two groups, one kept, half the kicks gone."""
        from loudnesslab import machine
        drums, onsets = _played(True, seconds=30.0)
        hits = (onsets * RATE).astype(int)
        hits[1::2] -= int(0.008 * RATE)
        keep, match = machine.sounds_like_the_kick(drums, RATE, hits)
        self.assertTrue(keep.all())
        self.assertGreater(float(match.min()), 0.95)

    def test_it_says_how_far_each_hit_was_moved(self):
        # Kicks found 8 ms early are moved 8 ms and match; kicks found
        # 20 ms early, beyond the 12 ms allowed, stop at the limit -- which
        # is what the report counts, to tell that case from another sound.
        from loudnesslab import machine
        drums, onsets = _played(True, seconds=30.0)
        hits = (onsets * RATE).astype(int)
        hits[1::4] -= int(0.008 * RATE)
        hits[3::4] -= int(0.020 * RATE)
        sound = machine.sounds_like_the_kick(drums, RATE, hits, detail=True)
        keep, moved = sound["keep"], sound["moved"]
        limit = machine.SOUND_SHIFT_S * 1000
        self.assertTrue(keep[1::4].all())
        # Against the usual move of an unshifted kick (the first, at
        # 0.000 s, has no room either side and is not moved at all).
        np.testing.assert_allclose(moved[1::4] - np.median(moved[0::4]),
                                   8.0, atol=1.0)
        self.assertTrue((np.abs(moved[3::4]) >= limit - 0.5).all())

    def test_a_drummers_kicks_still_sound_alike(self):
        for ms in (5.0, 20.0):
            drums, onsets = _played(False, jitter_ms=ms, seconds=60.0)
            kept, _, _ = self.select(drums, 120.0)
            self.assertGreaterEqual(fixtures.score(kept, onsets)[0], 0.97)

    def test_off_unless_asked(self):
        drums, _, _ = fixtures.backbeat(seconds=30.0)
        with mock.patch("loudnesslab.machine.sounds_like_the_kick") as asked:
            _, _, report = self.select(drums, 104.0, by_sound=False)
        asked.assert_not_called()
        self.assertEqual(report["not_the_kick"], 0)

    def test_too_few_hits_to_learn_from_are_all_kept(self):
        # Four kicks and two toms: with more, the toms would go.
        from loudnesslab import machine
        drums, kicks, toms = _kit_with_heavy_toms(seconds=4.0)
        hits = (np.sort(np.concatenate([kicks[:4], toms[:2]])) * RATE).astype(int)
        keep, _ = machine.sounds_like_the_kick(drums, RATE, hits)
        self.assertTrue(keep.all())



class TestTheKickReport(unittest.TestCase):
    """measure_stem_kicks.py --files, end to end on one synthetic track,
    with decoding and Demucs stood in for. The report is the instrument
    every constant here was checked with; a line that silently stops
    printing is a measurement nobody knows is missing."""

    @classmethod
    def setUpClass(cls):
        cls.drums, _, _ = fixtures.backbeat(seconds=40.0)

    def run_report(self, cache, drums=None, bpm=104.0, legacy=None,
                   source="the TBPM tag"):
        """(the report, how many times it separated)."""
        from loudnesslab import decode
        drums = self.drums if drums is None else drums
        parts = {"drums": drums, "bass": np.zeros_like(drums),
                 "other": np.zeros_like(drums), "vocals": np.zeros_like(drums)}
        out = io.StringIO()
        with mock.patch.object(decode, "require_tools"), \
                mock.patch.object(decode, "find_audio", return_value=[Path("a.mp3")]), \
                mock.patch.object(decode, "probe", return_value={"bpm": bpm}), \
                mock.patch.object(decode, "tempo_with_source",
                                  return_value=(bpm, source if bpm else None)), \
                mock.patch.object(decode, "decode", return_value=drums), \
                mock.patch.object(stems, "separate", return_value=parts) as separate, \
                contextlib.redirect_stdout(out):
            fixtures.measure_files([Path("folder")], ["demucs"], cache=cache,
                                   legacy=legacy)
        return out.getvalue(), separate.call_count

    def test_a_track_checked_before_is_not_separated_again(self):
        """Separating is nearly all of a run's time. What is kept is the
        drum and bass parts at 8 kHz; the report read from them is the
        same, number for number, as the one read from the full stems."""
        with tempfile.TemporaryDirectory() as tmp:
            first, separated = self.run_report(Path(tmp))
            second, again = self.run_report(Path(tmp))
        direct, _ = self.run_report(None)
        self.assertEqual((separated, again), (1, 0))
        self.assertEqual(first, second)
        # From the full stems: the same words, and every number within 1%
        # (or 0.02) -- 1.40 ms against 1.41 on this track, a rounding edge.
        number = r"-?\d+\.?\d*"
        self.assertEqual(re.sub(number, "#", first), re.sub(number, "#", direct))
        for a, b in zip(re.findall(number, first), re.findall(number, direct)):
            self.assertAlmostEqual(float(a), float(b),
                                   delta=max(0.02, 0.01 * abs(float(b))))

    def test_a_track_with_no_tempo_says_where_one_was_looked_for(self):
        """New Romantics Disc 4 printed "-" for every track, twice, with
        nothing to say why the second fix missed too."""
        from loudnesslab import decode
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(decode, "where_the_tempo_was_looked_for",
                                  return_value="nowhere useful"):
            untagged, _ = self.run_report(Path(tmp), bpm=None)
            tagged, _ = self.run_report(Path(tmp))
        self.assertIn("no tempo: nowhere useful", untagged)
        self.assertNotIn("no tempo", tagged)

    def test_a_tempo_from_another_copy_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, _ = self.run_report(
                Path(tmp), source="Serato's library, the same file name at /Music/a.mp3")
            plain, _ = self.run_report(Path(tmp))
        self.assertIn("tempo from Serato's library, the same file name at "
                      "/Music/a.mp3", report)
        self.assertNotIn("tempo from", plain)

    def test_a_song_processing_separated_is_not_separated_again(self):
        """One store for both: what processing kept is what the report
        reads, so checking a processed folder separates nothing."""
        from loudnesslab import decode
        quiet = np.zeros_like(self.drums)
        parts = {"drums": self.drums, "bass": 0.5 * self.drums,
                 "vocals": quiet, "other": quiet}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(decode, "decode", return_value=self.drums), \
                    mock.patch.object(stems, "separate", return_value=parts), \
                    contextlib.redirect_stdout(io.StringIO()):
                cli._separate_for_kicks([{"path": "a.mp3", "name": "a", "amount": 5.0,
                                          "skip": None, "stem_kicks": True}],
                                        Path(tmp), porcelain=True, quiet=True)
            _, separated = self.run_report(Path(tmp))
        self.assertEqual(separated, 0)

    def test_a_song_the_report_separated_is_ready_for_processing(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, separated = self.run_report(Path(tmp))
            self.assertEqual(separated, 1)
            self.assertTrue(stems.has_kick_source(Path(tmp), self.drums, guide=True))
            self.assertIsNotNone(stems.load_kick_source(Path(tmp), self.drums, RATE))

    def test_what_the_report_kept_before_is_moved_over_not_redone(self):
        """The songs already separated for the report, in its old place,
        are not separated again: read once, moved into the shared store."""
        import soxr
        with tempfile.TemporaryDirectory() as old, tempfile.TemporaryDirectory() as tmp:
            mono = self.drums.mean(axis=1).astype(np.float64)
            small = soxr.resample(mono, RATE, fixtures.LEGACY_RATE).astype(np.float32)
            np.savez_compressed(Path(old) / f"{stems.audio_key(self.drums)}-demucs.npz",
                                drums=small, bass=np.zeros_like(small))
            moved, separated = self.run_report(Path(tmp), legacy=Path(old))
            fresh, _ = self.run_report(Path(tempfile.mkdtemp(dir=tmp)))
            self.assertEqual(separated, 0)
            self.assertTrue(stems.has_kick_source(Path(tmp), self.drums, report=True))
        # Read from the moved copy, the report says what a fresh one says.
        number = r"-?\d+\.?\d*"
        self.assertEqual(re.sub(number, "#", moved), re.sub(number, "#", fresh))

    def test_adding_the_reports_parts_keeps_the_air_guide(self):
        # Processing kept the drums and the air guide; the report's old
        # copy is then moved over, which brings no guide of its own. The
        # guide must survive the rewrite, and nothing is separated.
        import soxr
        quiet = np.zeros_like(self.drums)
        with tempfile.TemporaryDirectory() as old, tempfile.TemporaryDirectory() as tmp:
            stems.store_kick_source(Path(tmp), self.drums, RATE, self.drums,
                                    [quiet, 0.1 * self.drums])
            small = soxr.resample(self.drums.mean(axis=1).astype(np.float64), RATE,
                                  fixtures.LEGACY_RATE).astype(np.float32)
            np.savez_compressed(Path(old) / f"{stems.audio_key(self.drums)}-demucs.npz",
                                drums=small, bass=np.zeros_like(small))
            with mock.patch.object(stems, "separate") as separate:
                fixtures.keep_separation(self.drums, "demucs", Path(tmp), Path(old))
            separate.assert_not_called()
            self.assertTrue(stems.has_kick_source(Path(tmp), self.drums,
                                                  guide=True, report=True))

    def test_the_kept_copy_holds_the_machine_checks_band(self):
        # The machine check compares kicks up to 2 kHz, where the beater
        # click is; the synthetic kicks above have little there, so this
        # asks the kept copy for it directly.
        from loudnesslab import machine
        t = np.arange(RATE * 2) / RATE
        tone = 0.5 * np.sin(2 * np.pi * 0.75 * machine.BAND_HZ[1] * t)
        x = np.column_stack([tone, tone]).astype(np.float32)
        parts = {name: x for name in stems.STEMS}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(stems, "separate", return_value=parts):
            fixtures.separated(x, "demucs", Path(tmp))
            kept, hit = fixtures.separated(x, "demucs", Path(tmp))
        self.assertTrue(hit)
        middle = slice(RATE // 2, -RATE // 2)
        self.assertAlmostEqual(float(np.std(kept["drums"][middle, 0])),
                               float(np.std(tone[middle])), delta=0.01)

    def test_several_at_a_time_prints_the_same_report(self):
        """The analysis runs in a pool; the report must not care. Two
        folders of three tracks each (different kits, so a mix-up would
        show), on one worker and on three: word for word the same, folder
        headings and order included, and each track separated once."""
        from loudnesslab import decode
        kits = [fixtures.backbeat(seconds=20.0, seed=s)[0] for s in range(3)]
        by_name = {f"{f}-{i}.mp3": kits[i] for f in "ab" for i in range(3)}

        def run(workers, cache):
            folders = [cache / "a", cache / "b"]
            for folder in folders:
                folder.mkdir()
            cache = cache / "kept"
            out = io.StringIO()
            with mock.patch.object(decode, "require_tools"), \
                    mock.patch.object(decode, "find_audio",
                                      side_effect=lambda d: [Path(f"{d.name}-{i}.mp3")
                                                             for i in range(3)]), \
                    mock.patch.object(decode, "probe", return_value={"bpm": 104.0}), \
                    mock.patch.object(decode, "tempo_with_source",
                                      return_value=(104.0, "the TBPM tag")), \
                    mock.patch.object(decode, "decode",
                                      side_effect=lambda p, rate: by_name[p.name]), \
                    mock.patch.object(stems, "separate",
                                      side_effect=lambda x, rate, b: {
                                          "drums": x, "bass": np.zeros_like(x),
                                          "other": np.zeros_like(x),
                                          "vocals": np.zeros_like(x)}) as separate, \
                    contextlib.redirect_stdout(out):
                fixtures.measure_files(folders, ["demucs"],
                                       cache=cache, workers=workers)
            return out.getvalue(), separate.call_count

        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as three:
            alone, separated_alone = run(1, Path(one))
            pooled, separated_pooled = run(3, Path(three))
        self.assertEqual(pooled, alone)
        # Same audio in both folders: kept once per kit, not per track.
        self.assertEqual((separated_alone, separated_pooled), (3, 3))
        self.assertLess(alone.index("\na\n"), alone.index("\nb\n"))

    def test_it_says_where_processing_uses_the_sound_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            text, _ = self.run_report(Path(tmp), _tresillo()[0], 110.0)
        self.assertIn("processing uses the sound filter here", text)

    def test_it_prints_the_sound_column_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            text, _ = self.run_report(Path(tmp))
        # The backbeat fits a grid on weight alone: no sound filter there.
        self.assertNotIn("processing uses the sound filter", text)
        # A silent bass part: no notes, and none of the low end.
        self.assertIn("bassline: no notes found; the bass carries 0% of the low end",
                      text)
        self.assertIn("demucs+sound", text)
        line = next(l for l in text.splitlines() if "by sound:" in l)
        self.assertIn("then grid: eighths", line)
        # The backbeat's snares and claps are on beats 2 and 4, its toms
        # and scratches mostly between: some of the dropped, not all.
        on_beat = int(re.search(r"\((\d+) of them on a beat", line).group(1))
        dropped = int(re.search(r"dropped (\d+) not the kick", line).group(1))
        self.assertTrue(0 < on_beat < dropped, line)
        self.assertRegex(line, r"matching \d\.\d\d-\d\.\d\d \(median \d\.\d\d\), "
                               r"kick in them \d\.\d\d-\d\.\d\d, "
                               r"\d+ at the alignment limit\)")
        self.assertIn("ms from the grid", line)
        summary = text[text.index("implied tempo"):]
        self.assertRegex(summary, r"demucs\+sound\s+1 of 1")



class TestWhereTheDroppedHitsAre(unittest.TestCase):
    """The report's answer to "real kicks, or not?" for on-beat hits the
    sound filter drops: bunched in one stretch with no kept kick inside
    (a section with its own kick sound), or between kept kicks
    throughout (something on some beats, changing the kick under it)."""

    period = 0.5 * RATE                            # 120 BPM

    def spans(self, dropped, kept):
        return fixtures.dropped_spans(np.asarray(dropped, dtype=float),
                                      np.asarray(kept, dtype=float), RATE, 120.0)

    def test_a_section_with_its_own_kick(self):
        beats = np.arange(120) * self.period
        section = (beats >= 20 * RATE) & (beats < 32 * RATE)
        text = self.spans(beats[section], beats[~section])
        self.assertIn(f"{section.sum()} dropped, 0 kept among them", text)

    def test_something_on_2_and_4(self):
        beats = np.arange(120) * self.period
        text = self.spans(beats[1::2], beats[0::2])
        # One run the length of the track, the kept kicks between its hits.
        self.assertIn("60 dropped, 59 kept among them", text)
        self.assertNotIn("more elsewhere", text)

    def test_the_report_shows_a_section_with_another_kick(self):
        rng = np.random.default_rng(0)
        n, beat = int(50 * RATE), 60 / 116
        track = np.zeros(n)
        t = np.arange(int(0.3 * RATE)) / RATE
        boom = (np.sin(2 * np.pi * np.cumsum(75 * (1 + 0.2 * np.exp(-t * 30))) / RATE)
                * np.exp(-t * 12))
        for b in np.arange(0.5, 49, beat):
            fixtures._place(track, b, 0.9 * (boom if 20 <= b < 32
                                             else fixtures._kick(t.size, rng)))
        track = track / np.abs(track).max() * 0.8
        drums = np.stack([track, track], axis=1).astype(np.float32)
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        kept, _, report = subbass.select_kicks(drums, RATE, kicks, strengths,
                                               116.0, by_sound=True)
        line = fixtures.sound_line(drums, kept, report, 116.0, 50 / 60,
                                   kicks, strengths)
        self.assertRegex(line, r"where: 0:(19|20)\.\d-0:3[12]\.\d \d+ dropped, 0 kept")



def _layered(kick_under_it: bool, seconds: float = 40.0, bpm: float = 116.0,
             seed: int = 0, between_beats: bool = False):
    """Vogue's pattern, as the reports measured it: a kick on 1 and 3,
    and on 2 and 4 a heavy layered sound -- a low body and a snare -- with
    (or without) the kick under it. The layer is set so the kick under it
    matches the kick alone at about 0.5, where Vogue's read 0.46-0.51.
    `between_beats` moves every layered hit (kick and all) half a beat
    later, off the quarter grid, and puts a plain kick on every beat.
    Returns (drums, kick times, layer times)."""
    rng = np.random.default_rng(seed)
    n, beat = int(seconds * RATE), 60 / bpm
    t = np.arange(int(0.3 * RATE)) / RATE
    body = (np.sin(2 * np.pi * np.cumsum(95 * (1 + 0.3 * np.exp(-t * 40))) / RATE)
            * np.exp(-t * 30))
    track = np.zeros(n)
    kicks, layers = [], []
    for i, b in enumerate(np.arange(0.5, seconds - 1, beat)):
        at = b + beat / 2 if between_beats else b
        if between_beats:
            fixtures._place(track, b, 0.9 * fixtures._kick(t.size, rng))
            kicks.append(b)
        if (i % 2 == 0 and not between_beats) or (i % 2 == 1 and kick_under_it):
            fixtures._place(track, at, 0.9 * fixtures._kick(t.size, rng))
            kicks.append(at)
        if i % 2 == 1:
            fixtures._place(track, at, 3.0 * body + 0.5 * fixtures._snare(t.size, rng))
            layers.append(at)
    track = track / np.abs(track).max() * 0.8
    return (np.stack([track, track], axis=1).astype(np.float32),
            np.array(sorted(kicks)), np.array(layers))


class TestAKickUnderAnotherSound(unittest.TestCase):
    """On the beat, the whole kick in it, something else on top: kept."""

    def select(self, drums, bpm):
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        return subbass.select_kicks(drums, RATE, kicks, strengths, bpm,
                                    by_sound=True)

    def test_the_kicks_under_the_layer_are_kept(self):
        drums, truth, layers = _layered(True)
        from loudnesslab import machine
        hits = (truth * RATE).astype(int)
        _, match = machine.sounds_like_the_kick(drums, RATE, hits)
        # The pattern reproduced: the layered kicks sound half like the kick.
        self.assertAlmostEqual(float(np.median(match[1::2])), 0.5, delta=0.1)
        kept, _, report = self.select(drums, 116.0)
        recall, precision, _ = fixtures.score(kept, truth)
        self.assertGreaterEqual(recall, 0.98)
        self.assertGreaterEqual(precision, 0.98)
        self.assertGreaterEqual(report["kick_under_another_sound"], 0.9 * layers.size)

    def test_the_layer_alone_is_not(self):
        drums, truth, layers = _layered(False)
        kept, _, report = self.select(drums, 116.0)
        self.assertLess(fixtures.score(kept, layers)[0], 0.05)
        self.assertGreaterEqual(fixtures.score(kept, truth)[0], 0.98)
        self.assertEqual(report["kick_under_another_sound"], 0)

    def test_only_on_the_grid(self):
        # The heavy toms on the "and" are off a quarter grid, whatever is
        # in them; and with no tag there is no grid to put anything back on.
        drums, truth, toms = _kit_with_heavy_toms()
        kept, _, _ = self.select(drums, 110.0)
        self.assertLess(fixtures.score(kept, toms)[0], 0.05)
        drums, truth, layers = _layered(True)
        _, _, report = self.select(drums, None)
        self.assertEqual(report["kick_under_another_sound"], 0)
        # The whole kick in it, but between the beats: stays out.
        drums, truth, layers = _layered(True, between_beats=True)
        kept, _, report = self.select(drums, 116.0)
        self.assertEqual(report["kick_under_another_sound"], 0)
        self.assertLess(fixtures.score(kept, layers)[0], 0.05)



def _tresillo(scattered_per_beat: float = 1.5, seconds: float = 40.0,
              bpm: float = 110.0, seed: int = 0):
    """Domino Dancing's case: a sparse, syncopated kick -- three a bar on
    the sixteenths, 3-3-2 -- among heavy low percussion landing anywhere,
    often enough that no grid fits until it is set aside.
    Returns (drums, kick times, percussion times)."""
    rng = np.random.default_rng(seed)
    n, beat = int(seconds * RATE), 60 / bpm
    track = np.zeros(n)
    kicks, other = [], []
    for bar in np.arange(0.5, seconds - 2, 4 * beat):
        for sixteenth in (0, 3, 6):
            at = bar + sixteenth * beat / 4
            fixtures._place(track, at, 0.9 * fixtures._kick(int(0.3 * RATE), rng))
            kicks.append(at)
    for _ in range(int(scattered_per_beat * (seconds - 2) / beat)):
        at = rng.uniform(0.5, seconds - 1.5)
        if np.min(np.abs(np.array(kicks) - at)) < 0.13:
            continue
        fixtures._place(track, at, 0.9 * fixtures._tom(int(0.35 * RATE),
                                                      rng.choice([64, 72, 85])))
        other.append(at)
    track = track / np.abs(track).max() * 0.8
    return (np.stack([track, track], axis=1).astype(np.float32),
            np.array(kicks), np.array(sorted(other)))


class TestChoosingTheKicks(unittest.TestCase):
    """`choose_kicks`, what processing uses: the kick-sound filter only
    where no grid fits without it."""

    def test_it_steps_in_where_no_grid_fits(self):
        drums, truth, other = _tresillo()
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        _, _, plain = subbass.select_kicks(drums, RATE, kicks, strengths, 110.0)
        self.assertIsNone(plain["grid_bpm"])
        kept, _, report = subbass.choose_kicks(drums, RATE, kicks, strengths, 110.0)
        self.assertTrue(report["by_sound"])
        self.assertEqual(report["grid_step"], 4)
        recall, precision, _ = fixtures.score(kept, truth)
        self.assertGreaterEqual(precision, 0.98)
        self.assertGreaterEqual(recall, 0.9)
        self.assertLess(fixtures.score(kept, other)[0], 0.05)
        self.assertIn("not the kick's sound",
                      subbass.describe_selection(report, 110.0))

    def test_where_a_grid_fits_nothing_changes(self):
        # Vogue's kind: the grid fits on weight alone, so the result is
        # exactly what it was before the sound filter existed.
        for drums in (_layered(True)[0], fixtures.backbeat(seconds=30.0)[0]):
            kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
            bpm = 116.0 if drums.shape[0] == int(40.0 * RATE) else 104.0
            plain = subbass.select_kicks(drums, RATE, kicks, strengths, bpm)
            chosen = subbass.choose_kicks(drums, RATE, kicks, strengths, bpm)
            self.assertIsNotNone(plain[2]["grid_bpm"])
            self.assertFalse(chosen[2]["by_sound"])
            np.testing.assert_array_equal(plain[0], chosen[0])

    def test_no_grid_either_way_keeps_what_weight_chose(self):
        # Tell It to My Heart's case: the sound filter finds no grid
        # either, so it is not used -- weight alone decides, as before.
        drums, _, _ = _tresillo()
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        plain = subbass.select_kicks(drums, RATE, kicks, strengths, 97.0)
        by_sound = subbass.select_kicks(drums, RATE, kicks, strengths, 97.0,
                                        by_sound=True)
        self.assertIsNone(by_sound[2]["grid_bpm"])
        chosen = subbass.choose_kicks(drums, RATE, kicks, strengths, 97.0)
        self.assertFalse(chosen[2]["by_sound"])
        np.testing.assert_array_equal(plain[0], chosen[0])

    def test_no_tag_no_sound_filter(self):
        drums, _, _ = _tresillo()
        kicks, strengths = subbass.detect_kicks(drums, RATE, drums)
        plain = subbass.select_kicks(drums, RATE, kicks, strengths, None)
        chosen = subbass.choose_kicks(drums, RATE, kicks, strengths, None)
        self.assertFalse(chosen[2]["by_sound"])
        np.testing.assert_array_equal(plain[0], chosen[0])



def _slow_then_fast(item):
    """Earlier items take longer, so a pool finishes them out of order."""
    import time
    time.sleep(0.05 * (5 - item))
    return f"done {item}"


class TestThePipeline(unittest.TestCase):
    """render.pipeline: prepare here, work in the pool, report in order --
    and the pool is busy while the next item is still being prepared.
    That overlap is the point: Demucs on one track while the cores process
    the ones already separated, instead of all separating, then all the
    rest."""

    def run_it(self, workers, prepare_s=0.0):
        import time
        events = []

        def prepare(item):
            time.sleep(prepare_s)
            events.append(("prepare", item))

        def done(n, total, result):
            events.append(("done", n))

        results = render.pipeline(list(range(5)), _slow_then_fast, workers,
                                  prepare, done)
        return results, events

    def test_results_come_back_in_order(self):
        for workers in (1, 3):
            results, events = self.run_it(workers)
            self.assertEqual(results, [f"done {i}" for i in range(5)])
            self.assertEqual([e[1] for e in events if e[0] == "done"],
                             [1, 2, 3, 4, 5])

    def test_each_item_is_prepared_before_its_work(self):
        _, events = self.run_it(3)
        self.assertEqual([e[1] for e in events if e[0] == "prepare"],
                         list(range(5)))

    def test_no_more_than_ahead_are_in_the_pool(self):
        # Each item can be a decoded track: preparing must wait for the
        # pool rather than queue a folder's worth in memory.
        events = []
        render.pipeline(list(range(6)), _slow_then_fast, 2,
                        lambda item: events.append(("prepare", item)),
                        lambda n, total, result: events.append(("done", n)),
                        ahead=2)
        for i, event in enumerate(events):
            if event[0] == "prepare":
                prepared = sum(1 for e in events[:i + 1] if e[0] == "prepare")
                finished = sum(1 for e in events[:i] if e[0] == "done")
                self.assertLessEqual(prepared - finished, 2 + 1, events)

    def test_what_prepare_returns_is_what_the_work_gets(self):
        for workers in (1, 2):
            results = render.pipeline([1, 2, 3], abs, workers,
                                      prepare=lambda item: -10 * item)
            self.assertEqual(results, [10, 20, 30])

    def test_work_overlaps_the_preparing(self):
        # Preparing is slow (as separating is): results arrive before the
        # last item has been prepared, rather than all after.
        _, events = self.run_it(2, prepare_s=0.6)
        last_prepare = max(i for i, e in enumerate(events) if e[0] == "prepare")
        first_done = min(i for i, e in enumerate(events) if e[0] == "done")
        self.assertLess(first_done, last_prepare)


if __name__ == "__main__":
    unittest.main()


class TestWhereTheTimeWent(unittest.TestCase):
    """34 songs in an hour, and no way to tell whether separating or
    processing was the slow half: the run now says."""

    def results(self, seconds, n):
        return [{"status": "ok", "seconds": seconds} for _ in range(n)]

    def test_separating_set_the_pace(self):
        said = cli._timing(self.results(40.0, 10), 4, 1000.0,
                           {"separated": 10, "separate_s": 900.0,
                            "devices": {"mps"}, "done": 10})
        self.assertIn("Processing: 40 s a track, 4 at a time -- 10 s a track", said)
        self.assertIn("Separating: 90 s a track on the Mac's graphics chip", said)
        self.assertIn("Separating set the pace", said)
        self.assertNotIn("separated before", said)

    def test_processing_set_the_pace(self):
        said = cli._timing(self.results(120.0, 10), 2, 700.0,
                           {"separated": 6, "separate_s": 120.0,
                            "devices": {"cpu"}, "done": 10})
        self.assertIn("on the processor, 6 track(s); 4 were separated before.", said)
        self.assertIn("Processing set the pace", said)

    def test_nothing_separated_says_nothing_about_it(self):
        said = cli._timing(self.results(30.0, 3), 2, 60.0,
                           {"separated": 0, "separate_s": 0.0, "devices": set(),
                            "done": 3})
        self.assertIn("Processing: 30 s a track", said)
        self.assertNotIn("Separating", said)
        self.assertIsNone(cli._timing([{"status": "skipped"}], 2, 1.0, None))

    def test_every_track_is_timed(self):
        result = render.one({"path": "x.mp3", "name": "x", "folder": "f",
                             "skip": "nothing to do", "amount": 0.0})
        self.assertIn("seconds", result)


class TestAGpuThatFailsIsGivenUp(unittest.TestCase):
    """When the Mac's graphics chip fails, the track is separated on the
    processor -- and the rest of the run goes there directly, rather than
    failing on the graphics chip first every time."""

    def test_tried_once_then_left(self):
        import contextlib as ctx
        import types

        class Tensor(np.ndarray):
            def cpu(self):
                return self

            def numpy(self):
                return np.asarray(self)

        tried = []

        def apply_model(model, mix, device, **_):
            tried.append(device)
            if device == "mps":
                raise RuntimeError("an operation the GPU lacks")
            return np.stack([np.asarray(mix[0])] * 4)[None].view(Tensor)

        torch = types.SimpleNamespace(
            from_numpy=lambda a: a.view(Tensor), no_grad=ctx.nullcontext,
            backends=types.SimpleNamespace(
                mps=types.SimpleNamespace(is_available=lambda: True)),
            cuda=types.SimpleNamespace(is_available=lambda: False))
        model = types.SimpleNamespace(sources=["drums", "bass", "other", "vocals"])
        model.to = lambda device: model
        model.eval = lambda: model
        modules = {"torch": torch, "demucs": types.ModuleType("demucs"),
                   "demucs.apply": types.SimpleNamespace(apply_model=apply_model)}
        x = np.random.default_rng(0).standard_normal((4000, 2)).astype(np.float32)
        self.addCleanup(stems._loaded.pop, "mps_failed", None)
        with mock.patch.dict(sys.modules, modules):
            for _ in range(3):
                # With a shift, the path through Demucs's own apply_model,
                # which is what is faked here; without one (the setting
                # since 2026-09-29) separate_in_batches runs, and its GPU
                # fallback is the same code around it.
                out = stems._demucs(x, model, shifts=1)
        self.assertEqual(tried, ["mps", "cpu", "cpu", "cpu"])
        self.assertEqual(stems.last_device["name"], "cpu")
        self.assertIn("an operation the GPU lacks", stems.gpu_failure())
        np.testing.assert_allclose(out["drums"], x, atol=1e-5)


def _stamp(item):
    """Module level, so the pool can pickle it: when it ran."""
    import time
    start = time.time()
    time.sleep(0.4)
    return item["seconds"], start, time.time()


class TestLongTracksRunAlone(unittest.TestCase):
    """Three 20-minute medleys at once, 28 GB on a 16 GB Mac, never finished
    (2026-12-06)."""

    def spans(self, minutes):
        jobs = [{"seconds": m * 60.0} for m in minutes]
        with mock.patch.object(render, "physical_memory_gb", return_value=16.0):
            return render.pipeline(jobs, _stamp, 3, weight=render.job_gb,
                                   budget=render.memory_budget_gb(3))

    @staticmethod
    def overlap(a, b):
        return a[1] < b[2] and b[1] < a[2]

    def test_nothing_runs_beside_a_medley(self):
        done = self.spans([3, 20, 20, 4, 4])
        self.assertEqual([d[0] / 60 for d in done], [3, 20, 20, 4, 4])
        for i, a in enumerate(done):
            for b in done[i + 1:]:
                if max(a[0], b[0]) == 1200:
                    self.assertFalse(self.overlap(a, b), (a, b))

    def test_what_a_track_is_allowed(self):
        self.assertEqual(render.job_gb({"seconds": 240.0}), render.WORKER_GB)
        self.assertEqual(render.job_gb({"seconds": None}), render.WORKER_GB)
        self.assertEqual(render.job_gb({}), render.WORKER_GB)
        self.assertGreater(render.job_gb({"seconds": 1200.0}), 9.0)

    def test_ordinary_tracks_are_never_held_back(self):
        for workers in (3, 5):
            with mock.patch.object(render, "physical_memory_gb", return_value=16.0):
                self.assertGreaterEqual(render.memory_budget_gb(workers),
                                        workers * render.WORKER_GB)


class TestHowManyAtATime(unittest.TestCase):
    def test_half_the_cores_unless_memory_runs_out_first(self):
        with mock.patch.object(render.os, "cpu_count", return_value=10):
            # 16 GB is Jeff's Mac: four at a time swapped (3.7 GB a track);
            # two at 2.8 GB left room for a third.
            for memory, expected in ((64.0, 5), (16.0, 3), (8.0, 1), (4.0, 1), (None, 5)):
                with mock.patch.object(render, "physical_memory_gb", return_value=memory):
                    self.assertEqual(render.default_jobs(), expected, memory)

    def test_the_run_says_when_it_did_not_fit(self):
        results = [{"status": "ok", "seconds": 40.0, "peak_gb": 3.0}] * 4
        with mock.patch.object(render, "physical_memory_gb", return_value=16.0):
            said = cli._timing(results, 4, 100.0, None)
        self.assertIn("Memory: up to 3.0 GB a track, 4 at a time, on a machine "
                      "with 16 GB.", said)
        self.assertIn("swapping to disk", said)
        with mock.patch.object(render, "physical_memory_gb", return_value=64.0):
            self.assertNotIn("swapping", cli._timing(results, 4, 100.0, None))

    def test_every_track_carries_its_peak(self):
        result = render.one({"path": "x.mp3", "name": "x", "folder": "f",
                             "skip": "nothing to do", "amount": 0.0})
        self.assertGreater(result["peak_gb"], 0.0)


def _mlx_with_metal() -> bool:
    """demucs-mlx's spectrogram needs Metal: a Mac. On Linux its MLX
    installs and imports, and then fails on the first STFT."""
    if not (importlib.util.find_spec("demucs_mlx") and importlib.util.find_spec("demucs")):
        return False
    try:
        import mlx.core as mx
        return bool(mx.metal.is_available())
    except Exception:
        return False


@unittest.skipUnless(_mlx_with_metal(), "demucs-mlx needs a Mac (Metal)")
class TestSeparatingWithMLX(unittest.TestCase):
    def test_the_same_parts_as_pytorch(self):
        """The MLX separator, as `stems` calls it, against PyTorch Demucs on
        one model: random weights converted with the package's own
        converter (the real ones cannot be downloaded here). What this
        holds is the wrapper -- the normalising, the channel order, the
        lengths, the stem names -- which the package's own parity claim
        does not cover. A quiet input catches a wrapper that forgets to
        normalise."""
        import torch
        from demucs.htdemucs import HTDemucs
        from demucs_mlx import model_converter
        from demucs_mlx.mlx_convert import convert_single_model

        torch.manual_seed(0)
        model = HTDemucs(sources=list(stems.STEMS), samplerate=stems.MODEL_RATE,
                         segment=4, channels=8, t_layers=1).eval()
        converted = convert_single_model(model)
        rng = np.random.default_rng(1)
        x = (rng.standard_normal((int(9.3 * RATE), 2)) * 0.02).astype(np.float32)
        for key in [k for k in stems._loaded if k.startswith("demucs-mlx")]:
            del stems._loaded[key]
        with mock.patch.object(model_converter, "get_mlx_model",
                               return_value=converted):
            mlx = stems.separate(x, RATE, "demucs-mlx")
        for key in [k for k in stems._loaded if k.startswith("demucs-mlx")]:
            del stems._loaded[key]
        torch_parts = stems.separate(x, RATE, "demucs", model=model,
                                     options={"shifts": 0})
        self.assertEqual(sorted(mlx), sorted(stems.STEMS))
        for name in stems.STEMS:
            self.assertEqual(mlx[name].shape, x.shape, name)
            ref = torch_parts[name].astype(np.float64)
            diff = ref - mlx[name]
            close = 10 * np.log10(np.sum(ref ** 2) / max(np.sum(diff ** 2), 1e-30))
            self.assertGreater(close, 60.0, f"{name}: {close:.1f} dB")


class TestTheSeparationSpeedTest(unittest.TestCase):
    """tools/separation_speed.py: what it compares, and what it will
    recommend. The timings only mean anything on the Mac that runs it."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import separation_speed
        cls.tool = separation_speed

    def test_kicks_agree_within_ten_ms(self):
        a = np.array([0, 24000, 48000, 72000])
        self.assertEqual(self.tool.kick_agreement(a, a + 300, 48000), 1.0)   # 6 ms
        self.assertEqual(self.tool.kick_agreement(a, a + 720, 48000), 0.0)   # 15 ms
        self.assertAlmostEqual(self.tool.kick_agreement(a, a[:2], 48000), 4 / 6)
        self.assertEqual(self.tool.kick_agreement(a[:0], a[:0], 48000), 1.0)

    def test_closeness(self):
        x = np.random.default_rng(0).standard_normal(1000)
        self.assertEqual(self.tool.closeness_db(x, x), 120.0)
        self.assertAlmostEqual(self.tool.closeness_db(x, 0.9 * x), 20.0, places=6)

    def row(self, name, seconds, kicks):
        return {"name": name, "seconds": seconds, "kicks": kicks}

    def test_one_way_keeps_its_drum_parts_and_its_numbers(self):
        """The child half: each way runs in a process of its own and
        hands back its timing as JSON and its drum parts in a file."""
        rng = np.random.default_rng(0)
        songs = [rng.standard_normal((RATE * 2, 2)).astype(np.float32) for _ in range(2)]
        with tempfile.TemporaryDirectory() as scratch:
            files = [Path(scratch) / f"{i}.wav" for i in range(2)]
            decoded = dict(zip(files, songs))
            fake = lambda x, rate, backend, options=None: {"drums": x * 0.5}
            with mock.patch.object(self.tool.decode, "decode",
                                   side_effect=lambda path, rate: decoded[path]), \
                    mock.patch.object(self.tool.stems, "separate", side_effect=fake), \
                    mock.patch.object(self.tool.stems, "available",
                                      return_value=["demucs", "demucs-mlx"]):
                result = self.tool.one_way("MLX", files, Path(scratch) / "out.npz")
            json.dumps(result)           # it travels to the parent as JSON
            self.assertIsNone(result["failure"])
            self.assertGreaterEqual(result["seconds"], 0.0)
            with np.load(Path(scratch) / "out.npz") as held:
                back = [held[f"arr_{i}"] for i in range(len(held.files))]
        self.assertEqual(len(back), 2)
        for got, song in zip(back, songs):
            np.testing.assert_array_equal(got, song * 0.5)

    def test_a_way_not_installed_is_said_not_run(self):
        with mock.patch.object(self.tool.stems, "available", return_value=["demucs"]):
            result = self.tool.one_way("MLX", [], Path("unused.npz"))
        self.assertIn("not installed", result["failure"])

    def test_no_way_asks_for_more_than_one_piece_at_a_time_of_mlx(self):
        """MLX at 2 pieces ran a 16 GB Mac into swap for 13 minutes on one
        song (twice measured, 2026-09-29 and 2026-10-04) and was dropped from
        the test. This is what stops it creeping back in unannounced."""
        mlx = [options for name, backend, options in self.tool.CONFIGS
               if backend == "demucs-mlx"]
        self.assertTrue(mlx, "MLX should still be tested, at one piece")
        for options in mlx:
            self.assertEqual(options["batch"], 1)

    def test_the_ways_are_named_once_and_include_the_reference_and_yardstick(self):
        names = [name for name, _, _ in self.tool.CONFIGS]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn(self.tool.REFERENCE, names)
        self.assertIn(self.tool.YARDSTICK, names)

    def test_a_child_stderr_is_shown_as_it_comes_and_kept(self):
        """Progress must reach the screen (a way taking minutes looked like
        a crash) AND be kept: passing stderr straight through alone made a
        dead way's report say "stopped" where it used to say why."""
        command = [sys.executable, "-c",
                   "import sys; sys.stderr.write('one\\ntwo\\n\\nthree\\nfour\\n'); print('out')"]
        shown = io.StringIO()
        with contextlib.redirect_stderr(shown):
            stdout, tail = self.tool._run_child(command, keep=3)
        self.assertEqual(stdout.strip(), "out")
        # The child's lines, in order. Not "nothing else": Python itself warns
        # on stderr about forking a process that already has threads, which
        # other tests in this file leave behind.
        said = [line for line in shown.getvalue().splitlines()
                if line in ("one", "two", "three", "four")]
        self.assertEqual(said, ["one", "two", "three", "four"])
        self.assertEqual(tail, ["two", "three", "four"])     # blank lines skipped

    def test_a_child_with_a_lot_to_say_on_stderr_does_not_stall(self):
        """A full stderr pipe blocks the child while the parent waits on its
        stdout: a deadlock that would look exactly like a slow way."""
        command = [sys.executable, "-c",
                   "import sys; sys.stderr.write('x' * 400000 + '\\n'); print('done')"]
        with contextlib.redirect_stderr(io.StringIO()):
            stdout, tail = self.tool._run_child(command)
        self.assertEqual(stdout.strip(), "done")
        self.assertEqual(len(tail[-1]), 400000)

    def test_a_way_that_dies_says_why_in_the_report(self):
        """Through the real child: a way the child does not know about dies
        with a traceback, and that traceback is what the report quotes."""
        import wave
        with tempfile.TemporaryDirectory() as scratch:
            with wave.open(str(Path(scratch) / "song.wav"), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(RATE)
                handle.writeframes(bytes(RATE * 2))
            lines, shown = [], io.StringIO()
            with mock.patch.object(self.tool, "CONFIGS",
                                   [("nope", "demucs", {"batch": 1})]), \
                    mock.patch.object(self.tool, "REFERENCE", "nope"), \
                    contextlib.redirect_stderr(shown):
                self.tool.run(Path(scratch), songs=1, out=lines.append)
        failed = [line for line in lines if "failed:" in line]
        self.assertEqual(len(failed), 1, lines)
        self.assertIn("StopIteration", failed[0])             # not just "stopped"
        self.assertNotIn("failed: stopped", failed[0])
        self.assertIn("StopIteration", shown.getvalue())      # and it was shown live
        self.assertTrue(any("nope: starting" in line for line in lines))

    def test_the_fastest_that_finds_the_same_kicks(self):
        rows = [self.row("now", 100, 1.0), self.row("random shift", 104, 0.985),
                self.row("MLX", 40, 1.0), self.row("faster but wrong", 30, 0.90)]
        said = self.tool.recommend(rows)
        self.assertIn("Recommendation: MLX -- 60% faster", said)

    def test_the_yardstick_itself_is_never_recommended(self):
        rows = [self.row("now", 100, 1.0), self.row("random shift", 90, 0.985)]
        self.assertIn("keep separating as now", self.tool.recommend(rows))

    def test_a_failure_is_never_recommended(self):
        rows = [self.row("now", 100, 1.0), self.row("random shift", 104, 0.99),
                self.row("MLX", None, 1.0)]
        self.assertIn("keep separating as now", self.tool.recommend(rows))

    def test_a_loose_yardstick_still_needs_95_percent(self):
        rows = [self.row("now", 100, 1.0), self.row("random shift", 104, 0.10),
                self.row("MLX", 50, 0.40)]
        self.assertIn("keep separating as now", self.tool.recommend(rows))


@unittest.skipUnless(importlib.util.find_spec("demucs") and importlib.util.find_spec("torch"),
                     "Demucs is not installed")
class TestSeparatingInBatches(unittest.TestCase):
    def test_the_same_as_demucs_own_loop(self):
        """Several pieces at once must be Demucs's own split-and-blend,
        not an approximation of it. A model with random weights will do:
        this is about the arithmetic around the model, not the model."""
        import torch
        from demucs.apply import BagOfModels, apply_model
        from demucs.htdemucs import HTDemucs
        torch.manual_seed(0)
        model = HTDemucs(sources=["drums", "bass", "other", "vocals"],
                         samplerate=44100, segment=7.8).eval()
        mix = torch.randn(1, 2, int(44100 * 21.3)) * 0.1
        expected = apply_model(model, mix, shifts=0, split=True, overlap=0.25, device="cpu")
        for batch in (1, 3, 4):
            got = stems.separate_in_batches(model, mix, "cpu", overlap=0.25, batch=batch)
            self.assertLess(float((got - expected).abs().max()), 1e-6, batch)
        got = stems.separate_in_batches(BagOfModels([model]), mix, "cpu", batch=4)
        self.assertLess(float((got - expected).abs().max()), 1e-6)
