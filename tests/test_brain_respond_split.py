"""Pins the behaviour of the helpers split out of Brain.respond, and that no
function in brain.py has grown past the size limit again.

No model calls: the helpers tested are pure.

    python tests/test_brain_respond_split.py
"""
import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import brain

MAX_FUNCTION_LINES = 300


class CarryFollowOn(unittest.TestCase):
    def setUp(self):
        self.brain = brain.Brain.__new__(brain.Brain)  # no Ollama needed
        self.cues = brain.CONFIG["cues"]

    def test_follow_on_after_a_briefing_carries_the_briefing_request(self):
        follow = next(w for w in ("go ahead", "do it", "tell me")
                      if brain._FOLLOW_ON.fullmatch(w))
        msgs = [{"role": "user", "content": self.cues["carry_briefing"]},
                {"role": "assistant", "content": "Here is your day."},
                {"role": "user", "content": follow}]
        self.assertEqual(self.brain._carry_follow_on(msgs, follow), self.cues["carry_briefing"])

    def test_text_that_is_not_a_follow_on_is_returned_unchanged(self):
        msgs = [{"role": "user", "content": "hello there"}]
        self.assertEqual(self.brain._carry_follow_on(msgs, "hello there"), "hello there")


class RespondIsSplit(unittest.TestCase):
    def test_no_function_in_brain_py_exceeds_the_limit(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf8"))
        sizes = [(n.end_lineno - n.lineno + 1, n.name) for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.assertLessEqual(max(sizes)[0], MAX_FUNCTION_LINES, max(sizes))


if __name__ == "__main__":
    unittest.main()
