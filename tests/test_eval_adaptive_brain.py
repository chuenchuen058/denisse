"""scripts/eval_adaptive_brain.py: synthetic episode, pass grading and exit code.
No model, scratch vault or network is touched (main() is not run).

    python tests/test_eval_adaptive_brain.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_adaptive_brain as ev  # noqa: E402


class EpisodeTests(unittest.TestCase):
    def test_shape_and_turn_ids(self):
        ep = ev.episode(7)
        self.assertEqual(len(ep), 9)
        ids = [m["turn_id"] for m in ep if m["role"] == "user"]
        self.assertEqual(ids, ["7-bad", "7-fix", "7-accepted"])

    def test_tool_calls_named(self):
        names = [m["tool_calls"][0]["function"]["name"] for m in ev.episode(1) if m.get("tool_calls")]
        self.assertEqual(names, ["get_current_time", "search_vault"])


class PromptPassedTests(unittest.TestCase):
    def test_project_prompt_needs_search_and_keyword(self):
        self.assertTrue(ev.prompt_passed("daily project brief", ["search_vault"], "Working on BlueBand"))
        self.assertFalse(ev.prompt_passed("daily project brief", [], "Working on BlueBand"))
        self.assertFalse(ev.prompt_passed("daily project brief", ["search_vault"], "Nothing"))

    def test_rules_prompt(self):
        ok = "Only when asked. Tool selection matters."
        self.assertTrue(ev.prompt_passed(ev.RULES_PROMPT, ["get_brain_location"], ok))
        self.assertFalse(ev.prompt_passed(ev.RULES_PROMPT, [], ok))
        self.assertFalse(ev.prompt_passed(ev.RULES_PROMPT, ["get_brain_location"], "only when asked"))


class ExitCodeTests(unittest.TestCase):
    def test_only_learning_rows_count(self):
        rows = [{"learning": False, "passed": False}, {"learning": True, "passed": True}]
        self.assertEqual(ev.exit_code(rows), 0)

    def test_learning_failure(self):
        self.assertEqual(ev.exit_code([{"learning": True, "passed": False}]), 1)


if __name__ == "__main__":
    unittest.main()
