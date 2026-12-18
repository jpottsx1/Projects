"""loudnesslab/steady.py, and `subbass --steady`: the tempo steadied as the
first stage of a processing run.

On the drift tool's synthetic drummer (tests/test_measure_drift.py), with
its TRUE stems in the cache, so what is tested is the stage and not Demucs:
a drummer who drifts 4% is warped, a machine-steady one is not, the warped
track gets its own cached drum part, and through the whole command a
warped MP3's cues land on the steady grid it is given.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from loudnesslab import decode, retime, stems, steady, warp  # noqa: E402
import measure_drift as md  # noqa: E402
from tests.test_measure_drift import drummer  # noqa: E402

RATE = md.RATE


def cached(cache: Path, x, parts) -> None:
    stems.store_kick_source(cache, x, RATE, parts["drums"],
                            [parts["vocals"], parts["other"]], bass=parts["bass"])


class TestTheStage(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not warp.have_engine(warp.DEFAULT_ENGINE):
            raise unittest.SkipTest("no stretcher")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cache = Path(cls.tmp.name)
        cls.x, parts, cls.truth = drummer()
        cached(cls.cache, cls.x, parts)
        cls.loose = steady.apply(cls.x, cls.cache, 120.0)
        cls.machine_x, machine_parts, _ = drummer(drift=0.0, push_ms=(0.0, 0.0), seed=2)
        cached(cls.cache, cls.machine_x, machine_parts)
        cls.machine = steady.apply(cls.machine_x, cls.cache, 120.0)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_a_drifting_drummer_is_warped_and_holds(self):
        r = self.loose
        self.assertTrue(r["warped"], r.get("reason"))
        self.assertGreater(r["before_ms"], steady.STEADY_MIN_MS)
        self.assertLess(r["after_ms"], steady.KEPT_MAX_MS)
        self.assertLess(r["after_ms"], r["before_ms"] * steady.KEPT_SHARE)
        self.assertEqual(r["audio"].shape[0], r["map"].length_out)

    def test_a_machine_steady_track_is_left_alone(self):
        r = self.machine
        self.assertFalse(r["warped"])
        self.assertIn("already steady", r["reason"])
        self.assertNotIn("audio", r)

    def test_the_warped_track_has_its_own_drum_part(self):
        y, tmap = self.loose["audio"], self.loose["map"]
        self.assertTrue(stems.has_kick_source(self.cache, y))
        parts = stems.load_report_parts(self.cache, y, RATE)
        self.assertIsNotNone(parts)
        self.assertEqual(parts["drums"].shape[0], y.shape[0])
        # Its kicks are where the map put the original's.
        kicks = np.sort(md.onsets_of(y, parts["drums"], RATE)["kick"]).astype(float)
        expected = tmap(self.truth["played"])   # samples
        near = np.abs(kicks[:, None] - expected[None, :]).min(axis=1) / RATE * 1000
        self.assertLess(float(np.median(near)), 6.0)
        # And the stages after the warp find kicks on it exactly as they
        # would on the warped mix's own separation.
        source = stems.load_kick_source(self.cache, y, RATE)
        self.assertEqual(source.shape[0], y.shape[0])

    def test_a_warp_that_does_not_hold_is_not_kept(self):
        # Turn the bar down to nothing: the same track, now "not held".
        kept = (steady.KEPT_MAX_MS, steady.KEPT_SHARE)
        try:
            steady.KEPT_MAX_MS = 0.1
            r = steady.apply(self.x, self.cache, 120.0)
        finally:
            steady.KEPT_MAX_MS, steady.KEPT_SHARE = kept
        self.assertFalse(r["warped"])
        self.assertIn("did not hold", r["reason"])


def mik(doc: dict) -> bytes:
    return base64.b64encode(json.dumps(doc).encode()) + b"\n"


def syncsafe(n: int) -> bytes:
    return bytes(((n >> s) & 0x7F) for s in (21, 14, 7, 0))


def id3(frames: list[tuple[bytes, bytes]]) -> bytes:
    body = b"".join(fid + syncsafe(len(b)) + b"\0\0" + b for fid, b in frames) + b"\0" * 32
    return b"ID3\x04\x00\x00" + syncsafe(len(body)) + body


def geob(description: str, obj: bytes) -> tuple[bytes, bytes]:
    return b"GEOB", b"\0application/octet-stream\0\0" + description.encode() + b"\0" + obj


class TestTheCommand(unittest.TestCase):
    """`subbass --steady` on an MP3 with Mixed In Key cues and grid."""

    CUE_BEATS = (16, 60, 120)
    RUN = ["--no-compare"]

    @classmethod
    def setUpClass(cls):
        if not warp.have_engine(warp.DEFAULT_ENGINE) or "demucs" not in stems.available():
            raise unittest.SkipTest("no stretcher or no Demucs")
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "in").mkdir()
        x, parts, truth = drummer()
        mp3 = root / "in" / "Drifting Drummer.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "2",
                        "-i", "-", "-c:a", "libmp3lame", "-b:a", "320k", "-write_xing", "1",
                        str(mp3)], input=x.astype("<f4").tobytes(), check=True)
        cls.cue_s = [float(truth["played"][k]) / RATE for k in cls.CUE_BEATS]
        tag = id3([(b"TIT2", b"\0Drifting Drummer"), (b"TBPM", b"\0120"),
                   geob("CuePoints", mik({"algorithm": 14, "cues": [
                       {"name": f"Energy {i}", "time": t * 1000} for i, t in enumerate(cls.cue_s)]})),
                   geob("BeatGrid", mik({"source": "mixedinkey", "tempo": 122.0,
                                         "algorithm": 12, "beats": list(truth["played"][:8] / RATE)}))])
        mp3.write_bytes(tag + mp3.read_bytes())
        # The stems filed under the MP3 as the run decodes it: the encoder's
        # few ms of delay are nothing to the warp.
        decoded = decode.decode(mp3)
        n = decoded.shape[0]
        fit = {k: np.pad(v, ((0, max(0, n - v.shape[0])), (0, 0)))[:n] for k, v in parts.items()}
        cache = root / "cache"
        cached(cache, decoded, fit)
        cli = [str(ROOT / "loudness-lab")]
        subprocess.run(cli + ["analyze", str(root / "in"), "--db", str(root / "run.db")],
                       check=True, capture_output=True, cwd=ROOT)
        run = subprocess.run(cli + ["subbass", str(root / "in"), "--db", str(root / "run.db"),
                                    "--out", str(root / "out"), "--steady", "--amount", "0",
                                    *cls.RUN, "--format", "mp3", "--stem-cache", str(cache),
                                    "--jobs", "1"], capture_output=True, text=True, cwd=ROOT)
        if run.returncode != 0:
            raise AssertionError(run.stdout[-2000:] + run.stderr[-2000:])
        manifest = json.loads((root / "out" / "manifest.json").read_text())
        tracks = manifest["tracks"] if isinstance(manifest, dict) else manifest
        cls.track = tracks[0]
        cls.out = Path(cls.track["variants"][-1]["path"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def frames(self) -> dict:
        _, frames = decode._id3_frames(self.out)
        return {(decode._geob(b)[0] if f == b"GEOB" else f.decode()): b for f, b in frames}

    def test_it_was_warped(self):
        s = self.track["steady"]
        self.assertTrue(s["warped"], s.get("reason"))
        self.assertLess(s["after_ms"], steady.KEPT_MAX_MS)

    def test_the_cues_land_on_the_steady_grid(self):
        s, f = self.track["steady"], self.frames()
        cues = json.loads(retime._b64decode(decode._geob(f["CuePoints"])[1]))["cues"]
        period = 60.0 / s["bpm"]
        for cue in cues:
            t = cue["time"] / 1000.0
            beats = (t - s["first_beat_s"]) / period
            # On a beat of the steady grid, to within the feel kept (each
            # beat's own 5-20 ms) and the encoder's delay.
            self.assertLess(abs(beats - round(beats)) * period * 1000, 30.0, cue)
        # And they moved: the original drifts 4%, so the last cue is far
        # from where it was.
        self.assertGreater(abs(cues[-1]["time"] / 1000.0 - self.cue_s[-1]), 0.05)

    def test_the_grid_and_tempo_tags_are_the_steady_tempo(self):
        s, f = self.track["steady"], self.frames()
        grid = json.loads(retime._b64decode(decode._geob(f["BeatGrid"])[1]))
        self.assertAlmostEqual(grid["tempo"], s["bpm"], places=2)
        gaps = np.diff(grid["beats"])
        self.assertLess(float(np.ptp(gaps)), 1e-6)
        self.assertEqual(f["TBPM"], b"\0" + f"{s['bpm']:.2f}".encode())
        self.assertEqual(f["TIT2"], b"\0Drifting Drummer")

    def test_the_file_is_the_warped_track(self):
        written = decode.decode(self.out)
        seconds = written.shape[0] / RATE
        self.assertAlmostEqual(seconds, self.track["variants"][-1]["seconds"], delta=0.06)
        # Its kicks, read off the mix itself, sit on one steady tempo. The
        # unwarped track reads 85 ms off it this way.
        kicks = np.sort(md.onsets_of(written, written, RATE)["kick"]).astype(float)
        drift = warp.kick_drift_ms(kicks, RATE, written.shape[0], self.track["steady"]["bpm"],
                                   steady=True)
        self.assertLess(drift["median"], steady.KEPT_MAX_MS)


class TestThePair(TestTheCommand):
    """The same, as an A/B pair (de-clipping on, so there is something to
    compare): both sides are cut from the steadied track. The A side's
    name once broke every pair -- a Path added to a string."""

    RUN = ["--declip"]

    def test_both_sides_are_steadied_and_line_up(self):
        kinds = [v["kind"] for v in self.track["variants"]]
        self.assertEqual(kinds, ["original", "processed"])
        a, b = self.track["variants"]
        self.assertIn("A original steadied", Path(a["path"]).name)
        self.assertEqual(a["label"], "original, steadied")
        self.assertAlmostEqual(a["seconds"], b["seconds"], delta=1e-6)
        # A's tags were moved too.
        _, frames = decode._id3_frames(Path(a["path"]))
        tbpm = dict((f.decode(), x) for f, x in frames if f == b"TBPM")
        self.assertEqual(tbpm["TBPM"], b"\0" + f"{self.track['steady']['bpm']:.2f}".encode())


if __name__ == "__main__":
    unittest.main()
