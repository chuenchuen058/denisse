"""Tests for orchestra/lane_tab.py: rendering of lane-log lines and the follow loop, on temp
files with injected clock/sleep/out (no runner, no terminal, no real config)."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import lane_tab as LT  # noqa: E402

CFG = {"lane_tab_width": 20, "lane_tab_diff_lines": 2, "lane_tab_error_lines": 2}


def ev(**kw) -> str:
    return json.dumps(kw)


def plain(lines) -> str:
    import re
    return re.sub(r"\033\[[0-9;]*m", "", "\n".join(lines))


class Helpers(unittest.TestCase):
    def test_clip(self):
        self.assertEqual(LT._clip("abc", 5), "abc")
        self.assertEqual(LT._clip("abcdefgh", 5), "abcd…")
        self.assertEqual(LT._clip("abcdefgh", 0), "…")
        self.assertEqual(LT._clip(None, 10), "None")

    def test_lines_truncates_and_handles_empty(self):
        self.assertEqual(LT._lines("", 3), [""])
        self.assertEqual(LT._lines("a\nb", 3), ["a", "b"])
        self.assertEqual(LT._lines("a\nb\nc\nd", 2), ["a", "b", "… (2 more lines)"])


class ToolCall(unittest.TestCase):
    def test_target_clipped_and_whitespace_collapsed(self):
        out = plain(LT.tool_call("Read", {"file_path": "a   b " + "x" * 50}, CFG))
        self.assertTrue(out.startswith("● Read(a b xxx"))
        self.assertTrue(out.endswith("…)"))

    def test_no_target_has_no_parens(self):
        self.assertEqual(plain(LT.tool_call("Task", {}, CFG)), "● Task")

    def test_multiline_bash_shows_command_lines(self):
        out = plain(LT.tool_call("Bash", {"command": "a\nb\nc"}, CFG))
        self.assertIn("$ a", out)
        self.assertIn("$ b", out)
        self.assertIn("(1 more lines)", out)

    def test_edit_diff(self):
        out = plain(LT.tool_call("Edit", {"file_path": "f", "old_string": "o", "new_string": "n"}, CFG))
        self.assertIn("- o", out)
        self.assertIn("+ n", out)

    def test_multiedit_skips_non_dict_entries(self):
        inp = {"file_path": "f", "edits": ["junk", {"old_string": "o", "new_string": "n"}]}
        out = plain(LT.tool_call("MultiEdit", inp, CFG))
        self.assertIn("- o", out)
        self.assertIn("+ n", out)

    def test_write_shows_content_limited(self):
        out = plain(LT.tool_call("Write", {"file_path": "f", "content": "1\n2\n3"}, CFG))
        self.assertIn("+ 1", out)
        self.assertNotIn("+ 3", out)

    def test_default_config_used_when_empty(self):
        self.assertEqual(len(LT.tool_call("Write", {"content": "\n".join("x" * 3 for _ in range(60))}, {})), 1 + 40 + 1)


class ToolResult(unittest.TestCase):
    def test_empty_results_show_nothing(self):
        for c in (None, "", "  \n", []):
            self.assertEqual(LT.tool_result(c, False, CFG), [])

    def test_first_line_and_extra_count(self):
        self.assertEqual(plain(LT.tool_result("one\ntwo\nthree", False, CFG)), "  ⎿ one (+2 lines)")

    def test_list_content_joined(self):
        out = plain(LT.tool_result([{"text": "hi"}, "ignored", {"text": "yo"}], False, CFG))
        self.assertIn("hi", out)

    def test_error_shows_several_lines_in_red(self):
        out = LT.tool_result("e1\ne2\ne3", True, CFG)
        self.assertEqual(len(out), 3)  # 2 lines + the "more" line
        self.assertIn(LT.RED, out[0])


class Render(unittest.TestCase):
    def test_blank_and_plain_text(self):
        self.assertEqual(LT.render("  \r\n", CFG), [])
        self.assertEqual(LT.render("hello\r\n", CFG), ["hello"])

    def test_bad_or_non_object_json_shown_raw(self):
        self.assertEqual(LT.render("{not json", CFG), ["{not json"])
        self.assertEqual(LT.render("{}", CFG), [])
        self.assertEqual(LT.render('{"a":1}', CFG), [])

    def test_init(self):
        out = plain(LT.render(ev(type="system", subtype="init", model="m1", cwd="/w"), CFG))
        self.assertIn("session started", out)
        self.assertIn("model m1", out)
        self.assertIn("cwd /w", plain(LT.render(ev(type="system", subtype="init", cwd="/w"), CFG)))

    def test_assistant_text_and_tool_use(self):
        msg = {"content": [{"type": "text", "text": " hi "}, {"type": "text", "text": "  "}, "junk",
                           {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}
        out = plain(LT.render(ev(type="assistant", message=msg), CFG))
        self.assertIn("hi", out)
        self.assertIn("● Bash(ls)", out)

    def test_assistant_text_or_tool_input_of_the_wrong_type_is_still_shown(self):
        msg = {"content": [{"type": "text", "text": 42}, {"type": "tool_use", "name": "Bash", "input": ["ls"]}]}
        out = plain(LT.render(ev(type="assistant", message=msg), CFG))
        self.assertIn("42", out)
        self.assertIn("● Bash", out)

    def test_assistant_without_content(self):
        self.assertEqual(LT.render(ev(type="assistant"), CFG), [])
        self.assertEqual(LT.render(ev(type="assistant", message={"content": None}), CFG), [])

    def test_user_tool_result(self):
        msg = {"content": [{"type": "tool_result", "content": "ok", "is_error": False}, {"type": "text"}]}
        self.assertIn("⎿ ok", plain(LT.render(ev(type="user", message=msg), CFG)))
        self.assertEqual(LT.render(ev(type="user", message={"content": "str"}), CFG), [])

    def test_result_with_and_without_cost(self):
        out = plain(LT.render(ev(type="result", subtype="success", num_turns=3, duration_ms=90000,
                                 total_cost_usd=1.234), CFG))
        self.assertIn("success, 3 turns, 1.5 min, $1.23", out)
        bare = LT.render(ev(type="result", is_error=True), CFG)
        self.assertIn("? turns, 0.0 min", plain(bare))
        self.assertNotIn("$", plain(bare))
        self.assertIn(LT.RED, "".join(bare))

    def test_rate_limit(self):
        rej = ev(type="rate_limit_event", rate_limit_info={"status": "rejected", "rateLimitType": "five_hour"})
        self.assertIn("usage limit reached (five_hour)", plain(LT.render(rej, CFG)))
        self.assertEqual(LT.render(ev(type="rate_limit_event", rate_limit_info={"status": "ok"}), CFG), [])
        self.assertEqual(LT.render(ev(type="rate_limit_event"), CFG), [])

    def test_unknown_type(self):
        self.assertEqual(LT.render(ev(type="mystery"), CFG), [])


class DoneText(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.done = Path(self.tmp.name) / "x.done"

    def test_result_then_outcome_then_question_mark(self):
        self.done.write_text(json.dumps({"result": "PASS", "outcome": "merged"}), encoding="utf-8")
        self.assertEqual(LT.done_text(self.done, {}, 3), "DONE: PASS")
        self.done.write_text(json.dumps({"outcome": "merged"}), encoding="utf-8")
        self.assertEqual(LT.done_text(self.done, {}, 3), "DONE: merged")

    def test_missing_or_bad_file(self):
        self.assertEqual(LT.done_text(self.done, {}, 3), "DONE: ?")
        self.done.write_text("not json", encoding="utf-8")
        self.assertEqual(LT.done_text(self.done, {}, 3), "DONE: ?")
        self.done.write_text('["PASS"]', encoding="utf-8")  # JSON, but not the runner's object
        self.assertEqual(LT.done_text(self.done, {}, 3), "DONE: ?")

    def test_template_fields_and_bad_template_fallback(self):
        self.done.write_text(json.dumps({"result": "R", "outcome": "O"}), encoding="utf-8")
        cfg = {"lane_tab_done_text": "{result}/{outcome}/{linger}"}
        self.assertEqual(LT.done_text(self.done, cfg, 7), "R/O/7")
        self.assertEqual(LT.done_text(self.done, {"lane_tab_done_text": "{nope}"}, 7), "DONE: R")


class Follow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "a.log"
        self.done = Path(self.tmp.name) / "a.done"
        self.out: list[str] = []
        self.slept: list[float] = []

    def run_follow(self, cfg=None, *, max_s=100.0, sleep=None, clock=None):
        return LT.follow(self.log, self.done, cfg or {}, max_s=max_s, linger=2, out=self.out.append,
                         sleep=sleep or self.slept.append, clock=clock or (lambda: 0.0))

    def test_done_present_renders_log_then_done_line_and_lingers(self):
        self.log.write_text("line one\nunfinished", encoding="utf-8")
        self.done.write_text(json.dumps({"result": "PASS"}), encoding="utf-8")
        self.assertEqual(self.run_follow(), "done")
        shown = plain(self.out)
        self.assertIn("line one", shown)
        self.assertIn("unfinished", shown)  # trailing partial flushed at the end
        self.assertIn("DONE: PASS", shown)
        self.assertEqual(self.slept, [2])

    def test_missing_log_is_tolerated(self):
        self.done.write_text("{}", encoding="utf-8")
        self.assertEqual(self.run_follow(), "done")
        self.assertIn("DONE: ?", plain(self.out))

    def test_times_out_without_done(self):
        ticks = iter([0.0, 1.0, 50.0, 200.0, 300.0])
        self.assertEqual(self.run_follow({"lane_tab_max_text": "gave up"}, max_s=100, clock=lambda: next(ticks)), "max")
        self.assertIn("gave up", plain(self.out))
        self.assertEqual(self.slept[-1], 2)
        self.assertEqual(self.slept[0], 0.5)  # default poll

    def test_default_max_text(self):
        self.assertEqual(self.run_follow(max_s=-1), "max")
        self.assertIn("no DONE", plain(self.out))

    def test_grows_between_polls_and_partial_line_waits(self):
        self.log.write_text("first\npart", encoding="utf-8")
        steps = []

        def sleep(s):
            steps.append(s)
            if len(steps) == 1:
                with self.log.open("a", encoding="utf-8") as f:
                    f.write("ial\n")
            elif len(steps) == 2:
                self.done.write_text("{}", encoding="utf-8")

        self.run_follow({"lane_tab_poll_s": 0.1}, sleep=sleep)
        text = [l for l in self.out if l]
        self.assertEqual(text[0], "first")
        self.assertEqual(text[1], "partial")
        self.assertNotIn("part", text[:1])
        self.assertEqual(steps[:2], [0.1, 0.1])

    def test_a_character_written_in_two_halves_is_shown_whole(self):
        first, second = "café … done\r\n".encode("utf-8").split(b"\xa9")  # cut inside the e-acute
        self.log.write_bytes(first)
        calls = []

        def sleep(s):
            calls.append(s)
            if len(calls) == 1:
                with self.log.open("ab") as f:
                    f.write(b"\xa9" + second + b"\xff bad byte, no newline")
            else:
                self.done.write_text("{}", encoding="utf-8")

        self.run_follow(sleep=sleep)
        self.assertEqual(self.out[0], "café … done")
        self.assertEqual(self.out[1], "� bad byte, no newline")  # bytes that are no character at all

    def test_log_replaced_by_shorter_file_restarts(self):
        self.log.write_text("aaaaaaaaaa\n", encoding="utf-8")
        calls = []

        def sleep(s):
            calls.append(s)
            if len(calls) == 1:
                self.log.write_text("b\n", encoding="utf-8")
            else:
                self.done.write_text("{}", encoding="utf-8")

        self.run_follow(sleep=sleep)
        self.assertIn("aaaaaaaaaa", self.out)
        self.assertIn("b", self.out)

    def test_stream_json_events_are_rendered(self):
        self.log.write_text(ev(type="result", subtype="success") + "\n", encoding="utf-8")
        self.done.write_text("{}", encoding="utf-8")
        self.run_follow()
        self.assertIn("session finished", plain(self.out))


class Config(unittest.TestCase):
    def test_load_cfg_overlays_and_drops_notes(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config_defaults.json").write_text(json.dumps({"a": 1, "_note": "x", "b": 1}), encoding="utf-8")
            (Path(d) / "config.json").write_text(json.dumps({"b": 2}), encoding="utf-8")
            with mock.patch.object(LT, "HERE", Path(d)):
                self.assertEqual(LT.load_cfg(), {"a": 1, "b": 2})

    def test_load_cfg_missing_bad_or_non_dict_files(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(LT, "HERE", Path(d)):
                self.assertEqual(LT.load_cfg(), {})
                (Path(d) / "config_defaults.json").write_text("{bad", encoding="utf-8")
                (Path(d) / "config.json").write_text("[1]", encoding="utf-8")
                self.assertEqual(LT.load_cfg(), {})


class Main(unittest.TestCase):
    def test_main_prints_title_and_follows(self):
        with tempfile.TemporaryDirectory() as d:
            log, done = Path(d) / "l", Path(d) / "d"
            log.write_text("hello\n", encoding="utf-8")
            done.write_text(json.dumps({"result": "PASS"}), encoding="utf-8")
            buf = io.StringIO()
            with mock.patch.object(LT.time, "sleep"), mock.patch.object(LT.os, "system"), \
                    mock.patch.object(LT.os, "name", "posix"), redirect_stdout(buf):
                rc = LT.main(["--log", str(log), "--done", str(done), "--title", "T",
                              "--max-s", "5", "--linger-s", "0"])
        self.assertEqual(rc, 0)
        out = plain([buf.getvalue()])
        self.assertIn("T", out)
        self.assertIn("hello", out)
        self.assertIn("PASS", out)

    def test_main_requires_args(self):
        with self.assertRaises(SystemExit), redirect_stderr_null():
            LT.main([])


def redirect_stderr_null():
    from contextlib import redirect_stderr
    return redirect_stderr(io.StringIO())


if __name__ == "__main__":
    unittest.main()
