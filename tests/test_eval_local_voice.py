"""scripts/eval_local_voice.py: the pure helpers (word error rate, synthetic user stream,
chunk RMS, stats). No audio device, model or network is touched.

    python tests/test_eval_local_voice.py
"""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_local_voice as ev  # noqa: E402


class WerTests(unittest.TestCase):
    def test_words_normalises(self):
        self.assertEqual(ev.words("Hello, World! well-known"), ["hello", "world", "well", "known"])
        self.assertEqual(ev.words(""), [])

    def test_identical_is_zero(self):
        self.assertEqual(ev.wer("Set a timer.", "set a TIMER"), 0.0)

    def test_substitution_insertion_deletion(self):
        self.assertAlmostEqual(ev.wer("a b c d", "a x c d"), 0.25)
        self.assertAlmostEqual(ev.wer("a b c d", "a b c d e"), 0.25)
        self.assertAlmostEqual(ev.wer("a b c d", "a b d"), 0.25)

    def test_empty_hypothesis_and_empty_reference(self):
        self.assertEqual(ev.wer("a b", ""), 1.0)
        self.assertEqual(ev.wer("", ""), 0.0)
        self.assertEqual(ev.wer("", "x y"), 2.0)  # divisor floors at one word


class StreamTests(unittest.TestCase):
    def test_chunk_rms(self):
        self.assertEqual(ev._chunk_rms(np.zeros(10, np.int16)), 0.0)
        self.assertAlmostEqual(ev._chunk_rms(np.full(10, 100, np.int16)), 100.0)

    def test_user_stream_layout_and_true_end(self):
        speech = np.zeros(16000, np.int16)
        speech[2000:8000] = 1000
        rng = np.random.default_rng(0)
        sig, end = ev._user_stream(speech.tobytes(), rng, lead_s=0.5, tail_s=1.0, noise_rms=0.0)
        self.assertEqual(sig.dtype, np.int16)
        self.assertEqual(len(sig), 8000 + 16000 + 16000)
        self.assertAlmostEqual(end, (8000 + 7999) / 16000)

    def test_user_stream_is_seeded_and_clipped(self):
        loud = np.full(1000, 32767, np.int16).tobytes()
        a, _ = ev._user_stream(loud, np.random.default_rng(1))
        b, _ = ev._user_stream(loud, np.random.default_rng(1))
        self.assertTrue(np.array_equal(a, b))
        self.assertLessEqual(int(a.max()), 32767)

    def test_user_stream_silent_clip_ends_at_clip_end(self):
        sig, end = ev._user_stream(np.zeros(1600, np.int16).tobytes(), np.random.default_rng(0),
                                   lead_s=0.1, tail_s=0.1, noise_rms=0.0)
        self.assertAlmostEqual(end, (1600 + 1600) / 16000)


class StatsTests(unittest.TestCase):
    def test_stats(self):
        s = ev._stats([1.0, 2.0, 3.0])
        self.assertEqual(s, {"p50": 2.0, "p95": 2.9, "mean": 2.0})

    def test_fixtures_are_consistent(self):
        self.assertEqual(len(ev.SENTENCES), len(ev.REPLIES))
        self.assertEqual(list(ev.THRESHOLDS), sorted(ev.THRESHOLDS, reverse=True))


if __name__ == "__main__":
    unittest.main()
