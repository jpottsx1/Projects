"""loudnesslab/warp.py and tools/warp_beats.py: a drifting drummer pulled
onto one steady tempo.

The map is tested on numbers alone. The whole chain is tested on the drift
tool's synthetic drummer (tests/test_measure_drift.py: 4% faster over 40
bars, every beat 5-20 ms off, a two-bar stop), with the TRUE stems through
the shared cache, so what is tested is the warp and not Demucs. The check
is the beats followed again on the warped drum part, not the map's own
idea of where they went.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from loudnesslab import warp  # noqa: E402
import warp_beats as wb  # noqa: E402
from tests.test_measure_drift import drummer, through_the_cache  # noqa: E402

RATE = wb.RATE


def drifting_beats(bars=40, bpm=120.0, drift=0.04, rate=RATE):
    tempo = bpm * (1 + drift * np.arange(bars * 4) / (bars * 4))
    return rate * (1.0 + np.concatenate([[0.0], np.cumsum(60.0 / tempo)]))


class TestTheMap(unittest.TestCase):

    def test_bar_lines_land_on_an_even_grid(self):
        beats = drifting_beats()
        found = np.ones(beats.size, bool)
        m = warp.time_map(beats, found, 0, int(beats[-1] + RATE), RATE, mode="bars")
        self.assertTrue(np.allclose(m.source, beats[::4]))
        gaps = np.diff(m.target)
        self.assertLess(np.ptp(gaps), 1e-6 * gaps.mean())
        # The average tempo: 120 rising to 124.8, so about 122.4.
        self.assertAlmostEqual(m.bpm, 122.4, delta=0.3)
        # The first anchor stays put; the song keeps its length near enough.
        self.assertAlmostEqual(m.target[0], beats[0])
        self.assertLess(abs(m.length_out - m.length_in) / m.length_in, 0.005)

    def test_the_phase_picks_the_bar_lines(self):
        beats = drifting_beats()
        m = warp.time_map(beats, np.ones(beats.size, bool), 2, int(beats[-1]), RATE, mode="bars")
        self.assertTrue(np.allclose(m.source, beats[2::4]))

    def test_every_beat_pins_every_found_beat(self):
        beats = drifting_beats()
        found = np.ones(beats.size, bool)
        found[40:48] = False
        m = warp.time_map(beats, found, 0, int(beats[-1]), RATE, mode="beats")
        self.assertEqual(m.source.size, int(found.sum()))

    def test_a_beat_carried_on_is_not_pinned(self):
        beats = drifting_beats()
        found = np.ones(beats.size, bool)
        found[80] = False                       # bar 20's line
        m = warp.time_map(beats, found, 0, int(beats[-1]), RATE, mode="bars")
        self.assertNotIn(beats[80], m.source)
        self.assertEqual(m.source.size, beats[::4].size - 1)
        for mode in ("feel", "beats"):
            m = warp.time_map(beats, found, 0, int(beats[-1]), RATE, mode=mode)
            self.assertNotIn(beats[80], m.source)

    def test_a_wrong_beat_is_dropped_not_obeyed(self):
        beats = drifting_beats()
        # One bar 20% slower (a held-back fill): too far to pull in, so its
        # bar lines are not pinned and nothing is stretched past the limit.
        held = beats.copy()
        held[81:] += np.cumsum(np.r_[np.diff(beats)[80:84] * 0.2,
                                     np.zeros(beats.size - 85)])[:beats.size - 81]
        m = warp.time_map(held, np.ones(beats.size, bool), 0, int(held[-1]), RATE, mode="bars")
        self.assertGreaterEqual(m.dropped, 1)
        self.assertNotIn(held[84], m.source)
        self.assertLessEqual(m.worst_stretch(), warp.MAX_STRETCH)
        # 200 ms off, close to the next beat: an extra, and the RIGHT one of
        # the two is kept -- the next beat, which is where a beat should be.
        wrong = beats.copy()
        wrong[80] += 0.2 * RATE
        for mode in warp.MODES:
            with self.subTest(mode=mode):
                m = warp.time_map(wrong, np.ones(beats.size, bool), 0, int(beats[-1]), RATE, mode=mode)
                self.assertNotIn(wrong[80], m.source)
                self.assertLessEqual(m.worst_stretch(), warp.MAX_STRETCH_BEAT)
        numbers = warp.beat_numbers(wrong)
        self.assertTrue(np.isnan(numbers[80]))
        self.assertEqual(numbers[81], 81)

    def test_the_map_is_monotonic_and_reaches_both_ends(self):
        beats = drifting_beats()
        n = int(beats[-1] + 3 * RATE)
        m = warp.time_map(beats, np.ones(beats.size, bool), 0, n, RATE, mode="bars")
        at = np.linspace(0, n, 1000)
        self.assertTrue(np.all(np.diff(m(at)) > 0))
        self.assertEqual(m(np.array([0.0]))[0], 0.0)
        self.assertEqual(m(np.array([float(n)]))[0], m.length_out)
        # Before the first anchor and after the last, its own speed.
        self.assertAlmostEqual(m(np.array([beats[0] / 2]))[0], beats[0] / 2)

    def test_feel_keeps_each_beats_push_and_takes_the_drift(self):
        rng = np.random.default_rng(3)
        beats = drifting_beats()
        pushed = rng.choice([-1, 1], beats.size) * rng.uniform(5, 20, beats.size)
        played = beats + pushed / 1000 * RATE
        m = warp.time_map(played, np.ones(beats.size, bool), 0, int(played[-1]), RATE)
        self.assertEqual(m.dropped, 0)
        i = np.arange(beats.size)[np.isin(played, m.source)]
        less_push = m.target - pushed[i] / 1000 * RATE
        line = np.polyval(np.polyfit(i, less_push, 1), i)
        # Less the push put in, the anchors sit on one straight line (to the
        # few ms the push read against its neighbours differs from the true
        # one) -- the drift, 100 ms and more in the beats as played, is gone.
        self.assertLess(np.median(np.abs(less_push - line)) / RATE * 1000, 3.5)
        before = played[i] - np.polyval(np.polyfit(i, played[i], 1), i)
        self.assertGreater(np.median(np.abs(before)) / RATE * 1000, 40.0)
        # And the push is what is left on top of that line.
        self.assertGreater(np.corrcoef(m.target - line, pushed[i])[0, 1], 0.9)

    def test_an_off_beat_taken_for_a_beat_does_not_shift_the_rest(self):
        # Disco Inferno: the follower took an off-beat hit as a beat, so the
        # beats after it were counted one too many and landed a beat late.
        beats = drifting_beats()
        true_index = np.arange(beats.size)
        extra = (beats[100] + beats[101]) / 2
        with_extra = np.insert(beats, 101, extra)
        found = np.ones(with_extra.size, bool)
        for mode in warp.MODES:
            with self.subTest(mode=mode):
                m = warp.time_map(with_extra, found, 0, int(beats[-1] + RATE), RATE, mode=mode)
                self.assertNotIn(extra, m.source)
                # Every pinned beat sits on one even grid by its TRUE number.
                k = true_index[np.isin(beats, m.source)]
                line = np.polyval(np.polyfit(k, m.target, 1), k)
                limit = 25.0 if mode == "feel" else 1.0   # `feel` keeps a push
                self.assertLess(np.max(np.abs(m.target - line)) / RATE * 1000, limit)

    def test_a_skipped_beat_keeps_its_number(self):
        beats = drifting_beats()
        numbers = warp.beat_numbers(np.delete(beats, 50))
        self.assertEqual(numbers[49], 49)
        self.assertEqual(numbers[50], 51)
        with_extra = np.insert(beats, 51, (beats[50] + beats[51]) / 2)
        numbers = warp.beat_numbers(with_extra)
        self.assertTrue(np.isnan(numbers[51]))
        self.assertEqual(numbers[52], 51)

    def test_a_push_too_big_to_be_feel_is_not_pinned(self):
        beats = drifting_beats()
        beats[81] += 0.12 * RATE
        m = warp.time_map(beats, np.ones(beats.size, bool), 0, int(beats[-1]), RATE)
        self.assertNotIn(beats[81], m.source)


    def test_many_extras_leave_every_beat_its_neighbours(self):
        # Disco Inferno's 12": the push was read against neighbours chosen
        # by place in the list, not by number. After a dozen extras the two
        # had parted by more than the window and 1119 of 1128 beats were
        # left unpinned, the song not warped at all.
        beats = drifting_beats()
        extras = np.arange(10, 150, 10)
        played = np.insert(beats, extras + 1, (beats[extras] + beats[extras + 1]) / 2)
        m = warp.time_map(played, np.ones(played.size, bool), 0,
                          int(beats[-1] + RATE), RATE)
        # The extras change nothing: the same map as without them.
        clean = warp.time_map(beats, np.ones(beats.size, bool), 0,
                              int(beats[-1] + RATE), RATE)
        np.testing.assert_array_equal(m.source, clean.source)
        np.testing.assert_allclose(m.target, clean.target, atol=1e-6)

    def test_the_grid_starts_where_the_first_beat_was_played_less_its_push(self):
        # The steady line starts on the drummer's trend, so the first beat,
        # like the rest, lands on the line plus its own push -- where it was
        # played, not moved by its push a second time -- and `grid_start`
        # is that line's first beat, where a beatgrid tag starts.
        rng = np.random.default_rng(3)
        trend = drifting_beats()
        push = rng.choice([-1, 1], trend.size) * rng.uniform(5, 20, trend.size) / 1000 * RATE
        beats = trend + push
        m = warp.time_map(beats, np.ones(beats.size, bool), 0, int(beats[-1] + RATE), RATE)
        self.assertEqual(m.source.size, beats.size)
        self.assertAlmostEqual(m.target[0], m.source[0], delta=1.0)
        self.assertNotAlmostEqual(m.grid_start, m.target[0], delta=1.0)
        # Each beat sits off the line by its own push. Measured: 2.3 ms
        # median, 6.4 at the 95th percentile; the worst, 21 ms, is beat 0,
        # whose push is read from neighbours on one side only.
        period = 60.0 * RATE / m.bpm
        off = m.target - m.grid_start
        off = off - period * np.round(off / period)
        err = np.abs(off - push) / RATE * 1000
        self.assertLess(float(np.median(err)), 4.0)
        self.assertLess(float(np.percentile(err, 95)), 10.0)



class TestTheKick(unittest.TestCase):
    """`drop_off_beats` and `kick_drift_ms`."""

    def test_a_run_on_the_off_beat_is_not_pinned(self):
        # Native New Yorker at 1:20: an extra half a beat after the last
        # beat, then the follower stays on the off-beat (the open hat).
        beats = drifting_beats()
        kicks = beats.copy()
        period = float(np.median(np.diff(beats)))
        followed = beats.copy()
        followed[60:90] = (beats[60:90] + beats[61:91]) / 2
        followed = np.insert(followed, 60, beats[60])   # the beat before it
        found = np.ones(followed.size, bool)
        kept, kept_found, _, dropped = warp.drop_off_beats(followed, found, kicks, period, RATE)
        self.assertGreaterEqual(dropped, 28)
        number = warp.beat_numbers(kept)
        real = np.isfinite(number)
        # Every beat left is on a kick, numbered as that kick is.
        self.assertTrue(np.all(np.isin(kept[real], kicks)))
        k = np.searchsorted(kicks, kept[real])
        self.assertTrue(np.all(np.diff(number[real]) == np.diff(k)))
        m = warp.time_map(kept, kept_found, 0, int(beats[-1] + RATE), RATE, mode="beats")
        i = np.searchsorted(kicks, m.source)
        line = np.polyval(np.polyfit(i, m.target, 1), i)
        self.assertLess(np.max(np.abs(m.target - line)) / RATE * 1000, 1.0)
        # Left in, the run is pinned half a beat out.
        m = warp.time_map(followed, found, 0, int(beats[-1] + RATE), RATE, mode="beats")
        self.assertLess(np.isin(m.source, kicks).mean(), 0.9)

    def test_beats_on_the_kick_are_left_alone(self):
        beats = drifting_beats()
        period = float(np.median(np.diff(beats)))
        found = np.ones(beats.size, bool)
        # Four on the floor with a syncopated kick on the "and" now and
        # then, and a breakdown with no kick at all. And one kick missed on
        # the beat right after a syncopated one: that beat alone has a kick
        # half a beat off and none on it; the beats either side say it is
        # on the beat.
        missed = np.concatenate([np.arange(100, 120), [41]])
        kicks = np.sort(np.concatenate([np.delete(beats, missed),
                                        (beats[5:90:7] + beats[6:91:7]) / 2]))
        self.assertIn((beats[40] + beats[41]) / 2, kicks)
        kept, _, phase, dropped = warp.drop_off_beats(beats, found, kicks, period, RATE, 8)
        self.assertEqual(dropped, 0)
        self.assertEqual(phase, 8)
        np.testing.assert_array_equal(kept, beats)
        kept, _, _, dropped = warp.drop_off_beats(beats, found, np.array([]), period, RATE)
        self.assertEqual(dropped, 0)

    def test_a_good_beat_taken_out_costs_only_its_pin(self):
        # Nine beats whose kicks fell on the "and" (four on the floor does
        # not play them, but a fill might): the beats there, though right,
        # are taken out. What is left is still numbered right, and the
        # downbeat index follows the beats taken out before it.
        beats = drifting_beats()
        period = float(np.median(np.diff(beats)))
        around = np.arange(46, 55)
        kicks = np.sort(np.concatenate([np.delete(beats, around),
                                        (beats[around] + beats[around + 1]) / 2]))
        kept, _, phase, dropped = warp.drop_off_beats(
            beats, np.ones(beats.size, bool), kicks, period, RATE, 60)
        self.assertGreater(dropped, 4)
        self.assertTrue(np.all(np.isin(kept, beats)))
        number = warp.beat_numbers(kept)
        np.testing.assert_array_equal(number, np.searchsorted(beats, kept))
        self.assertEqual(kept[phase], beats[60])

    def test_a_beat_half_a_beat_off_after_a_skip_is_not_numbered(self):
        # A beat the follower skipped, then an off-beat hit: 1.5 beats on.
        # Rounded, it is beat 1 or 2 -- and every beat after it with it.
        beats = drifting_beats()
        # The beat after it skipped too, so nothing near corrects it.
        followed = np.concatenate([beats[:49], [(beats[49] + beats[50]) / 2], beats[51:]])
        number = warp.beat_numbers(followed)
        self.assertTrue(np.isnan(number[49]))
        np.testing.assert_array_equal(number[:49], np.arange(49))
        np.testing.assert_array_equal(number[50:], np.arange(51, beats.size))

    def test_kick_drift_reads_a_drummer_and_a_steady_copy(self):
        beats = drifting_beats()          # 4% faster by the end
        n = int(beats[-1] + RATE)
        steady = beats[0] + np.arange(beats.size) * float(np.mean(np.diff(beats)))
        # The drifting kicks: tens of ms off any one tempo.
        bpm = 60.0 * RATE / float(np.mean(np.diff(beats)))
        drifting = warp.kick_drift_ms(beats, RATE, n, bpm, steady=False)
        self.assertGreater(drifting["median"], 20.0)
        # A steady copy, read at its own tempo: nothing.
        flat = warp.kick_drift_ms(steady, RATE, n, bpm, steady=True)
        self.assertLess(flat["median"], 0.5)
        # Steady, but not at the tempo it should be: read as steady=True,
        # it is off; as steady=False (the original), the straight line
        # through it takes the wrong average tempo out.
        slow = 60.0 * RATE / (float(np.mean(np.diff(beats))) * 1.01)
        self.assertGreater(warp.kick_drift_ms(steady, RATE, n, slow, steady=True)["median"], 20.0)
        self.assertLess(warp.kick_drift_ms(steady, RATE, n, slow, steady=False)["median"], 0.5)


class TestTheStretch(unittest.TestCase):
    """Both engines: Signalsmith (what can ship) and Rubber Band (the
    reference it was measured against)."""

    def engines(self):
        return [e for e in warp.ENGINES if warp.have_engine(e)]

    def test_clicks_land_where_the_map_says(self):
        # Clicks every half second, the middle two seconds stretched 10%:
        # each click must come out where the map sends it.
        x = np.zeros((4 * RATE, 2), np.float32)
        x[RATE::RATE // 2] = 0.8
        m = warp.TimeMap(source=np.array([1.0, 3.0]) * RATE,
                         target=np.array([1.0, 3.2]) * RATE, length_in=4 * RATE,
                         length_out=int(4.2 * RATE), bpm=120.0,
                         anchors_offered=2, dropped=0)
        expected = m(np.arange(RATE, 4 * RATE, RATE // 2).astype(float))
        for engine in self.engines():
            with self.subTest(engine=engine):
                y = warp.stretch(x, RATE, m, engine)
                self.assertEqual(y.shape, (m.length_out, 2))
                env = np.abs(y[:, 0])
                at = [int(np.argmax(env[int(e) - RATE // 8:int(e) + RATE // 8])) + int(e) - RATE // 8
                      for e in expected]
                err = (np.array(at) - expected) / RATE * 1000
                # Measured: Signalsmith within 0.5 ms, Rubber Band 1.5.
                self.assertLess(np.max(np.abs(err)), 3.0, err)

    def test_a_record_with_overs_keeps_its_level(self):
        # Rubber Band's own default turns the whole file down when its output
        # would clip; Sweet Caroline came back 2.7 dB quieter for it. White
        # noise loses 0.31 dB to R3 with no overs at all (its own handling of
        # noise; an 8 s stretch of Sweet Caroline loses 0.09), so what is
        # asserted is that overs cost nothing beyond that.
        rng = np.random.default_rng(5)
        quiet = (rng.standard_normal((8 * RATE, 2)) * 0.1).astype(np.float32)
        hot = quiet * 3.5
        hot[RATE::RATE // 2] = 1.2               # overs, as an MP3 decodes with
        n = hot.shape[0]
        m = warp.TimeMap(source=np.array([2.0, 6.0]) * RATE,
                         target=np.array([2.0, 6.2]) * RATE, length_in=n,
                         length_out=int(n + 0.2 * RATE), bpm=120.0,
                         anchors_offered=2, dropped=0)
        db = lambda a: 20 * np.log10(np.sqrt(np.mean(np.square(a, dtype=np.float64))))
        for engine in self.engines():
            with self.subTest(engine=engine):
                loss_quiet = db(warp.stretch(quiet, RATE, m, engine)) - db(quiet)
                loss_hot = db(warp.stretch(hot, RATE, m, engine)) - db(hot)
                self.assertLess(abs(loss_quiet), 0.5)
                # Measured: with the headroom the two losses are the same to
                # 0.001 dB; without it Rubber Band's writer clips 0.027 dB off
                # (and without --ignore-clipping too, 2.8 dB).
                self.assertAlmostEqual(loss_hot, loss_quiet, delta=0.01)


class TestADriftingDrummerWarped(unittest.TestCase):
    """The chain on the drift tool's synthetic drummer, with Signalsmith."""

    ENGINE = "signalsmith"

    @classmethod
    def setUpClass(cls):
        x, parts, cls.truth = drummer()
        cls.x = x
        cls.parts = through_the_cache(x, parts)
        if not warp.have_engine(cls.ENGINE):
            raise unittest.SkipTest(f"{cls.ENGINE} not available")
        e = cls.ENGINE
        cls.feel = wb.warp_track(x, cls.parts, 120.0, engine=e)
        cls.bars = wb.warp_track(x, cls.parts, 120.0, mode="bars", engine=e)
        cls.beats = wb.warp_track(x, cls.parts, 120.0, mode="beats", engine=e)

    def test_it_warped(self):
        for r in (self.feel, self.bars, self.beats):
            self.assertNotIn("failed", r)
            self.assertIn("after_bars", r, r.get("after", {}).get("failed"))

    def test_the_drift_is_gone_from_the_bar_lines(self):
        for r in (self.bars, self.beats):
            before, after = r["before_bars"], r["after_bars"]
            # 4% over the song leaves bar lines tens of ms off one tempo.
            self.assertGreater(before["median"], 20.0)
            self.assertLess(after["median"], 5.0)
            self.assertLess(after["p90"], 12.0)
        # `feel` leaves each bar line its own push (5-20 ms, median 12.5)
        # and nothing more: the drift on top of it, 90 ms, is gone.
        before, after = self.feel["before_bars"], self.feel["after_bars"]
        self.assertGreater(before["median"], 60.0)
        self.assertLess(after["median"], 16.0)
        self.assertLess(after["p90"], 25.0)

    def test_the_tempo_spread_collapses(self):
        for r in (self.feel, self.bars, self.beats):
            self.assertGreater(r["before"]["spread_pct"], 2.5)
            self.assertLess(r["after"]["spread_pct"], 1.0)

    def test_feel_keeps_the_push_and_beats_takes_it(self):
        # The 5-20 ms push and pull, read against each beat's neighbours as
        # the drift tool reads it: `feel` keeps it, `beats` takes it out.
        before = self.feel["before"]["push_pull_median_ms"]
        kept = self.feel["after"]["push_pull_median_ms"]
        gone = self.beats["after"]["push_pull_median_ms"]
        self.assertGreater(before, 8.0)
        self.assertLess(abs(kept - before) / before, 0.25)
        self.assertLess(gone, before / 3)
        feel = self.feel["after_beats"]["median"]
        straight = self.beats["after_beats"]["median"]
        self.assertGreater(feel, 5.0)
        self.assertLess(straight, 4.0)
        # A drummer's push and pull is not a wrong beat: none dropped, so
        # none left where the drummer put it.
        self.assertEqual(self.beats["map"].dropped, 0)
        self.assertLess(self.beats["after_beats"]["max"], 10.0)

    def test_the_kicks_are_steady_after(self):
        # The check that does not lean on the follower: the kicks on the
        # warped drums against one steady tempo.
        for r in (self.feel, self.beats):
            before, after = r["before_kicks"], r["after_kicks"]
            self.assertGreater(before["median"], 20.0)
            self.assertLess(after["median"], 8.0)

    def test_the_length_and_level_are_kept(self):
        m, y = self.feel["map"], self.feel["audio"]
        self.assertEqual(y.shape[0], m.length_out)
        self.assertLess(abs(m.length_out - m.length_in) / m.length_in, 0.01)
        rms = lambda a: float(np.sqrt(np.mean(np.square(a, dtype=np.float64))))
        self.assertAlmostEqual(20 * np.log10(rms(y) / rms(self.x)), 0.0, delta=0.5)

    def test_the_beats_are_where_the_map_says(self):
        # The beats as played, sent through the map, against the beats found
        # on the warped drums: Rubber Band honoured the map.
        m, after = self.feel["map"], self.feel["after"]
        expected = m(self.truth["played"])
        at = after["beats"][after["found"]]
        err = np.abs(at[:, None] - expected[None, :]).min(axis=1) / RATE * 1000
        self.assertLess(float(np.median(err)), 3.0)


class TestADriftingDrummerWarpedByRubberBand(TestADriftingDrummerWarped):
    """The same, with Rubber Band, the reference."""

    ENGINE = "rubberband"


if __name__ == "__main__":
    unittest.main()
