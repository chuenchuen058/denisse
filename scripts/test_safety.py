"""safety.confirm_risky_tool: only gated tools are asked about, only a yes
lets one through, and a prompt nobody can answer is a no.

    .venv\\Scripts\\python.exe scripts\\test_safety.py
stdin is faked; nothing is run.
"""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safety  # noqa: E402


class Confirm(unittest.TestCase):
    def setUp(self):
        p = patch.object(safety, "RISKY_TOOLS", {"gated_tool"})
        p.start()
        self.addCleanup(p.stop)

    def ask(self, typed, name="gated_tool"):
        with patch("sys.stdin", io.StringIO(typed)), patch("sys.stdout", io.StringIO()) as out:
            return safety.confirm_risky_tool(name, {"path": "x"}), out.getvalue()

    def test_ungated_tool_runs_without_asking(self):
        ok, shown = self.ask("", name="some_other_tool")
        self.assertTrue(ok)
        self.assertEqual(shown, "")

    def test_only_yes_allows(self):
        for typed, want in (("y\n", True), ("YES\n", True), (" yes \n", True),
                            ("\n", False), ("n\n", False), ("yep\n", False)):
            with self.subTest(typed=typed):
                ok, shown = self.ask(typed)
                self.assertEqual(ok, want)
                self.assertIn("gated_tool(path='x')", shown)

    def test_no_one_to_answer_declines(self):
        ok, _ = self.ask("")  # stdin at end-of-file
        self.assertFalse(ok)
        with patch("sys.stdin", None), patch("sys.stdout", io.StringIO()):  # pythonw: no stdin at all
            self.assertFalse(safety.confirm_risky_tool("gated_tool", {}))


if __name__ == "__main__":
    unittest.main()
