"""scripts/smoke_pet_chat.py: scaling maths, verdict, summary, the pure helpers and main()'s wiring (PetChatSmoke stubbed). No Tk window is opened
(main() is not run); importing the script only needs the tray module to import.

    python tests/test_smoke_pet_chat.py
"""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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


class FakeCanvas:
    def __init__(self, items):
        self.items = items

    def find_all(self):
        return range(len(self.items))

    def type(self, i):
        return self.items[i][0]

    def itemcget(self, i, _opt):
        return self.items[i][1]


class HelperTests(unittest.TestCase):
    def test_canvas_texts_keeps_only_text_items(self):
        canvas = FakeCanvas([("text", "a"), ("rectangle", "x"), ("text", "b")])
        self.assertEqual(sm.canvas_texts(canvas), ["a", "b"])

    def test_widgets_walks_the_tree(self):
        leaf = Mock(winfo_children=Mock(return_value=[]))
        mid = Mock(winfo_children=Mock(return_value=[leaf]))
        root = Mock(winfo_children=Mock(return_value=[mid]))
        self.assertEqual(sm.widgets(root), [root, mid, leaf])

    def test_orb_positions_three_corners_inside_area(self):
        area = (0, 0, 1000, 800)
        pts = list(sm.orb_positions(area, 100))
        self.assertEqual(len(pts), 3)
        for x, y in pts:
            self.assertTrue(area[0] <= x <= area[2] - 100 and area[1] <= y <= area[3] - 100)


class RecorderTests(unittest.TestCase):
    def make(self):
        smoke = sm.PetChatSmoke.__new__(sm.PetChatSmoke)
        smoke.checks, smoke.errors, smoke.root = [], [], Mock()
        return smoke

    def test_check_records_passes_and_raises_on_failure(self):
        smoke = self.make()
        smoke.check(True, "ok")
        self.assertEqual(smoke.checks, ["ok"])
        with self.assertRaises(AssertionError):
            smoke.check(False, "bad")
        self.assertEqual(smoke.checks, ["ok"])

    def test_callback_error_records_and_quits(self):
        smoke = self.make()
        smoke.callback_error(ValueError, ValueError("boom"), None)
        self.assertEqual(smoke.errors, ["boom"])
        smoke.root.quit.assert_called_once()

    def test_guarded_start_turns_exception_into_error(self):
        smoke = self.make()
        smoke.next_scale = Mock(side_effect=RuntimeError("no display"))
        smoke.guarded_start()
        self.assertEqual(smoke.errors, ["no display"])
        smoke.root.quit.assert_called_once()


class MainTests(unittest.TestCase):
    def run_main(self, checks, errors):
        fake = Mock(checks=checks, errors=errors)
        out = io.StringIO()
        with patch.object(sm.tk, "Tk"), patch.object(sm, "PetChatSmoke", return_value=fake),                 contextlib.redirect_stdout(out):
            code = sm.main()
        fake.run.assert_called_once()
        return code, out.getvalue().strip()

    def test_pass_prints_summary_and_returns_zero(self):
        checks = ["c"] * sm.MIN_CHECKS
        code, out = self.run_main(checks, [])
        self.assertEqual((code, out), (0, sm.summary_line(checks, [])))

    def test_errors_return_one(self):
        code, out = self.run_main(["c"] * sm.MIN_CHECKS, ["boom"])
        self.assertEqual(code, 1)
        self.assertIn("['boom']", out)


if __name__ == "__main__":
    unittest.main()
