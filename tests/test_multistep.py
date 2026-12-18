"""Pins multistep.run's step loop (success, retry, decline, double failure,
bot-attribute restore) with a stubbed bot and plan, and that no function in
multistep.py grows past the size limit.

No model calls: the plan and the bot are stubs.

    python tests/test_multistep.py
"""
import ast
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import multistep

MAX_FUNCTION_LINES = 40
STEPS = ["first thing", "second thing"]
ERR = "Error: it broke"


def _turn(reply, *results):
    """What bot.respond returns: (reply, [user msg, tool-call/tool pairs...])."""
    out = [{"role": "user", "content": "x"}]
    for n, r in enumerate(results):
        out.append({"role": "assistant", "content": "",
                    "tool_calls": [{"function": {"name": f"tool{n}", "arguments": {}}}]})
        out.append({"role": "tool", "content": r})
    return reply, out


class StepLoop(unittest.TestCase):
    def _run(self, turns, steps=STEPS):
        """Run with respond() returning `turns` in order; returns (result, bot, contexts)."""
        contexts, queue = [], list(turns)

        def respond(msgs, confirm=None, extra_context=""):
            contexts.append((msgs[0]["content"], extra_context, set(self.bot._step_banned)))
            return queue.pop(0)

        self.bot = SimpleNamespace(respond=respond, _in_plan="keep-a", _step_banned="keep-b")
        with mock.patch.object(multistep, "make_plan", return_value=list(steps)), \
             mock.patch.object(multistep, "carry_enabled", return_value=False), \
             mock.patch.object(multistep, "step_tools", return_value=set()):
            res = multistep.run(self.bot, [], None, "", "do both")
        return res, self.bot, contexts

    def test_no_plan_falls_back_to_the_single_turn(self):
        self.bot = SimpleNamespace(respond=None)
        with mock.patch.object(multistep, "make_plan", return_value=None):
            self.assertIsNone(multistep.run(self.bot, [], None, "", "hi"))

    def test_every_step_succeeding_composes_all_replies(self):
        (answer, messages), _, ctx = self._run([_turn("Did one.", "ok"), _turn("Did two.", "ok")])
        self.assertIn("Did one.", answer)
        self.assertIn("Did two.", answer)
        self.assertEqual(len(ctx), 2)
        self.assertEqual(messages[-1], {"role": "assistant", "content": answer})

    def test_a_failed_step_is_retried_once_and_can_recover(self):
        (answer, _), _, ctx = self._run(
            [_turn("Tried.", ERR), _turn("Fixed it.", "ok"), _turn("Did two.", "ok")])
        self.assertEqual(len(ctx), 3)
        self.assertIn("Fixed it.", answer)
        self.assertNotIn("stopped at step", answer.lower())

    def test_the_retry_bans_the_call_that_confirmed_nothing(self):
        _, _, ctx = self._run([_turn("Tried.", ERR), _turn("Fixed.", "ok"), _turn("Two.", "ok")])
        self.assertEqual(ctx[0][2], set())
        self.assertEqual(len(ctx[1][2]), 1)   # the failed call, refused on the retry
        self.assertIn("it broke", ctx[1][1])  # the error is shown to the retry

    def test_failing_twice_stops_and_names_what_was_not_done(self):
        (answer, messages), _, ctx = self._run([_turn("Tried.", ERR), _turn("Tried.", ERR)])
        self.assertEqual(len(ctx), 2)
        self.assertIn(STEPS[0], answer)
        self.assertIn(STEPS[1], answer)           # listed as not done
        self.assertEqual(messages[-1], {"role": "assistant", "content": answer})

    def test_failure_after_a_success_keeps_the_earlier_reply(self):
        (answer, _), _, _ = self._run(
            [_turn("Did one.", "ok"), _turn("Tried.", ERR), _turn("Tried.", ERR)])
        self.assertIn("Did one.", answer)
        self.assertIn(STEPS[1], answer)

    def test_a_declined_step_is_not_retried(self):
        (answer, _), _, ctx = self._run([_turn("No.", "User declined the action")])
        self.assertEqual(len(ctx), 1)
        self.assertIn(STEPS[0], answer)

    def test_a_retry_that_only_hit_the_ban_keeps_the_first_reason(self):
        banned = multistep.BANNED_PREFIX + "tool0' call was already made."
        (answer, _), _, ctx = self._run([_turn("Tried.", ERR), _turn("Tried.", banned)])
        self.assertEqual(len(ctx), 2)
        self.assertIn("it broke", answer)

    def test_bot_attributes_are_restored_after_success_and_after_failure(self):
        _, bot, _ = self._run([_turn("a", "ok"), _turn("b", "ok")])
        self.assertEqual((bot._in_plan, bot._step_banned), ("keep-a", "keep-b"))
        self.assertFalse(hasattr(bot, "_plan_request") and bot._plan_request is True)
        _, bot, _ = self._run([_turn("x", ERR), _turn("x", ERR)])
        self.assertEqual((bot._in_plan, bot._step_banned), ("keep-a", "keep-b"))

    def test_bot_attributes_are_restored_when_respond_raises(self):
        self.bot = SimpleNamespace(respond=mock.Mock(side_effect=RuntimeError("boom")),
                                   _in_plan="keep-a", _step_banned="keep-b")
        with mock.patch.object(multistep, "make_plan", return_value=list(STEPS)), \
             mock.patch.object(multistep, "carry_enabled", return_value=False), \
             mock.patch.object(multistep, "step_tools", return_value=set()):
            with self.assertRaises(RuntimeError):
                multistep.run(self.bot, [], None, "", "do both")
        self.assertEqual((self.bot._in_plan, self.bot._step_banned), ("keep-a", "keep-b"))


class SizeLimit(unittest.TestCase):
    def test_no_function_in_multistep_is_longer_than_the_limit(self):
        tree = ast.parse((ROOT / "multistep.py").read_text(encoding="utf-8"))
        long = [(n.name, n.end_lineno - n.lineno + 1) for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.end_lineno - n.lineno + 1 > MAX_FUNCTION_LINES]
        self.assertEqual(long, [])


if __name__ == "__main__":
    unittest.main()
