"""Pins the behaviour of the helpers split out of Brain.respond, and that no
function in brain.py has grown past the size limit again.

No model calls: the helpers tested are pure.

    python tests/test_brain_respond_split.py
"""
import ast
import sys
import unittest
from types import SimpleNamespace
from unittest import mock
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


class SplitReplyMethods(unittest.TestCase):
    """One branch of each method that was split into helpers (behaviour pinned)."""

    def setUp(self):
        self.brain = brain.Brain.__new__(brain.Brain)  # no Ollama needed

    def _turn(self, **kw):
        base = dict(messages=[], latest_user="hello", full_messages=[], tool_outputs={},
                    successful_tools=set(), blocked_after=set(), turn_results=[],
                    file_request=False, file_lookup_request=False, intent_text="",
                    request_text="hello", request_groups=set(), offered_names=set(),
                    last_round=False, last_tool_result="", news_result="",
                    completion_attempted=False, search_forced=False, vault_forced=False,
                    catch_retried=False, honesty_nudged=False)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_check_final_reply_replaces_text_with_brain_location_result(self):
        t = self._turn(tool_outputs={"get_brain_location": "Brain is local."},
                       successful_tools={"get_brain_location"})
        self.assertEqual(self.brain._check_final_reply(t, "Somewhere else."), "Brain is local.")

    def test_plain_reply_step_finishes_a_plain_answer(self):
        t = self._turn()
        msg = {"content": "Hello, Chuen."}
        self.assertEqual(self.brain._plain_reply_step(t, msg), ("done", "Hello, Chuen."))
        self.assertEqual(t.messages[-1], {"role": "assistant", "content": "Hello, Chuen."})

    def test_repair_complaint_with_no_earlier_request_returns_none(self):
        msgs = [{"role": "assistant", "content": "Hi."}]
        self.assertIsNone(self.brain._repair_complaint(msgs, None, ""))

    def test_repair_complaint_says_what_was_done_instead_of_redoing_it(self):
        tool = sorted(brain.brain_rules.MUTATING_TOOLS)[0]
        attempt = [{"name": tool, "arguments": {}, "result": "Added: buy milk"}]
        msgs = [{"role": "user", "content": "add buy milk to my tasks"},
                {"role": "assistant", "content": "Done."},
                {"role": "user", "content": "that was wrong"}]
        with mock.patch.object(brain, "_corrected_attempt", return_value=attempt):
            answer, out = self.brain._repair_complaint(msgs, None, "")
        self.assertIn("Added: buy milk", answer)
        self.assertEqual(out[-1], {"role": "assistant", "content": answer})


class RespondIsSplit(unittest.TestCase):
    def test_no_function_in_brain_py_exceeds_the_limit(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf8"))
        sizes = [(n.end_lineno - n.lineno + 1, n.name) for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.assertLessEqual(max(sizes)[0], MAX_FUNCTION_LINES, max(sizes))

    def test_the_three_split_methods_stay_within_60_lines(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf8"))
        sizes = {n.name: n.end_lineno - n.lineno + 1 for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef)}
        for name in ("_check_final_reply", "_plain_reply_step", "_repair_complaint"):
            self.assertLessEqual(sizes[name], 60, name)


if __name__ == "__main__":
    unittest.main()
