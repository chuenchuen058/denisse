"""scripts/smoke_pet_chat.py: scaling maths, verdict and summary. No Tk window is opened
(main() is not run); importing the script only needs the tray module to import.

    python tests/test_smoke_pet_chat.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import smoke_pet_chat as sm  # noqa: E402


class ScalingTests(unittest.TestCase):
    def test_scale_one(self):
        self.assertAlmostEqual(sm.tk_scaling(1), 96 / 72)

    def test_scales_monotonic(self):
        vals = [sm.tk_scaling(s) for s in sm.SCALES]
        self.assertEqual(vals, sorted(vals))
        self.assertEqual(sm.SCALES[0], 1)


class ExitCodeTests(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(sm.exit_code([], ["c"] * sm.MIN_CHECKS), 0)

    def test_errors_fail(self):
        self.assertEqual(sm.exit_code(["boom"], ["c"] * sm.MIN_CHECKS), 1)

    def test_too_few_checks_fail(self):
        self.assertEqual(sm.exit_code([], ["c"] * (sm.MIN_CHECKS - 1)), 1)
        self.assertEqual(sm.exit_code([], ["c"], minimum=1), 0)


class SummaryTests(unittest.TestCase):
    def test_summary(self):
        self.assertEqual(sm.summary_line(["a", "b"], []), "2 Tk checks passed; callback errors: []")


if __name__ == "__main__":
    unittest.main()
