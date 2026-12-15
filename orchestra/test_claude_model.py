"""The claude-lane model choice (orchestra/claude_model.py and its use in runner.py): the shipped
tables, escalation one tier up, a model tier out of allowance, new_task.py --model, and a few real
ticks with a fake claude that records the command line it was given (no model calls).

    .venv\\Scripts\\python.exe -m unittest orchestra.test_claude_model -v
"""
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import claude_model  # noqa: E402
import new_task  # noqa: E402
import test_runner as TR  # noqa: E402  its throwaway repo and fake lane

# The fake lane, called "claude": writes its argv (one JSON line per run) to FAKE_ARGV_OUT first.
FAKE_CLAUDE = ("import os, sys, json\n"
               "if os.environ.get('FAKE_ARGV_OUT'):\n"
               "    open(os.environ['FAKE_ARGV_OUT'], 'a').write(json.dumps(sys.argv) + '\\n')\n" + TR.FAKE)


def model_of(argv: list) -> str | None:
    return argv[argv.index("--model") + 1] if "--model" in argv else None


class ChooseTest(unittest.TestCase):
    """The tables as shipped (config.json), without a runner."""

    def setUp(self):
        self.cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
        self.at = dt.datetime(2026, 12, 16, 12, 0)

    def choose(self, fields=None, kind="work", weight="light", priority="normal", ts=None, state=None):
        return claude_model.choose(self.cfg, fields or {}, kind, weight, priority, ts or {}, state or {}, self.at)

    def test_shipped_tables_kind_then_work_then_weight(self):
        cases = [(({}, "work", "light"), "sonnet"), (({}, "work", "heavy"), "opus"),
                 (({}, "bugfix", "light"), "opus"), (({}, "maintenance", "heavy"), "haiku"),
                 (({"work": "writing"}, "work", "light"), "haiku"), (({"work": "extract"}, "work", "heavy"), "haiku"),
                 (({"work": "debug"}, "work", "light"), "opus"), (({"work": "audit"}, "work", "light"), "fable"),
                 (({"work": "Security"}, "work", "heavy"), "fable"), (({"work": "code-edit"}, "work", "light"), "sonnet"),
                 (({"work": "plan"}, "bugfix", "light"), "opus"),  # kind first: a bug fix stays on opus
                 (({"model": "auto", "work": "study"}, "work", "light"), "haiku")]
        for (fields, kind, weight), want in cases:
            with self.subTest(fields=fields, kind=kind, weight=weight):
                c = self.choose(fields, kind, weight)
                self.assertEqual(c["model"], want)
                self.assertFalse(c["pinned"])
                self.assertIn("task (claude_model_by_", c["why"])

    def test_work_header_name_comes_from_config(self):
        cfg = dict(self.cfg, lane_work_header="Job")
        c = claude_model.choose(cfg, {"job": "audit", "work": "writing"}, "work", "light", "normal", {}, {}, self.at)
        self.assertEqual(c["model"], "fable")

    def test_no_table_entry_is_the_cli_default(self):
        cfg = dict(self.cfg, claude_model_by_weight={})
        c = claude_model.choose(cfg, {}, "work", "light", "normal", {}, {}, self.at)
        self.assertEqual((c["model"], c["why"]), ("", "CLI default"))
        self.assertEqual(claude_model.argv(cfg, c["model"]), [])

    def test_header_pins_and_a_bad_one_is_ignored(self):
        c = self.choose({"model": "fable"}, kind="maintenance")
        self.assertEqual((c["model"], c["why"], c["pinned"]), ("fable", "Model: header", True))
        c = self.choose({"model": "rm -rf /", "work": "writing"})
        self.assertEqual(c["model"], "haiku")
        self.assertIn("bad Model: header ignored", c["why"])

    def test_escalation_one_tier_up_capped(self):
        esc = lambda m, r, text="", pinned=False: claude_model.escalation(self.cfg, m, pinned, r, text)  # noqa: E731
        self.assertEqual(esc("haiku", "TIMEOUT"), "sonnet")
        self.assertEqual(esc("sonnet", "NO_REPORT"), "opus")
        self.assertIsNone(esc("opus", "TIMEOUT"), "never above claude_model_escalate_max")
        self.assertIsNone(esc("fable", "TIMEOUT"))
        self.assertIsNone(esc("haiku", "TIMEOUT", pinned=True), "a pinned model never moves")
        self.assertIsNone(esc("haiku", "PARTIAL", "NOT DONE:\n- the docs page"), "a PARTIAL needs a too-hard reason")
        self.assertEqual(esc("haiku", "PARTIAL", "NOT DONE:\n- too complex for this pass"), "sonnet")
        self.assertIsNone(esc("haiku", "FAIL", "too hard"))
        self.assertIsNone(esc("haiku", "PASS"))
        self.assertIsNone(esc("", "TIMEOUT"), "the CLI default has no tier to step from")
        self.assertEqual(esc("claude-haiku-5-5", "TIMEOUT"), "sonnet", "a full id counts by its alias")

    def test_escalated_model_is_used_for_the_retry(self):
        c = self.choose({"work": "writing"}, ts={"model_next": "sonnet", "model_next_why": "escalated from haiku"})
        self.assertEqual((c["model"], c["why"]), ("sonnet", "escalated from haiku"))
        c = self.choose({"model": "haiku"}, ts={"model_next": "sonnet"})
        self.assertEqual(c["model"], "haiku", "the header still wins")

    def test_low_tier_steps_down_unless_urgent_or_pinned(self):
        low = {"claude_models": {"opus": {"low_until": (self.at + dt.timedelta(hours=2)).isoformat()}}}
        c = self.choose(weight="heavy", state=low)
        self.assertEqual(c["model"], "sonnet")
        self.assertIsNone(c["wait"])
        self.assertIn("one tier down", c["why"])
        c = self.choose(weight="heavy", priority="urgent", state=low)
        self.assertEqual(c["model"], "opus")
        self.assertIn("low until", c["wait"])
        c = self.choose({"model": "claude-opus-4-1-20250805"}, state=low)
        self.assertEqual(c["model"], "claude-opus-4-1-20250805", "a pinned id is never rewritten")
        self.assertIn("pinned", c["wait"], "and waits for its tier's reset")
        self.assertIsNone(self.choose({"model": "claude-sonnet-4-5"}, state=low)["wait"], "another tier runs")
        past = {"claude_models": {"opus": {"low_until": (self.at - dt.timedelta(minutes=1)).isoformat()}}}
        self.assertEqual(self.choose(weight="heavy", state=past)["model"], "opus")
        both = {"claude_models": {t: {"low_until": (self.at + dt.timedelta(hours=1)).isoformat()} for t in ("opus", "sonnet")}}
        self.assertIn("models opus and sonnet low", self.choose(weight="heavy", state=both)["wait"])

    def test_tier_key_and_low_tier(self):
        self.assertEqual(claude_model.tier_key(self.cfg, "claude-opus-4-1-20250805"), "opus")
        self.assertEqual(claude_model.tier_key(self.cfg, "Some-Other-Model"), "some-other-model")
        self.assertEqual(claude_model.low_tier(self.cfg, "Claude usage limit reached (seven_day_opus)|1800000000"), "opus")
        self.assertEqual(claude_model.low_tier(self.cfg, "You've reached your Opus weekly limit"), "opus")
        self.assertIsNone(claude_model.low_tier(self.cfg, "Claude usage limit reached (five_hour)|1800000000"))
        self.assertEqual(claude_model.argv(self.cfg, "opus"), ["--model", "opus"])

    def test_the_5_hour_limit_line_is_a_claude_limit(self):
        import re
        line = "You've hit your 5-hour limit · resets 3am (Europe/London)"
        self.assertTrue(any(re.search(p, line, re.I) for p in self.cfg["limit_patterns"]["claude"]))


class NewTaskModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="new-task-model-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "TEMPLATE.md").write_text((HERE.parent / ".review" / "TEMPLATE.md").read_text(encoding="utf-8"),
                                              encoding="utf-8")

    def test_cli_flag_writes_a_model_header(self):
        with unittest.mock.patch.object(new_task, "REVIEW", self.tmp), unittest.mock.patch("builtins.print"):
            self.assertEqual(new_task.main(["Do it", "--lane", "claude", "--model", "haiku"]), 0)
            self.assertEqual(new_task.main(["Plain", "--lane", "claude"]), 0)
            self.assertEqual(new_task.main(["Bad", "--lane", "claude", "--model", "opus; rm"]), 2)
        texts = {p.name: p.read_text(encoding="utf-8") for p in (self.tmp / "queue").glob("*.md")}
        self.assertEqual(len(texts), 2)
        self.assertIn("\nModel: haiku\n", next(t for n, t in texts.items() if "do-it" in n))
        self.assertNotIn("Model:", next(t for n, t in texts.items() if "plain" in n))


class RunnerModelTest(unittest.TestCase):
    """Real ticks in test_runner's throwaway repo, the claude lane a fake that records its argv."""
    add, state = TR.RunnerTest.add, TR.RunnerTest.state

    def setUp(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        TR.RunnerTest.setUp(self)
        (self.R.REVIEW / "lanes.json").write_text(json.dumps({
            "fake": [sys.executable, "-c", TR.FAKE], "claude": [sys.executable, "-c", FAKE_CLAUDE]}))
        self.argv_out = self.R.REVIEW / "argv.jsonl"
        os.environ["FAKE_ARGV_OUT"] = str(self.argv_out)
        self.R.C["lane_fallback"] = {}
        self.R.C["allowance"] = {}

    def tearDown(self):
        TR.RunnerTest.tearDown(self)

    def runs(self):
        return [json.loads(l) for l in self.argv_out.read_text().splitlines()] if self.argv_out.exists() else []

    def test_dispatch_passes_the_table_model_and_no_report_escalates(self):
        self.add("w", lane="claude", headers="Work: writing\n")
        os.environ["FAKE_RESULT"] = "NONE"
        self.R.tick()
        self.assertEqual(model_of(self.runs()[-1]), "haiku")
        ts = self.state()["tasks"]["w"]
        self.assertEqual(ts["history"][-1]["model_chosen"], "haiku")
        self.assertEqual(ts["history"][-1]["escalated_to"], "sonnet")
        self.assertEqual(ts["model_next"], "sonnet")
        log = self.R.LOG_FILE.read_text(encoding="utf-8")
        self.assertIn("model=haiku (writing task (claude_model_by_work))", log)
        self.assertIn("ESCALATE w: haiku -> sonnet", log)
        t = next(t for t in self.R.load_queue() if t.slug == "w")
        self.assertEqual(self.R.model_choice(t, self.R.load_state())["model"], "sonnet")

    def test_a_pinned_model_runs_as_written_and_a_plain_partial_still_parks(self):
        self.add("p", lane="claude", headers="Model: fable\n")
        os.environ["FAKE_RESULT"] = "PARTIAL"
        self.R.tick()
        self.assertEqual(model_of(self.runs()[-1]), "fable")
        ts = self.state()["tasks"]["p"]
        self.assertNotIn("model_next", ts)
        self.assertTrue((self.R.REVIEW / "parked" / "p.md").exists())

    def test_a_limit_said_in_claude_api_error_field(self):
        # The real 10 Nov 2026 reviewer log line, trimmed.
        reply = "You've hit your 5-hour limit · resets 5:20am (Europe/London)"
        log = self.R.REVIEW / "lane.log"
        log.write_text(json.dumps({"type": "result", "is_error": True, "api_error_status": 429,
                                   "api_error": "usage_limit_reached", "result": "no words to match"}))
        self.assertIn("usage_limit_reached", self.R.detect_limit("claude", log) or "")
        log.write_text(json.dumps({"type": "result", "result": reply}))
        hit = self.R.detect_limit("claude", log)
        self.assertIsNotNone(hit, "the text alone is enough too")
        self.assertEqual(self.R.parse_limit_until(hit).strftime("%H:%M"), "05:20")

    def test_a_tier_limit_marks_the_tier_not_the_lane(self):
        p = self.add("h", lane="claude")
        p.write_text(p.read_text().replace("Weight: light", "Weight: heavy"))  # the template is always light
        t = next(t for t in self.R.load_queue() if t.slug == "h")
        state = self.R.load_state()
        ts = self.R.task_state(state, t)
        self.R._limited(t, state, ts, "Claude usage limit reached (seven_day_opus)|" +
                        str(int((dt.datetime.now() + dt.timedelta(hours=3)).timestamp())), 5, "$0")
        self.assertIn("opus", state.get("claude_models", {}))
        self.assertNotIn("claude", state.get("lanes", {}), "the lane itself is not limited")
        c = self.R.model_choice(t, state)
        self.assertEqual((c["model"], c["wait"]), ("sonnet", None))
        p.write_text(p.read_text().replace("Priority: normal", "Priority: urgent"))
        t = next(t for t in self.R.load_queue() if t.slug == "h")
        self.assertIn("low until", self.R.model_choice(t, state)["wait"])
        self.assertIn("low until", self.R.why_not_runnable(t, state))


if __name__ == "__main__":
    unittest.main(verbosity=2)
