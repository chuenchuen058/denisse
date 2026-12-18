"""scripts/eval_dialogue_reliability.py: argument parsing, fixtures, grading and summary.
No model, Ollama or network call is made (main() is not run).

    python tests/test_eval_dialogue_reliability.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_dialogue_reliability as ev  # noqa: E402


PATH = "C:\\T\\a.pdf"


class ArgsTests(unittest.TestCase):
    def test_defaults(self):
        a = ev.parse_args([])
        self.assertEqual(a.rounds, 1)
        self.assertIsNone(a.out)

    def test_overrides(self):
        a = ev.parse_args(["--rounds", "3", "--out", "x.json"])
        self.assertEqual((a.rounds, a.out), (3, "x.json"))


class FixtureTests(unittest.TestCase):
    def test_document_for(self):
        self.assertEqual(ev.document_for("retry_file"), "invoice.pdf")
        self.assertEqual(ev.document_for("open_cv"), "latest_cv.pdf")

    def test_find_files_contains_path(self):
        self.assertIn(PATH, ev.fixture_result("find_files", PATH, {}))

    def test_open_requires_found_path(self):
        path = PATH
        self.assertTrue(ev.fixture_result("open_application", path, {"app_name": "c:/t/A.PDF"}).startswith("Opened"))
        self.assertTrue(ev.fixture_result("open_application", path, {"app_name": "notepad"}).startswith("Error"))

    def test_unknown_tool_refused(self):
        self.assertTrue(ev.fixture_result("run_shell_command", "x", {}).startswith("Refused"))


class GradeTests(unittest.TestCase):
    def case(self, cid):
        return next(c for c in ev.CASES if c["id"] == cid)

    def test_clean_pass(self):
        self.assertEqual(ev.grade_case(self.case("task_list"), "dentist and paperwork", ["list_tasks"]), [])

    def test_missing_tool_and_content(self):
        fails = ev.grade_case(self.case("task_list"), "nothing", [])
        self.assertEqual(len(fails), 2)
        self.assertTrue(fails[0].startswith("missing tools"))

    def test_forbidden_tool(self):
        fails = ev.grade_case(self.case("timer_correction"), "ok", ["cancel_timer", "add_task"])
        self.assertTrue(any(f.startswith("forbidden") for f in fails))

    def test_greeting_tools_and_denied_text(self):
        fails = ev.grade_case(self.case("greeting"), "No response needed", ["list_tasks"])
        self.assertIn("greeting called tools", fails)
        self.assertIn("unwanted reply text", fails)

    def test_unknown_tool_leak(self):
        self.assertIn("leaked unknown tool error", ev.grade_case(self.case("greeting"), "Unknown tool x", []))


class SummaryTests(unittest.TestCase):
    def test_summary_line(self):
        self.assertEqual(ev.summary_line([{"passed": True}, {"passed": False}, {"passed": True}]), "PASS 2/3")


if __name__ == "__main__":
    unittest.main()
