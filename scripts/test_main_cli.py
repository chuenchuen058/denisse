"""main.py's loop: a turn that fails is dropped, not carried into the next one.
The brain, the history and the keyboard are all stand-ins.

    .venv\\Scripts\\python.exe scripts\\test_main_cli.py
"""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import main  # noqa: E402


class FakeBrain:
    def __init__(self, fail_on):
        self.fail_on, self.seen = fail_on, []

    def respond(self, messages, confirm=None):
        self.seen.append([m["content"] for m in messages])
        if messages[-1]["content"] == self.fail_on:
            # like the real one mid-turn: a tool call already appended
            messages.append({"role": "assistant", "content": "", "tool_calls": [{}]})
            raise RuntimeError("model went away")
        return "ok", messages + [{"role": "assistant", "content": "ok"}]


class Loop(unittest.TestCase):
    def run_cli(self, typed, brain, history=()):
        recorded, out = [], io.StringIO()
        with mock.patch.object(main.conversation, "get_brain", return_value=brain), \
             mock.patch.object(main.conversation, "replay", return_value=list(history)), \
             mock.patch.object(main.conversation, "record", side_effect=lambda tail: recorded.append(list(tail))), \
             mock.patch("builtins.input", side_effect=list(typed) + [EOFError()]), \
             contextlib.redirect_stdout(out):
            main.main()
        return recorded, out.getvalue()

    def test_a_failed_turn_is_not_sent_again_with_the_next_one(self):
        brain = FakeBrain(fail_on="first")
        recorded, out = self.run_cli(["first", "second"], brain, history=[{"role": "user", "content": "old"}])
        self.assertIn("Error: model went away", out)
        self.assertEqual(brain.seen, [["old", "first"], ["old", "second"]])
        self.assertEqual([[m["content"] for m in tail] for tail in recorded], [["second", "ok"]])

    def test_a_good_turn_is_recorded_from_its_user_message(self):
        brain = FakeBrain(fail_on=None)
        recorded, _ = self.run_cli(["", "hello", "exit"], brain)
        self.assertEqual([[m["content"] for m in tail] for tail in recorded], [["hello", "ok"]])


if __name__ == "__main__":
    unittest.main()
