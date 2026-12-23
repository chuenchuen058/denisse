"""Tests for the autopilot (atrium/autopilot.py), the lane tabs (orchestra/lane_tab.py and
visible.lane_tab) and bug-fix routing. Fakes only: a fake queue and reports in a temp
folder, a fake terminal launcher (visible.SPAWN / WHICH replaced; a test that reached the
real ones would raise), fake power, a fake classifier; no window, no model, no network.

    .venv\\Scripts\\python.exe -m unittest orchestra.test_autopilot -v
"""
# checks: slow  (the runner part builds real git repos and runs a fake lane)
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))
import test_runner as TR  # noqa: E402  (also turns the live window and toasts off for the runner)
import visible  # noqa: E402
import lane_tab  # noqa: E402
from atrium import autopilot as AP  # noqa: E402

AT = dt.datetime(2026, 11, 9, 14, 0)
GATE = [f'"{sys.executable}" -c "pass"']


def shipped(name="config.json") -> dict:
    return {k: v for k, v in json.loads((HERE / name).read_text(encoding="utf-8")).items() if not k.startswith("_")}


def no_real(*a, **k):
    raise AssertionError("a test must never open a real window, tab or terminal")


@dataclass
class Task:
    slug: str = "2026-11-09T1300-fix-the-tray"
    title: str = "Fix the tray restart"
    lane: str = "claude"


# ---------------------------------------------------------------- config

class ConfigTest(unittest.TestCase):
    KEYS = [k for k in shipped("config_defaults.json")
            if k.startswith(("lane_tab", "autopilot", "bugfix_"))]

    def test_every_new_key_is_in_both_files_with_the_same_value(self):
        self.assertIn("lane_tabs", self.KEYS)
        self.assertIn("autopilot", self.KEYS)
        self.assertIn("bugfix_lane", self.KEYS)
        cfg, defaults = shipped(), shipped("config_defaults.json")
        for k in self.KEYS:
            self.assertEqual(cfg[k], defaults[k], k)

    def test_shipped_switches(self):
        cfg = shipped()
        self.assertIs(cfg["lane_tabs"], False)  # Chuen, 23 Dec 2026: runs stay in the background, no terminal tabs
        self.assertIs(cfg["autopilot"], True)
        self.assertEqual(cfg["bugfix_lane"], "claude")
        self.assertIn("claude", cfg["lane_tab_lanes"])
        self.assertEqual(cfg["autopilot_dedupe_days"], 14)

    def test_classify_prompt_and_body_format_with_their_fields(self):
        cfg = shipped()
        cfg["autopilot_classify_prompt"].format(source="s", origin="o", text="t", context="c", kinds="k")
        cfg["autopilot_body"].format(text="t", source="s", origin="o", context="c", why="w")
        cfg["lane_tab_done_text"].format(result="PASS", outcome="ran", linger=30)


# ---------------------------------------------------------------- the tab renderer

class RenderTest(unittest.TestCase):
    cfg = {**shipped(), "lane_tab_diff_lines": 3}

    def lines(self, ev):
        return re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(lane_tab.render(json.dumps(ev), self.cfg)))

    def test_assistant_text_and_tool_calls_with_their_target(self):
        out = self.lines({"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Reading the runner first."},
            {"type": "tool_use", "name": "Bash", "input": {"command": "git status"}},
            {"type": "tool_use", "name": "Read", "input": {"file_path": "orchestra/runner.py"}}]}})
        self.assertIn("Reading the runner first.", out)
        self.assertIn("Bash(git status)", out)
        self.assertIn("Read(orchestra/runner.py)", out)

    def test_edit_shows_a_diff_and_cuts_long_ones(self):
        out = self.lines({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py", "old_string": "x = 1",
                                                            "new_string": "x = 2\ny = 3\nz = 4\nw = 5"}}]}})
        self.assertIn("Edit(a.py)", out)
        self.assertIn("- x = 1", out)
        self.assertIn("+ x = 2", out)
        self.assertIn("1 more lines", out)

    def test_tool_errors_and_results(self):
        out = self.lines({"type": "user", "message": {"content": [
            {"type": "tool_result", "is_error": True, "content": "Traceback: boom"},
            {"type": "tool_result", "content": "line one\nline two"}]}})
        self.assertIn("Traceback: boom", out)
        self.assertIn("line one (+1 lines)", out)

    def test_result_init_plain_text_and_noise(self):
        self.assertIn("session finished", self.lines({"type": "result", "subtype": "success", "num_turns": 4,
                                                      "duration_ms": 120000, "total_cost_usd": 1.5}))
        self.assertIn("$1.50", self.lines({"type": "result", "total_cost_usd": 1.5}))
        self.assertIn("llama", self.lines({"type": "system", "subtype": "init", "model": "llama"}))
        self.assertEqual(lane_tab.render("codex says hello", self.cfg), ["codex says hello"])
        self.assertEqual(lane_tab.render("{not json", self.cfg), ["{not json"])
        self.assertEqual(lane_tab.render(json.dumps({"type": "stream_event"}), self.cfg), [])


class FollowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lanetab-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log, self.done = self.tmp / "x.lane.log", self.tmp / "x.lane.done"
        self.cfg = shipped()

    def test_follows_the_log_until_done_then_says_done(self):
        self.log.write_text("", encoding="utf-8")
        steps = [
            lambda: self.log.write_text('{"type": "assistant", "message": {"content": [{"type": "text", "text": "hel', encoding="utf-8"),
            lambda: self.log.open("a", encoding="utf-8").write('lo"}]}}\nplain line\n'),
            lambda: visible.lane_tab_done(self.done, "ran", None),
        ]
        out, slept = [], []

        def sleep(s):
            slept.append(s)
            if steps:
                steps.pop(0)()

        self.assertEqual(lane_tab.follow(self.log, self.done, self.cfg, max_s=999, linger=7, out=out.append,
                                         sleep=sleep, clock=lambda: 0), "done")
        text = "\n".join(out)
        self.assertIn("hello", text)  # a line split across two reads is rendered once, whole
        self.assertEqual(text.count("hello"), 1)
        self.assertIn("plain line", text)
        self.assertIn("DONE (ran)", text)
        self.assertEqual(slept[-1], 7)  # lingers, then the tab closes

    def test_stops_by_itself_without_a_done(self):
        t = iter(range(0, 10_000, 100))
        out = []
        self.assertEqual(lane_tab.follow(self.log, self.done, self.cfg, max_s=250, linger=0, out=out.append,
                                         sleep=lambda s: None, clock=lambda: next(t)), "max")
        self.assertIn("never said DONE", "\n".join(out))


# ---------------------------------------------------------------- the launcher

class LaneTabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lanetab-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        guard = mock.patch.multiple(visible, SPAWN=no_real, WHICH=no_real)
        guard.start()
        self.addCleanup(guard.stop)
        # The feature under test is switched on here: the shipped default is off since 23 Dec 2026
        # (Chuen: runs stay in the background), and test_shipped_switches checks that default.
        self.cfg, self.logs, self.spawned = {**shipped(), "lane_tabs": True}, [], []
        self.log_path, self.done = self.tmp / "s.lane.log", self.tmp / "s.lane.done"

    def spawn(self, argv, env):
        self.spawned.append(argv)
        return 4242

    def tab(self, task=None, which=lambda exe: "C:/wt.exe", **cfg):
        return visible.lane_tab(task or Task(), {**self.cfg, **cfg}, log_path=self.log_path, done_path=self.done,
                                timeout=1200, log=self.logs.append, spawn=self.spawn, which=which)

    def test_opens_one_titled_tab_following_the_lane_log(self):
        self.done.write_text("{}")  # an earlier attempt's DONE must not close the new tab at once
        self.assertEqual(self.tab(), "opened")
        argv = self.spawned[0]
        self.assertEqual(argv[0], "wt.exe")
        self.assertIn("Claude: Fix the tray restart", argv)
        self.assertIn(str(self.log_path), argv)
        self.assertIn(str(self.done), argv)
        self.assertIn(str(1200 + self.cfg["lane_tab_extra_s"]), argv)
        self.assertFalse(self.done.exists())
        self.assertIn("LANE tab opened", self.logs[0])

    def test_off_switch_and_lanes_not_listed(self):
        self.assertEqual(self.tab(lane_tabs=False), "off")
        self.assertEqual(self.tab(Task(lane="qwen")), "off")
        self.assertEqual(self.spawned, [])

    def test_codex_copilot_and_gemini_get_tabs_too(self):
        self.assertEqual(self.tab(Task(lane="codex")), "opened")
        self.assertIn("Codex: Fix the tray restart", self.spawned[0])
        self.assertEqual(self.tab(Task(lane="gemini")), "opened")

    def test_no_windows_terminal_falls_back_to_a_console_or_nothing(self):
        self.assertEqual(self.tab(which=lambda exe: None), "opened")
        self.assertNotEqual(self.spawned[0][0], "wt.exe")
        self.assertIn(str(HERE / "lane_tab.py"), self.spawned[0])
        self.assertEqual(self.tab(which=lambda exe: None, lane_tab_fallback_console=False), "failed")
        self.assertEqual(len(self.spawned), 1)

    def test_title_is_safe_for_a_wt_command_line_and_cut(self):
        t = visible.tab_title(Task(title='a; b "c" ' + "x" * 200), self.cfg)
        self.assertNotIn(";", t)
        self.assertNotIn('"', t)
        self.assertLessEqual(len(t), self.cfg["lane_tab_title_max"])

    def test_a_failing_launcher_never_raises(self):
        def boom(argv, env):
            raise OSError("no terminal")
        r = visible.lane_tab(Task(), self.cfg, log_path=self.log_path, done_path=self.done, timeout=1,
                             log=self.logs.append, spawn=boom, which=lambda e: "wt")
        self.assertEqual(r, "failed")
        self.assertIn("no terminal", self.logs[-1])

    def test_done_file_carries_the_reports_result(self):
        report = self.tmp / "r.md"
        report.write_text("RESULT: PARTIAL\nGATE: x\n", encoding="utf-8")
        visible.lane_tab_done(self.done, "ran", report)
        self.assertEqual(json.loads(self.done.read_text()), {"outcome": "ran", "result": "PARTIAL"})
        visible.lane_tab_done(self.done, "TIMEOUT", self.tmp / "missing.md")
        self.assertEqual(json.loads(self.done.read_text())["result"], "TIMEOUT")


# ---------------------------------------------------------------- the planner

CHARACTERISATION = {
    "made": [("TS-fix-the-tray.md", "auto", "claude"),
             ("TS-email-the-module-lead-about-week-5.md", "draft", "codex")],
    "logs": [
        "AUTOPILOT created TS-fix-the-tray.md lane=claude (fewest recent runs (claude 0, codex 0, "
        "copilot 0)) auto: repo-only, gate runnable; from inbox Atlas/Task Ideas.md line 4",
        "AUTOPILOT created TS-email-the-module-lead-about-week-5.md lane=codex (fewest recent runs "
        "(claude 1, codex 0, copilot 0)) draft: not shown to be repo-only (may send, spend, delete, sign in or act "
        "outside the repo); from inbox Atlas/Task Ideas.md line 5",
        "AUTOPILOT dropped inbox a2ef6a6a9cd3e719: not actionable (fake): Just a thought about colours",
        "AUTOPILOT held 'Tidy the board file': overlaps TS-fix-the-tray on atrium/board.py",
        "AUTOPILOT moved 2 Inbox line(s) to Turned into tasks: TS-fix-the-tray, "
        "TS-email-the-module-lead-about-week-5",
        "REFILL 2 task(s) from Atlas/Task Ideas.md",
    ],
    "entries": [
        ("created", "inbox", "Email the module lead about week 5",
         "draft: not shown to be repo-only (may send, spend, delete, sign in or act outside the repo)"),
        ("created", "inbox", "Fix the tray", "auto: repo-only, gate runnable"),
        ("dropped", "inbox", "Just a thought about colours", "not actionable (fake)"),
        ("held", "inbox", "Tidy the board file", "overlaps TS-fix-the-tray on atrium/board.py"),
    ],
}


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="autopilot-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.review, self.vault, self.repo = self.tmp / "repo" / ".review", self.tmp / "vault", self.tmp / "repo"
        self.review.mkdir(parents=True)
        shutil.copy(ROOT / ".review" / "TEMPLATE.md", self.review / "TEMPLATE.md")
        (self.vault / "Atlas").mkdir(parents=True)
        self.cfg = {**shipped(), "autopilot_gate": GATE, "autopilot_sources": ["inbox"]}
        # The goals source asks the real Claude planner: never from a test (atrium/test_autopilot_goals.py fakes it).
        self.cfg["autopilot_goals"] = {**self.cfg["autopilot_goals"], "on": False}
        from atrium import autopilot_goals
        never = mock.patch.object(autopilot_goals, "claude_ask", side_effect=AssertionError("real Claude planner"))
        never.start()
        self.addCleanup(never.stop)
        self.logs, self.calls = [], []
        self.state = {"tasks": {}, "lanes": {}}
        self.available = {"claude": None, "codex": None, "copilot": None}
        self.answers = {}  # text -> classifier answer (default: actionable, repo-only)

    def inbox(self, *lines, extra=""):
        (self.vault / "Atlas" / "Task Ideas.md").write_text(
            "# Task Ideas\n\n## Inbox\n" + "".join(f"- {l}\n" for l in lines) + "\n## Later\n- not this one\n" + extra,
            encoding="utf-8")

    def classify(self, c, cfg):
        self.calls.append(c)
        a = {"actionable": True, "repo_only": True, "bugfix": False, "title": "", "files": [], "why": "fake"}
        a.update(self.answers.get(c.text, {}))
        if isinstance(a.get("raise"), Exception):
            raise a["raise"]
        return a

    def refill(self, power=None, busy=None, files_of=None, **cfg):
        return AP.refill(cfg={**self.cfg, **cfg}, review=self.review, repo=self.repo, vault=self.vault,
                         state=self.state, available=self.available, power=power or {"ac": True}, busy=busy or {},
                         files_of=files_of or (lambda text: set()), log=self.logs.append, classify=self.classify,
                         at=AT)

    def known_gate(self):
        """A gate of a known shape (config unattended_gate_patterns) that gate_runnable() finds
        here: the venv python it names exists in the temp repo. GATE (python -c) is not one, so
        with it every task is a draft."""
        exe = self.repo / ".venv" / "Scripts" / "python.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("", encoding="utf-8")
        return [".venv\\Scripts\\python.exe scripts\\run_checks.py --fast"]

    def header(self, path, key):
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.startswith(key + ":"):
                return line.split(":", 1)[1].strip()
        return None

    def test_inbox_lines_become_tasks_through_new_task(self):
        self.inbox("Make the tray show the model name", "[x] already done thing")
        gate = self.known_gate()
        made = self.refill(autopilot_gate=gate)
        self.assertEqual(len(made), 1)
        text = made[0].read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Make the tray show the model name"))
        self.assertEqual(self.header(made[0], "Queue"), "auto")
        self.assertEqual(self.header(made[0], "From"), "autopilot")
        self.assertIn(gate[0], text)
        self.assertNotIn("not this one", "".join(c.text for c in self.calls))
        self.assertTrue(any(l.startswith("AUTOPILOT created") for l in self.logs))

    def test_not_repo_only_or_no_runnable_gate_stays_a_draft(self):
        self.inbox("Email the module lead about week 5", "Fix the tray")
        self.answers["Email the module lead about week 5"] = {"repo_only": False}
        made = self.refill(autopilot_gate=self.known_gate())
        self.assertEqual([self.header(p, "Queue") for p in made], ["draft", "auto"])
        self.assertIn("draft: not shown to be repo-only", " ".join(self.logs))
        for p in made:
            p.unlink()
        self.review.joinpath("autopilot.json").unlink()
        self.inbox("Email the module lead about week 5", "Fix the tray")  # picked lines moved to "Turned into tasks"
        made = self.refill(autopilot_gate=["no-such-program-xyz --fast"])
        self.assertEqual({self.header(p, "Queue") for p in made}, {"draft"})

    def test_model_failure_is_the_fallback_rule_and_a_draft(self):
        self.inbox("Fix the tray")
        self.answers["Fix the tray"] = {"raise": OSError("connection refused")}
        made = self.refill()
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        self.assertTrue(any("could not classify" in l for l in self.logs))

    def test_refill_characterisation_fixed_input(self):
        """Pins refill's whole observable output on one fixed input (written before the split into
        step helpers): the tasks, their queue/lane headers, the log lines and the ledger entries."""
        self.inbox("Fix the tray", "Email the module lead about week 5", "Just a thought about colours",
                   "Tidy the board file")
        self.answers["Email the module lead about week 5"] = {"repo_only": False}
        self.answers["Just a thought about colours"] = {"actionable": False}
        self.answers["Tidy the board file"] = {"files": ["atrium/board.py"]}
        self.answers["Fix the tray"] = {"files": ["atrium/board.py"]}
        made = self.refill(autopilot_gate=self.known_gate())
        ledger = AP.load_ledger(self.review)
        got = {
            "made": [(p.name, self.header(p, "Queue"), self.header(p, "Lane")) for p in made],
            "logs": [l for l in self.logs],
            "entries": sorted((e["status"], e["source"], e["text"], e["why"]) for e in ledger["entries"]),
        }
        stamp = lambda x: re.sub(r"\d{4}-\d\d-\d\dT\d{4}-", "TS-", x)  # new_task stamps the real clock
        got = {"made": [tuple(map(stamp, m)) for m in got["made"]], "logs": [stamp(l) for l in got["logs"]],
               "entries": sorted(tuple(map(stamp, e)) for e in got["entries"])}
        self.assertEqual(got, CHARACTERISATION)

    def test_not_actionable_is_dropped_once(self):
        self.inbox("Just a thought about colours")
        self.answers["Just a thought about colours"] = {"actionable": False}
        self.assertEqual(self.refill(), [])
        self.assertTrue(any(l.startswith("AUTOPILOT dropped") for l in self.logs))
        self.calls.clear()
        self.refill()
        self.assertEqual(self.calls, [])  # decided: not asked again

    def test_drafts_do_not_use_up_the_auto_cap(self):
        """12 Dec 2026: 8 drafts filled the day's cap and the planner stopped making runnable work."""
        drafts = [f"Email person {i}" for i in range(4)]
        for d in drafts:
            self.answers[d] = {"repo_only": False}
        self.inbox(*drafts)
        made = self.refill(autopilot_max_per_hour=2, autopilot_max_per_day=2, autopilot_max_per_refill=10)
        self.assertEqual(len(made), 4)  # all drafts: none counted against the auto caps
        self.inbox(*drafts, "Fix the tray", "Speed up the tests")
        made = self.refill(autopilot_max_per_hour=2, autopilot_max_per_day=2, autopilot_max_per_refill=10,
                           autopilot_gate=self.known_gate())
        self.assertEqual(len(made), 2)  # the two auto tasks still fit
        self.assertTrue(all("Queue: auto" in Path(m).read_text(encoding="utf-8") for m in made))

    def test_drafts_have_their_own_daily_cap(self):
        drafts = [f"Email person {i}" for i in range(5)]
        for d in drafts:
            self.answers[d] = {"repo_only": False}
        self.inbox(*drafts)
        made = self.refill(autopilot_max_drafts_per_day=3, autopilot_max_per_refill=10)
        self.assertEqual(len(made), 3)
        self.assertTrue(any("draft cap reached" in l for l in self.logs), self.logs)

    def test_counting_drafts_again_is_one_switch(self):
        drafts = [f"Email person {i}" for i in range(3)]
        for d in drafts:
            self.answers[d] = {"repo_only": False}
        self.inbox(*drafts)
        made = self.refill(autopilot_cap_counts_drafts=True, autopilot_max_per_hour=2, autopilot_max_per_refill=10)
        self.assertEqual(len(made), 2)  # the old behaviour

    def test_caps_per_hour_then_one_skip_line(self):
        self.inbox("one", "two", "three")
        caps = {"autopilot_max_per_hour": 2, "autopilot_cap_counts_drafts": True}  # these are drafts here (no known gate)
        self.assertEqual(len(self.refill(**caps)), 2)
        self.logs.clear()
        self.assertEqual(self.refill(**caps), [])
        self.assertEqual(self.refill(**caps), [])
        skips = [l for l in self.logs if l.startswith("AUTOPILOT skip")]
        self.assertEqual(len(skips), 1, self.logs)  # the reason did not change: logged once
        self.assertIn("cap reached (hour", skips[0])

    def test_never_recreates_the_same_line_or_an_open_title(self):
        self.inbox("Fix the tray")
        self.assertEqual(len(self.refill()), 1)
        self.assertEqual(self.refill(), [])  # same line already decided
        self.review.joinpath("autopilot.json").unlink()
        self.inbox("Fix the tray")  # written again (the picked line moved to "Turned into tasks")
        self.assertEqual(self.refill(), [])  # ledger gone: the open task's Source-Key: still stops it
        # ...and with no Source-Key: line either (a task written before 16 Dec), its title does.
        self.review.joinpath("autopilot.json").unlink()
        task = next((self.review / "queue").glob("*.md"))
        task.write_text("".join(l for l in task.read_text(encoding="utf-8").splitlines(True)
                                if not l.startswith("Source-Key:")), encoding="utf-8")
        self.assertEqual(self.refill(), [])
        self.assertTrue(any("not re-created" in l for l in self.logs))

    def test_battery_and_no_allowance_skip(self):
        self.inbox("Fix the tray")
        self.assertEqual(self.refill(power={"ac": False}), [])
        self.assertIn("AUTOPILOT skip: on battery", self.logs)
        self.available = {"claude": "limited until 15:00", "codex": "limited until 16:00", "copilot": "not installed"}
        self.assertEqual(self.refill(), [])
        self.assertIn("no lane has allowance", self.logs[-1])
        self.assertEqual(self.calls, [])

    def test_work_is_spread_over_lanes_with_the_fewest_recent_runs(self):
        end = (AT - dt.timedelta(hours=1)).isoformat()
        self.state["tasks"] = {"a": {"history": [{"lane": "claude", "end": end}, {"lane": "claude", "end": end},
                                                 {"lane": "codex", "end": end}]}}
        self.inbox("first", "second", "third")
        made = self.refill(autopilot_max_per_hour=5)
        self.assertEqual([self.header(p, "Lane") for p in made], ["copilot", "codex", "copilot"])
        self.available["copilot"] = "limited until 15:00"
        self.review.joinpath("autopilot.json").unlink()
        for p in made:
            p.unlink()
        self.inbox("first", "second", "third")  # picked lines moved to "Turned into tasks"
        # claude 2, codex 1: codex, then a tie (2-2) goes to the first in config order, claude
        self.assertEqual([self.header(p, "Lane") for p in self.refill(autopilot_max_per_hour=5)],
                         ["codex", "claude", "codex"])

    def test_a_bug_fix_goes_to_claude_whatever_the_balance_says(self):
        end = (AT - dt.timedelta(hours=1)).isoformat()
        self.state["tasks"] = {"a": {"history": [{"lane": "claude", "end": end}] * 5}}
        self.inbox("The tray crashes on start with a traceback")
        self.answers["The tray crashes on start with a traceback"] = {"bugfix": True}
        made = self.refill()
        self.assertEqual(self.header(made[0], "Lane"), "claude")
        self.assertEqual(self.header(made[0], "Kind"), "bugfix")
        self.assertTrue(any("claude: bug fix" in l for l in self.logs))

    def test_a_bug_fix_falls_back_when_claude_is_limited(self):
        self.available["claude"] = "limited until 15:00"
        self.inbox("The tray crashes")
        self.answers["The tray crashes"] = {"bugfix": True}
        made = self.refill()
        self.assertEqual(self.header(made[0], "Lane"), "codex")
        self.assertTrue(any("a bug fix, but claude is limited" in l for l in self.logs))

    def test_never_two_tasks_on_the_same_files(self):
        self.inbox("Change runner.py timeouts", "Change runner.py logging", "Touch tray.py")
        files = {"Change runner.py timeouts": ["orchestra/runner.py"], "Change runner.py logging": ["orchestra/runner.py"],
                 "Touch tray.py": ["tray.py"]}
        for k, v in files.items():
            self.answers[k] = {"files": v}
        made = self.refill(busy={"2026-11-09T1000-running": {"tray.py"}})
        self.assertEqual([p.read_text(encoding="utf-8").splitlines()[0] for p in made], ["# Change runner.py timeouts"])
        held = [l for l in self.logs if l.startswith("AUTOPILOT held")]
        self.assertEqual(len(held), 2)
        self.logs.clear()
        asked = len(self.calls)
        self.refill(busy={"2026-11-09T1000-running": {"tray.py"}, made[0].stem: {"orchestra/runner.py"}})
        self.assertFalse([l for l in self.logs if l.startswith("AUTOPILOT held")])  # same reason: not logged again
        self.assertEqual(len(self.calls), asked)  # a held one keeps its reading: the model isn't asked again

    def test_files_named_in_the_text_count_too(self):
        self.inbox("Edit tray.py")
        made = self.refill(busy={"x": {"tray.py"}}, files_of=lambda text: {"tray.py"} if "tray.py" in text else set())
        self.assertEqual(made, [])

    def test_report_follow_ups_and_bug_fixes_from_partial_reports(self):
        day = self.review / "archive" / AT.date().isoformat()
        day.mkdir(parents=True)
        (day / "2026-11-09T0900-a.report.md").write_text(
            "RESULT: PASS\nGATE: x\nHUMAN: none\nPREMISE: right\nDONE:\n- did it\nNOT DONE:\n- the README section\n"
            "ODD:\n- none\nCOMMITS: abc\n", encoding="utf-8")
        parked = self.review / "parked"
        parked.mkdir()
        (parked / "2026-11-08T0900-b.report.md").write_text(
            "RESULT: FAIL\nGATE: x\nNOT DONE:\n- the failing test in test_tray\nODD:\n- the gate took 40 min\n",
            encoding="utf-8")
        old = self.review / "archive" / "2026-10-01"
        old.mkdir()
        (old / "x.report.md").write_text("RESULT: FAIL\nNOT DONE:\n- ancient\n", encoding="utf-8")
        # The report sources themselves (shipped: switched off by autopilot_sources_off, below).
        cfg = {**self.cfg, "autopilot_sources": ["not_done", "odd"], "autopilot_sources_off": []}
        cands = AP.candidates(cfg=cfg, review=self.review, vault=None, state={}, at=AT)
        got = {(c.source, c.text, c.bugfix) for c in cands}
        self.assertEqual(got, {("not_done", "the README section", False),
                               ("not_done", "the failing test in test_tray", True),
                               ("odd", "the gate took 40 min", False)})
        # autopilot_sources_off takes a source out without editing autopilot_sources.
        only = AP.candidates(cfg={**cfg, "autopilot_sources_off": ["odd"]}, review=self.review, vault=None,
                             state={}, at=AT)
        self.assertEqual({c.source for c in only}, {"not_done"})
        # Shipped: no blind task per report line or park reason (.review/README.md: "tasks generated from
        # log errors" were not copied); a PARTIAL / TIMEOUT report gets one follow-up with its facts instead
        # (followups, task 2026-12-16T0001), and hot.md "Active right now" is status, not tasks.
        ship = {**shipped(), "autopilot_repo_docs": {}}
        self.assertEqual(set(ship["autopilot_sources"]) - set(ship["autopilot_sources_off"]),
                         {"projects", "inbox", "plans", "followups", "repo_plans", "next_steps", "waiting",
                          "sessions", "vault_ideas", "goals", "maintenance"})
        (parked / "2026-11-08T0900-b.md").write_text("# B\n", encoding="utf-8")
        (parked / "2026-11-08T0900-b.why.txt").write_text("2026-11-08T09:30:00 FAIL: see report\n", encoding="utf-8")
        self.assertEqual(AP.candidates(cfg={**ship, "autopilot_report_days": cfg["autopilot_report_days"],
                                            "autopilot_maintenance_jobs": []},  # reports only here (MaintenanceTest)
                                       review=self.review, vault=None, state={}, at=AT), [])

    def test_parked_tasks_but_not_those_waiting_on_chuen(self):
        parked = self.review / "parked"
        parked.mkdir()
        for slug, why, last in (("p1", "PARTIAL: a blind re-run won't change it", "PARTIAL"),
                                ("p2", "waiting on Chuen: sign in to KEATS", "PASS"),
                                ("p3", "integration: conflict in runner.py", "PASS")):
            (parked / f"{slug}.md").write_text(f"# Task {slug}\nQueue: auto\n", encoding="utf-8")
            (parked / f"{slug}.why.txt").write_text(f"2026-11-09T10:00:00 {why}\nTo run it again: ...\n", encoding="utf-8")
            self.state["tasks"][slug] = {"last_result": last}
        cands = AP.from_parked(self.review, self.state, self.cfg)
        self.assertEqual([(c.origin, c.bugfix) for c in cands], [("p1", True), ("p3", True)])
        self.assertTrue(cands[0].text.startswith("Task p1: PARTIAL"))

    def test_waiting_items_skip_orchestras_own_block(self):
        (self.vault / "hot.md").write_text(
            "# hot\n\n## Waiting on Chuen\n- Decide the tray icon colour\n<!-- orchestra:waiting -->\n"
            "- Parked \"x\": y\n<!-- /orchestra:waiting -->\n\n## Active right now\n- other\n", encoding="utf-8")
        cands = AP.from_waiting(self.vault, self.cfg)
        self.assertEqual([c.text for c in cands], ["Decide the tray icon colour"])

    # The three hot.md lines of 13 Nov 2026 the model called repo-only, with the titles it gave them.
    WAITING_13_NOV = {
        "Bergeles email draft is in KCL Outlook: check the Plexus and '12 ball joints' lines, attach CV, "
        "Send. Reply to Dr Gionfrida (start date + length).": "Send Bergeles email draft",
        "Atrium hub refresh scheduled task is off (I can't switch it on): turn it on, hourly, in the "
        "Claude app's scheduled tasks.": "Enable Atrium hub refresh scheduled task in Claude",
        "Say yes to register the hourly \"Denisse Atrium Digest\" Windows task (built and merged 8 Nov; "
        "`.venv\\Scripts\\python.exe atrium\\install_digest.py --register`) registered (task exists, Ready)":
            "Unregister the hourly Denisse Atrium Digest Windows task",
    }
    PLAIN = "fix the flaky test in orchestra/test_power.py"

    def waiting(self, *lines):
        (self.vault / "hot.md").write_text("# hot\n\n## Waiting on Chuen\n" + "".join(f"- {l}\n" for l in lines)
                                           + "\n## Active right now\n- other\n", encoding="utf-8")

    # What the model names as the outside action for each, under the rule in the classify prompt.
    ACTIONS_13_NOV = ["send the Bergeles email", "turn on a scheduled task in the Claude app",
                      "unregister a Windows scheduled task"]

    def test_the_13_nov_waiting_items_are_drafts_when_the_model_names_the_action(self):
        self.waiting(*self.WAITING_13_NOV)
        for (text, title), action in zip(self.WAITING_13_NOV.items(), self.ACTIONS_13_NOV):  # the third names a repo file
            self.answers[text] = {"repo_only": True, "title": title, "outside_action": action,
                                  "files": ["atrium/install_digest.py"] if "install_digest" in text else []}
        (self.repo / "atrium").mkdir(parents=True)
        (self.repo / "atrium" / "install_digest.py").write_text("", encoding="utf-8")
        made = self.refill(autopilot_sources=["waiting"], autopilot_waiting_source=True, autopilot_max_per_hour=3)
        self.assertEqual(len(made), 3)
        self.assertEqual([self.header(p, "Queue") for p in made], ["draft"] * 3)
        bodies = [p.read_text(encoding="utf-8") for p in made]
        for body, action in zip(bodies, self.ACTIONS_13_NOV):
            self.assertIn(f"draft: would {action} (outside the repo, as Chuen", body)
        self.assertFalse(any("auto: repo-only" in l for l in self.logs))

    def test_a_plain_code_item_is_still_auto(self):
        (self.repo / "orchestra").mkdir(parents=True)
        (self.repo / "orchestra" / "test_power.py").write_text("", encoding="utf-8")
        self.inbox(self.PLAIN)
        gate = self.known_gate()  # auto needs a guarded lane and a gate of a known shape (O5)
        self.assertEqual([self.header(p, "Queue") for p in self.refill(autopilot_gate=gate)], ["auto"])
        # From hot.md too, when it names a file that is in the repo...
        self.review.joinpath("autopilot.json").unlink()
        for p in (self.review / "queue").glob("*.md"):
            p.unlink()
        self.waiting(self.PLAIN)
        files_of = lambda text: {"orchestra/test_power.py"} if "test_power.py" in text else set()
        self.assertEqual([self.header(p, "Queue") for p in self.refill(autopilot_sources=["waiting"], autopilot_waiting_source=True,
                                                                       autopilot_gate=gate, files_of=files_of)], ["auto"])

    def test_a_waiting_item_naming_no_repo_file_is_a_draft(self):
        self.waiting("Decide the tray icon colour")
        made = self.refill(autopilot_sources=["waiting"], autopilot_waiting_source=True)
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        self.assertIn("Chuen's own action", made[0].read_text(encoding="utf-8"))

    # Repo work whose words the old cue list ('message', 'cv', 'vault', 'settings', 'post') made a draft.
    KEYWORD_ONLY = ["Fix the message parser in brain.py", "Make the CV link check in orchestra/test_power.py pass",
                    "Add a vault_dir setting to the post-merge summary"]

    def test_keyword_only_text_no_longer_forces_a_draft(self):
        """Task 2026-12-16T0001: the keyword list is gone; the model judges the actions."""
        self.assertNotIn("autopilot_acts_as_chuen", shipped())
        self.assertNotIn("autopilot_acts_as_chuen", shipped("config_defaults.json"))
        self.inbox(*self.KEYWORD_ONLY)
        made = self.refill(autopilot_gate=self.known_gate(), autopilot_max_per_hour=5)
        self.assertEqual([self.header(p, "Queue") for p in made], ["auto"] * 3)
        for empty in ("", "none", "  ", "n/a"):
            self.assertIsNone(AP.acts_as_chuen({"outside_action": empty}, self.cfg))

    def test_the_outside_kind_decides_when_the_reading_gives_one(self):
        """19 Dec 2026: in-repo work written as outside_action made 29 of 44 drafts."""
        key, kinds = self.cfg["autopilot_outside_kind_key"], self.cfg["autopilot_outside_kinds"]
        self.assertIsNone(AP.acts_as_chuen({"outside_action": "update repo files", key: "none"}, self.cfg))
        self.assertIn("send the Bergeles email",
                      AP.acts_as_chuen({"outside_action": "send the Bergeles email", key: kinds[0]}, self.cfg))
        self.assertTrue(AP.acts_as_chuen({"outside_action": "", key: kinds[0]}, self.cfg), "a listed kind alone drafts")
        # a kind off the list is unsure: the free text decides, as before
        self.assertTrue(AP.acts_as_chuen({"outside_action": "email the professor", key: "email"}, self.cfg))
        self.assertIsNone(AP.acts_as_chuen({"outside_action": "", key: "email"}, self.cfg))
        self.assertIn("{kinds}", self.cfg["autopilot_classify_prompt"])
        self.assertIn(key, self.cfg["autopilot_classify_example"])

    def test_a_real_outbound_action_is_still_a_draft(self):
        self.inbox("Send the Bergeles email", "Post the demo video to LinkedIn")
        self.answers["Send the Bergeles email"] = {"repo_only": True, "outside_action": "send the Bergeles email"}
        self.answers["Post the demo video to LinkedIn"] = {"repo_only": True, "outside_action": "post a video on LinkedIn"}
        made = self.refill(autopilot_gate=self.known_gate(), autopilot_max_per_hour=5)
        self.assertEqual([self.header(p, "Queue") for p in made], ["draft", "draft"])
        self.assertIn("draft: would send the Bergeles email (outside the repo", made[0].read_text(encoding="utf-8"))
        self.assertTrue(any("would post a video on LinkedIn" in l for l in self.logs))
        # The rule the model judges by is config, in both classify prompts.
        for prompt in (self.cfg["autopilot_classify_prompt"], self.cfg["autopilot_classify_prompt_by_source"]["plans"]):
            self.assertIn("outside_action:", prompt)
            self.assertIn("words alone do not count", prompt)

    # Lines of hot.md "Waiting on Chuen" on 15 Nov 2026 that became tasks on 14-15 Nov though done.
    STRUCK = ["~~Send the UROP emails (Ang, Ning Xi, Burdet): drafts in the Claude doc~~ sent (Chuen, 10 Nov)",
              "~~Sign in to Claude Code again~~ done 3 Nov 22:15",
              "~~Check Google's 4 Nov security alert: OpenAI was given access~~ confirmed it was him, 5 Nov",
              "<del>Check the new lesson time</del> Tue 17:00"]

    def test_a_struck_through_line_is_never_a_source(self):
        self.inbox(*self.STRUCK, "Fix the tray")
        made = self.refill(autopilot_max_per_hour=5)
        self.assertEqual([p.read_text(encoding="utf-8").splitlines()[0] for p in made], ["# Fix the tray"])
        self.assertEqual([c.text for c in self.calls], ["Fix the tray"])  # the model is not even asked
        # From hot.md too, with the waiting source switched on.
        self.waiting(*self.STRUCK, "Decide the tray icon colour")
        self.assertEqual([c.text for c in AP.from_waiting(self.vault, self.cfg)], ["Decide the tray icon colour"])
        # A strike inside the line is an edit, not done; the markers are config.
        self.assertFalse(AP.is_done("Call the lab ~~Tuesday~~ Wednesday", self.cfg))
        self.assertFalse(AP.is_done(self.STRUCK[0], {**self.cfg, "autopilot_struck_open": []}))

    # The source lines of the five drafts the planner wrote 15 Nov 03:18-05:24 (task 2026-11-16T0209).
    STRUCK_15_NOV = [
        "~~Press Ctrl+Alt+D with another app in front after restarting the Denisse tray: the new global hotkey "
        "should open her chat with the caret in the input (not tested live).~~ tested (Chuen, 10 Nov)",
        "~~Check Google's 2 Nov 21:19 security alert (new sign-in on an Apple iPhone) was you.~~ his iPhone, confirmed 5 Nov",
        "~~Preply: Abdullah rescheduled the engineering lesson (forwarded by Linda, 2 Nov); check the new time.~~ "
        "lesson was Mon 2 Nov 10:30, past",
        "~~Keep the laptop on mains power until Wed 4 Nov 18:00; Orchestra starts no new work on battery.~~ "
        "sprint ended 4 Nov 18:00",
        "~~In Claude's account settings, make sure paid extra usage beyond the Max plan is off (only you can "
        "check).~~ off, confirmed 5 Nov",
    ]

    def test_one_open_and_struck_waiting_items_give_exactly_one_candidate(self):
        self.waiting(self.STRUCK_15_NOV[1], "Decide the tray icon colour")
        self.assertEqual([c.text for c in AP.from_waiting(self.vault, self.cfg)], ["Decide the tray icon colour"])
        self.waiting(*self.STRUCK_15_NOV, "Decide the tray icon colour")
        self.assertEqual([c.text for c in AP.from_waiting(self.vault, self.cfg)], ["Decide the tray icon colour"])
        made = self.refill(autopilot_sources=["waiting"], autopilot_waiting_source=True, autopilot_max_per_hour=6)
        self.assertEqual([c.text for c in self.calls], ["Decide the tray icon colour"])  # the model is not asked
        self.assertEqual(len(made), 1)

    def live_lists(self):
        """A fake vault: hot.md Active right now, Projects overview's two sections (one heading
        with a suffix), the Task Ideas Inbox, each with lines to skip."""
        (self.vault / "hot.md").write_text(
            "# Hot\n\n## Active right now\n- Make the tray show the model name\n"
            "- ~~2026-10-31 Orchestra task loop built~~ (struck 11 Dec)\n"
            "- Send the follow-up email to the lab\n\n## Waiting on Chuen\n- Not from here\n", encoding="utf-8")
        (self.vault / "Atlas" / "Projects").mkdir(parents=True)
        (self.vault / "Atlas" / "Projects" / "Projects overview.md").write_text(
            "# Projects overview\n\n## Needs you this week\n- ~~**CAB coursework**: due Thu~~ Submitted.\n"
            "- Fix the game mode resume in orchestra\n\n## Code projects\n- not a source\n\n"
            "## Orchestra tidy (waiting on your yes)\n- Make the tray show the model name\n"
            "- Add a stale-worktree report to orchestra status\n", encoding="utf-8")
        self.inbox("Rename the tray menu")

    def test_live_lists_are_read_in_order_with_their_note_and_line(self):
        self.live_lists()
        # hot_active is off as shipped since 16 Dec (status lines); switched on here to test the reading.
        cfg = {**self.cfg, "autopilot_sources": ["inbox", "hot_active", "projects"], "autopilot_sources_off": []}
        got = [(c.source, c.where, c.text) for c in AP.candidates(cfg=cfg, review=self.review, vault=self.vault,
                                                                   state={}, at=AT)]
        ov = "Atlas/Projects/Projects overview.md"
        self.assertEqual(got, [
            ("inbox", "Atlas/Task Ideas.md line 4", "Rename the tray menu"),
            ("hot_active", "hot.md line 4", "Make the tray show the model name"),
            ("hot_active", "hot.md line 6", "Send the follow-up email to the lab"),
            ("projects", f"{ov} line 5", "Fix the game mode resume in orchestra"),
            ("projects", f"{ov} line 11", "Make the tray show the model name"),
            ("projects", f"{ov} line 12", "Add a stale-worktree report to orchestra status")])

    def test_struck_duplicate_and_send_as_chuen_lines_are_skipped(self):
        self.live_lists()
        gate = self.known_gate()
        # Already queued under another title but the same file slug; and archived 3 days ago.
        (self.review / "queue").mkdir(parents=True, exist_ok=True)
        (self.review / "queue" / "2026-11-08T0900-fix-the-game-mode-resume-in-orchestra.md").write_text(
            "# Fix the game-mode resume in Orchestra!\nQueue: draft\n", encoding="utf-8")
        old = self.review / "archive" / "2026-11-06"
        old.mkdir(parents=True)
        (old / "2026-11-06T1000-rename-the-tray-menu.md").write_text("# Rename tray menu (old)\n", encoding="utf-8")
        # A live-list line is Queue: auto only when it names a real repo file (autopilot_chuen_sources).
        (self.repo / "orchestra").mkdir(parents=True)
        for t, f in (("Make the tray show the model name", "tray.py"),
                     ("Add a stale-worktree report to orchestra status", "orchestra/status.py"),
                     ("Send the follow-up email to the lab", "orchestra/mail.py")):
            (self.repo / f).write_text("", encoding="utf-8")
            self.answers[t] = {"files": [f]}
        self.answers["Send the follow-up email to the lab"]["outside_action"] = "send an email to the lab"
        made = self.refill(autopilot_sources=["hot_active", "projects", "inbox"], autopilot_sources_off=[], autopilot_gate=gate,
                           autopilot_max_per_hour=9, autopilot_max_per_day=9, autopilot_max_per_refill=9,
                           files_of=lambda text: set())
        texts = [c.text for c in self.calls]
        self.assertNotIn("Orchestra task loop built", " ".join(texts))  # struck through
        self.assertNotIn("CAB coursework", " ".join(texts))
        heads = {p.read_text(encoding="utf-8").splitlines()[0]: self.header(p, "Queue") for p in made}
        # The duplicate line (same title twice) is written once; the queued and archived ones not again.
        self.assertEqual(heads, {"# Make the tray show the model name": "auto",
                                 "# Send the follow-up email to the lab": "draft",
                                 "# Add a stale-worktree report to orchestra status": "auto"})
        self.assertTrue(any("not re-created 'Fix the game mode resume in orchestra'" in l for l in self.logs))
        self.assertTrue(any("not re-created 'Rename the tray menu'" in l for l in self.logs))
        self.assertTrue(any("would send an email to the lab" in l for l in self.logs))
        for p in made:
            self.assertIn("\nSource: autopilot (", p.read_text(encoding="utf-8"))
        self.assertEqual(sum(l.startswith("REFILL ") for l in self.logs), 1)
        self.assertIn("REFILL 3 task(s) from hot.md, Atlas/Projects/Projects overview.md", self.logs)

    def test_a_vault_only_edit_is_not_an_action_as_chuen(self):
        """No outside action, so no 'as Chuen' draft; it is still not repo-only (a lane cannot write
        outside its worktree), so it waits as a draft for that reason alone."""
        self.inbox("Update hot.md with the new lesson time")
        self.answers["Update hot.md with the new lesson time"] = {"repo_only": False, "outside_action": ""}
        made = self.refill(autopilot_gate=self.known_gate())
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        self.assertFalse(any("as Chuen" in l for l in self.logs), self.logs)
        self.assertTrue(any("not shown to be repo-only" in l for l in self.logs))

    def test_no_model_answer_holds_a_live_list_line_and_asks_again(self):
        (self.vault / "hot.md").write_text("## Active right now\n- Fix the tray\n", encoding="utf-8")
        self.answers["Fix the tray"] = {"raise": OSError("connection refused")}
        self.assertEqual(self.refill(autopilot_sources=["hot_active"], autopilot_sources_off=[]), [])
        self.assertTrue(any("held hot_active hot.md line 2" in l for l in self.logs))
        self.answers.clear()
        made = self.refill(autopilot_sources=["hot_active"], autopilot_sources_off=[], autopilot_gate=self.known_gate())
        self.assertEqual(len(made), 1)
        self.assertEqual(len(self.calls), 2)

    def test_refill_settings_are_config_and_match_the_defaults(self):
        cfg, defaults = shipped(), shipped("config_defaults.json")
        for k in ("autopilot_empty_ticks", "autopilot_vault_lists", "autopilot_sources", "autopilot_dedupe_days",
                  "autopilot_max_per_refill", "autopilot_fallback_hold", "autopilot_source_line",
                  "autopilot_refill_log"):
            self.assertIn(k, cfg)
            self.assertEqual(cfg[k], defaults[k], k)
        # The Inbox first (task 2026-12-16T1340: every idea found lands there; Chuen's own lines lead).
        self.assertEqual(cfg["autopilot_sources"][:3], ["inbox", "projects", "plans"])
        self.assertIn("hot_active", cfg["autopilot_sources_off"])  # status lines, not tasks (16 Dec 2026)
        self.assertEqual(cfg["autopilot_vault_lists"]["projects"]["sections"], ["Needs you this week", "Orchestra tidy"])
        self.assertGreaterEqual(int(cfg["autopilot_empty_ticks"]), 1)

    def test_a_done_marker_line_is_never_a_source(self):
        done = ["✅ Rename the tray menu", "Rename the tray menu ✔️", "DONE: rename the tray menu",
                "Rename the tray menu (done 12 Nov)", "Rename the tray menu [done]"]
        self.inbox(*done, "Make sure the tray restart is done right")
        made = self.refill(autopilot_max_per_hour=5)
        self.assertEqual([c.text for c in self.calls], ["Make sure the tray restart is done right"])
        self.assertEqual(len(made), 1)
        # Read from config: no markers, and the same lines are candidates again; a bad one is ignored.
        cfg = {**self.cfg, "autopilot_done_markers": ["(", r"\bfinished\b"]}
        self.assertFalse(any(AP.is_done(d, cfg) for d in done))
        self.assertTrue(AP.is_done("finished the tray menu", cfg))

    def test_the_waiting_source_is_off_as_shipped_and_the_inbox_still_works(self):
        self.assertIs(shipped()["autopilot_waiting_source"], False)
        self.assertIn("waiting", shipped()["autopilot_sources"])  # the list is untouched; the switch decides
        self.waiting("Check the new engineering lesson time", "In Claude's account settings, check paid extra usage is off",
                     self.PLAIN)
        self.inbox("Fix the tray")
        made = self.refill(autopilot_sources=list(shipped()["autopilot_sources"]), autopilot_max_per_hour=5,
                           autopilot_repo_docs={}, autopilot_maintenance_jobs=[])  # vault sources only (MaintenanceTest)
        # Neither hot.md "Active right now" (status, off since 16 Dec: its "- other") nor Waiting on Chuen.
        self.assertEqual([p.read_text(encoding="utf-8").splitlines()[0] for p in made], ["# Fix the tray"])
        self.assertEqual({c.source for c in self.calls}, {"inbox"})
        ship = {**shipped(), "autopilot_repo_docs": {}}
        self.assertNotIn("waiting", {c.source for c in AP.candidates(cfg=ship, review=self.review,
                                                                    vault=self.vault, state={}, at=AT)})
        # Switched on, hot.md is read again.
        on = AP.candidates(cfg={**ship, "autopilot_waiting_source": True}, review=self.review,
                           vault=self.vault, state={}, at=AT)
        self.assertEqual([c.text for c in on if c.source == "waiting"][0], "Check the new engineering lesson time")

    def test_an_archived_task_or_draft_with_the_same_title_is_not_rewritten(self):
        self.inbox("Check new engineering lesson time")
        recent = self.review / "archive" / "closed-2026-11-08"
        recent.mkdir(parents=True)
        (recent / "2026-11-05T0422-check-new-engineering-lesson-time.md").write_text(
            "# Check new engineering lesson time\nQueue: draft\n", encoding="utf-8")
        (recent / "2026-11-05T0422-check-new-engineering-lesson-time.report.md").write_text(
            "# Check new engineering lesson time\n", encoding="utf-8")
        self.assertEqual(self.refill(), [])
        self.assertTrue(any("not re-created" in l and "check-new-engineering" in l for l in self.logs), self.logs)
        found = AP.archived_same_title("Check new engineering lesson time", self.review, self.cfg, AT)
        self.assertEqual([p.name for p in found], ["2026-11-05T0422-check-new-engineering-lesson-time.md"])
        # Older than autopilot_dedupe_days: written again.
        self.assertEqual(AP.archived_same_title("Check new engineering lesson time", self.review,
                                                {**self.cfg, "autopilot_dedupe_days": 0}, AT), [])
        # The window is autopilot_dedupe_days back from the planner's own clock, not new_task's fixed
        # 14 days from today: a 30-day setting still sees a task archived 20 days before.
        shutil.rmtree(recent)
        old = self.review / "archive" / (AT - dt.timedelta(days=20)).date().isoformat()
        old.mkdir()
        (old / "2026-10-20T0422-check-new-engineering-lesson-time.md").write_text(
            "# Check new engineering lesson time\nQueue: draft\n", encoding="utf-8")
        self.review.joinpath("autopilot.json").unlink()
        self.assertEqual(len(self.refill(autopilot_dedupe_days=30)), 0)
        self.review.joinpath("autopilot.json").unlink()
        self.assertEqual(len(self.refill(autopilot_dedupe_days=14)), 1)

    def test_off_switch(self):
        self.inbox("Fix the tray")
        self.assertEqual(self.refill(autopilot=False), [])
        self.assertEqual(self.logs, [])

    # --- unattended only on a guarded lane with a known gate (audit 10 Nov 2026, O5)

    def test_an_auto_task_for_an_unguarded_lane_goes_to_a_guarded_one(self):
        end = (AT - dt.timedelta(hours=1)).isoformat()
        self.state["tasks"] = {"a": {"history": [{"lane": "claude", "end": end}] * 3}}  # codex has fewest
        self.inbox("Fix the tray")
        made = self.refill(autopilot_gate=self.known_gate())
        self.assertEqual(self.header(made[0], "Lane"), "claude")
        self.assertEqual(self.header(made[0], "Queue"), "auto")
        line = next(l for l in self.logs if l.startswith("AUTOPILOT created"))
        self.assertIn("guarded lane claude, not codex", line)

    def test_no_guarded_lane_with_allowance_writes_a_draft(self):
        self.available["claude"] = "limited until 15:00"
        self.inbox("Fix the tray")
        made = self.refill(autopilot_gate=self.known_gate())
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        self.assertNotEqual(self.header(made[0], "Lane"), "claude")
        line = next(l for l in self.logs if l.startswith("AUTOPILOT created"))
        self.assertIn("draft: from autopilot: lane", line)
        self.assertIn("is not guarded", line)

    def test_a_gate_not_of_a_known_shape_writes_a_draft(self):
        self.inbox("Fix the tray")
        made = self.refill()  # GATE: python -c "pass", runnable but not a known shape
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        line = next(l for l in self.logs if l.startswith("AUTOPILOT created"))
        self.assertIn("not of a known shape", line)

    def test_new_task_refuses_even_if_the_planner_did_not(self):
        # create() is the one place every writer goes through: a planner that skipped the
        # check (here: guarded_choice patched to wave it through) still gets a draft.
        self.inbox("Fix the tray")
        with mock.patch.object(AP, "guarded_choice", lambda lane, gate, available, cfg: (lane, None)):
            made = self.refill(autopilot_lanes=["codex"], autopilot_gate=self.known_gate())
        self.assertEqual(self.header(made[0], "Lane"), "codex")
        self.assertEqual(self.header(made[0], "Queue"), "draft")

    SPEC = {"goal": "The tray is fixed.", "done_when": "the gate passes", "files": ["tray.py"], "gate": [],
            "risks": [], "decisions": [], "question": ""}

    def last_planner_try(self):
        """No planner answer files a draft only on the last try (atrium/test_autopilot_retry.py has the
        tries before it, held and planned again next refill): make this refill that last try."""
        self.cfg["autopilot_spec"] = {**self.cfg["autopilot_spec"], "max_planner_retries": 1}

    def gpu_busy_refill(self, claude, spec=None):
        """A refill with the GPU busy: the local model must not be asked; `claude` is the Claude
        planner's classify answer and `spec(prompt, cfg)` its spec answer (default SPEC). Never a
        real `claude -p`."""
        from atrium import autopilot_review

        def no_model(c, cfg):
            raise AssertionError("the model must not be called while the GPU is busy")
        busy = mock.patch.object(AP, "gpu_busy", lambda repo, cfg: "the GPU is 80% busy (limit 60%)")
        self.spec_prompts = []

        def spec_ask(prompt, cfg):
            self.spec_prompts.append(prompt)
            return spec(prompt, cfg) if spec else dict(self.SPEC)

        def no_claude(*a, **k):
            raise AssertionError("no real claude -p in a test")
        with busy, mock.patch.object(AP, "model_classify", no_model), \
                mock.patch.object(autopilot_review, "claude_classify", claude), \
                mock.patch.object(autopilot_review, "claude_spec_ask", spec_ask), \
                mock.patch.object(autopilot_review, "run_claude", no_claude):
            return AP.refill(cfg={**self.cfg, "autopilot_classifier": "model", "autopilot_gate": self.known_gate()},
                             review=self.review, repo=self.repo, vault=self.vault, state=self.state,
                             available=self.available, power={"ac": True}, busy={}, files_of=lambda text: set(),
                             log=self.logs.append, classify=None, at=AT)

    def test_gpu_busy_asks_the_claude_planner_instead(self):
        """Task 2026-12-16T0001: a busy GPU held every candidate while Claude had 95% left."""
        self.inbox("Fix the tray")
        asked = []

        def claude(c, cfg):
            asked.append(c.text)
            return {"actionable": True, "repo_only": True, "bugfix": False, "title": "", "files": [],
                    "outside_action": ""}
        made = self.gpu_busy_refill(claude)
        self.assertEqual(asked, ["Fix the tray"])
        self.assertEqual(self.header(made[0], "Queue"), "auto")
        self.assertTrue(any("GPU busy" in l and "Claude planner" in l for l in self.logs), self.logs)
        # The same planner wrote its spec (task 2026-12-16T1300's grilling): not a draft for "no planner".
        self.assertEqual(len(self.spec_prompts), 1)
        self.assertIn("Fix the tray", self.spec_prompts[0])
        self.assertIn("The tray is fixed.", made[0].read_text(encoding="utf-8"))

    def test_gpu_busy_and_no_spec_from_the_claude_planner_is_a_draft(self):
        self.inbox("Fix the tray")

        def claude(c, cfg):
            return {"actionable": True, "repo_only": True, "bugfix": False, "title": "", "files": [],
                    "outside_action": ""}

        def no_spec(prompt, cfg):
            raise RuntimeError("Claude planner calls used up for this refill")
        self.last_planner_try()
        made = self.gpu_busy_refill(claude, spec=no_spec)
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        self.assertIn("no spec (planner: RuntimeError", made[0].read_text(encoding="utf-8"))

    def test_the_claude_spec_ask_shares_the_refill_budget(self):
        from atrium import autopilot_review
        calls = []
        with mock.patch.object(autopilot_review, "run_claude", lambda prompt, cfg, **k: calls.append(k) or {}):
            AP._CLAUDE_CALLS["left"] = 1
            autopilot_review.claude_spec_ask("p", self.cfg)
            with self.assertRaises(RuntimeError):
                autopilot_review.claude_spec_ask("p", self.cfg)
        self.assertEqual([k["model"] for k in calls], [self.cfg["autopilot_claude_spec_model"]])

    def test_gpu_busy_without_claude_allowance_is_the_fallback_rule_and_a_draft(self):
        self.inbox("Fix the tray")
        self.available["claude"] = "limited until 15:00"

        def claude(c, cfg):
            raise AssertionError("no Claude call without allowance")
        self.last_planner_try()
        made = self.gpu_busy_refill(claude)
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        self.assertTrue(any("GPU busy" in l and "80% busy" in l for l in self.logs), self.logs)

    def test_a_failing_claude_planner_is_the_fallback_rule(self):
        self.inbox("Fix the tray")

        def claude(c, cfg):
            raise RuntimeError("claude exited 1")
        self.last_planner_try()
        made = self.gpu_busy_refill(claude)
        self.assertEqual(self.header(made[0], "Queue"), "draft")
        self.assertTrue(any("Claude planner could not classify" in l for l in self.logs), self.logs)

    def test_gpu_busy_is_the_consults_own_test(self):
        sys.path.insert(0, str(HERE))
        import consult
        seen = {}

        def fake(repo, rule, cfg):
            seen.update(repo=repo, pct=rule.get("consult_gpu_busy_pct"))
            return "the GPU lease is held by local team scout"
        with mock.patch.object(consult, "gpu_busy", fake):
            self.assertEqual(AP.gpu_busy(self.repo, {**self.cfg, "consult_gpu_busy_pct": 42}),
                             "the GPU lease is held by local team scout")
        self.assertEqual(seen, {"repo": self.repo, "pct": 42})
        with mock.patch.object(consult, "gpu_busy", lambda *a: None):
            self.assertIsNone(AP.gpu_busy(self.repo, self.cfg))

    def test_model_classify_reads_the_local_models_json(self):
        reply = {"message": {"content": json.dumps({"actionable": True, "repo_only": True, "bugfix": True,
                                                    "title": "Fix it", "files": ["tray.py"], "outside_action": "",
                                                    "outside_kind": "none"})}}

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(reply).encode()

        seen = {}

        def urlopen(req, timeout):
            seen["body"] = json.loads(req.data.decode())
            seen["url"], seen["timeout"] = req.full_url, timeout
            return Resp()

        with mock.patch("urllib.request.urlopen", urlopen):
            out = AP.model_classify(AP.Candidate("inbox", "n", "the tray crashes"), self.cfg)
        self.assertTrue(out["bugfix"])
        self.assertEqual(seen["url"], self.cfg["autopilot_model_url"])
        self.assertEqual(seen["body"]["model"], self.cfg["autopilot_model"])
        self.assertIn("the tray crashes", seen["body"]["messages"][0]["content"])
        self.assertEqual(seen["body"]["format"]["type"], "object")
        reply["message"]["content"] = json.dumps({"actionable": "yes"})
        with mock.patch("urllib.request.urlopen", urlopen):
            with self.assertRaises(ValueError):
                AP.model_classify(AP.Candidate("inbox", "n", "x"), self.cfg)

    # --- task 2026-12-16T0001: never idle while allowance is left

    def parked_report(self, slug, result, todo, why="PARTIAL: see report", title=None):
        parked = self.review / "parked"
        parked.mkdir(exist_ok=True)
        (parked / f"{slug}.md").write_text(f"# {title or 'Task ' + slug}\nQueue: auto\n", encoding="utf-8")
        (parked / f"{slug}.why.txt").write_text(f"2026-11-09T10:00:00 {why}\n", encoding="utf-8")
        (parked / f"{slug}.report.md").write_text(
            f"RESULT: {result}\nGATE: run_checks --fast -> 2 failed\nHUMAN: none\nPREMISE: right\nDONE:\n- the parser\n"
            "NOT DONE:\n" + "".join(f"- {t}\n" for t in todo) + "ODD:\n- the gate took 40 min\nCOMMITS: abc123\n",
            encoding="utf-8")

    def test_idle_with_parked_not_done_makes_one_follow_up_once(self):
        self.parked_report("2026-11-08T0900-speed-up-eval", "PARTIAL", ["cache the embeddings", "time the second run"],
                           title="Speed up the eval")
        self.parked_report("2026-11-08T1000-slow", "TIMEOUT", ["the last two modules"], why="TIMEOUT after 3600s")
        self.parked_report("2026-11-08T1100-mine", "PARTIAL", ["sign in to KEATS"], why="waiting on Chuen: sign in")
        self.parked_report("2026-11-08T1200-done", "PASS", ["nothing really"])
        # (the report files are written now, after AT: inside autopilot_followups.days)
        made = self.refill(autopilot_sources=["followups"], autopilot_gate=self.known_gate(), autopilot_max_per_hour=5)
        heads = {p.read_text(encoding="utf-8").splitlines()[0]: p for p in made}
        self.assertEqual(set(heads), {"# Follow-up: Speed up the eval", "# Follow-up: Task 2026-11-08T1000-slow"})
        body = heads["# Follow-up: Speed up the eval"].read_text(encoding="utf-8")
        for fact in ("- cache the embeddings", "- time the second run", "GATE: run_checks --fast -> 2 failed",
                     "COMMITS: abc123", "Do NOT repeat it as it was"):
            self.assertIn(fact, body)  # the report's facts and what to do differently: never a blind re-run
        self.assertEqual(self.header(heads["# Follow-up: Task 2026-11-08T1000-slow"], "Weight"), "heavy")  # a longer cap
        self.assertEqual(self.header(heads["# Follow-up: Speed up the eval"], "Kind"), "bugfix")
        # Once: not again from the ledger, nor (ledger gone) from the Source-Key: of the queued task...
        again = lambda: self.refill(autopilot_sources=["followups"], autopilot_gate=self.known_gate())
        self.assertEqual(again(), [])
        self.review.joinpath("autopilot.json").unlink()
        self.assertEqual(again(), [])

    def test_dedup_across_queue_parked_and_archive(self):
        """A written idea is never written again, wherever its task went and however old (Source-Key:)."""
        self.inbox("Fix the tray")
        made = self.refill()
        key = self.header(made[0], "Source-Key")
        self.assertTrue(key)
        for folder in ("parked", "archive/2025-01-01", "archive/closed-2025-02-01"):
            for q in list((self.review / "queue").glob("*.md")) + list(self.review.glob("parked/*.md")) + \
                    list(self.review.glob("archive/*/*.md")):
                dest = self.review / folder
                dest.mkdir(parents=True, exist_ok=True)
                q.replace(dest / ("renamed-" + q.name))  # another name: only the key can match
                break
            self.review.joinpath("autopilot.json").unlink()
            self.assertEqual(self.refill(autopilot_dedupe_days=0), [], folder)
        from atrium import autopilot_review
        self.assertEqual(autopilot_review.known_keys(self.review, self.cfg), {key})
        self.assertEqual(autopilot_review.known_keys(self.review, {**self.cfg, "autopilot_key_header": ""}), set())

    def test_hot_md_status_lines_are_not_turned_into_tasks(self):
        (self.vault / "hot.md").write_text("# Hot\n\n## Active right now\n- Prep doc for Zhenting\n- Update CV link\n",
                                           encoding="utf-8")
        ship = {**shipped(), "autopilot_repo_docs": {}, "autopilot_gate": self.known_gate(),
                "autopilot_goals": self.cfg["autopilot_goals"],  # off: never the real Claude planner
                "autopilot_maintenance_jobs": []}  # hot.md only here (MaintenanceTest)
        self.assertNotIn("hot_active", {c.source for c in AP.candidates(cfg=ship, review=self.review, vault=self.vault,
                                                                        state={}, at=AT)})
        made = AP.refill(cfg=ship, review=self.review, repo=self.repo, vault=self.vault, state=self.state,
                         available=self.available, power={"ac": True}, busy={}, files_of=lambda t: set(),
                         log=self.logs.append, classify=self.classify, at=AT)
        self.assertEqual(made, [])
        self.assertEqual(self.calls, [])
        skip = next(l for l in self.logs if l.startswith("AUTOPILOT skip: nothing new"))
        self.assertIn("hot_active: off in config", skip)  # one reason per source, not just "nothing new"

    def test_repo_plans_and_next_steps_are_sources(self):
        (self.repo / "docs").mkdir(parents=True)
        (self.repo / "ROADMAP.md").write_text("# Roadmap\n- [ ] Cache tool results\n- [x] Done thing\n"
                                              "- [ ] ~~dropped~~\n", encoding="utf-8")
        (self.repo / "docs" / "eval.md").write_text("# Eval\n\n## Next steps\n- Add a latency budget test\n"
                                                    "- none\n\n## Notes\n- not this\n", encoding="utf-8")
        cfg = {**self.cfg, "autopilot_sources": ["repo_plans", "next_steps"], "autopilot_repo_docs": {
            "repo_plans": {"mode": "checkboxes", "docs": [{"repo": "", "globs": ["ROADMAP.md"]}]},
            "next_steps": {"mode": "sections", "sections": ["Next steps"], "docs": [{"repo": "", "globs": ["docs/*.md"]}]}}}
        got = [(c.source, c.where, c.text) for c in AP.candidates(cfg=cfg, review=self.review, vault=None, state={},
                                                                   at=AT, repo=self.repo)]
        self.assertEqual(got, [("repo_plans", "denisse:ROADMAP.md line 2", "Cache tool results"),
                               ("next_steps", "denisse:docs/eval.md line 4", "Add a latency budget test")])
        self.assertEqual(AP.candidates(cfg=cfg, review=self.review, vault=None, state={}, at=AT), [])  # no repo: not read

    def review_repo(self):
        """A temp repo with one long function and one module no test names."""
        body = "\n".join(f"    x{i} = {i}" for i in range(90))
        (self.repo / "big.py").write_text(f"def huge():\n{body}\n    return 1\n", encoding="utf-8")
        (self.repo / "lonely.py").write_text("\n".join(f"V{i} = {i}" for i in range(70)) + "\n", encoding="utf-8")
        (self.repo / "test_big.py").write_text("import big\n", encoding="utf-8")
        skip = self.repo / ".venv" / "lib"
        skip.mkdir(parents=True, exist_ok=True)
        (skip / "vendored.py").write_text(f"def huge2():\n{body}\n", encoding="utf-8")
        return {"autopilot_sources": ["inbox"], "autopilot_gate": self.known_gate(), "autopilot_max_per_hour": 9,
                "autopilot_max_per_refill": 9, "autopilot_review_projects": [{"repo": "", "weight": 1}],
                "autopilot_review_gap_minutes": 0}

    def test_nothing_new_while_idle_runs_the_improvement_review(self):
        cfg = self.review_repo()
        prompts = []

        def ask(prompt, cwd):
            prompts.append((prompt, cwd))
            return {"tasks": [{"title": "Cut huge() in big.py to under 80 lines", "files": ["big.py"],
                               "before": "huge() is 92 lines", "after": "no function over 80 lines", "why": "largest"}]}
        made = AP.refill(cfg={**self.cfg, **cfg}, review=self.review, repo=self.repo, vault=self.vault, state=self.state,
                         available=self.available, power={"ac": True}, busy={}, files_of=lambda t: set(),
                         log=self.logs.append, classify=self.classify, at=AT, must=True, ask=ask)
        self.assertEqual([p.read_text(encoding="utf-8").splitlines()[0] for p in made], ["# Cut huge() in big.py to under 80 lines"])
        self.assertEqual(self.header(made[0], "Queue"), "auto")
        text = made[0].read_text(encoding="utf-8")
        for part in ("Files: big.py", "Before (measure it first): huge() is 92 lines", "After (show it): no function over 80 lines"):
            self.assertIn(part, text)
        prompt, cwd = prompts[0]
        self.assertEqual(cwd, self.repo)
        self.assertIn("function huge in big.py: 92 lines", prompt)
        self.assertIn("lonely.py: no test file names it", prompt)
        self.assertNotIn("vendored", prompt)  # .venv is not read
        self.assertFalse(any("nothing new" in l for l in self.logs))
        # Not while the queue merely waits: without must, "nothing new" with its reasons, and no review.
        prompts.clear()
        self.assertEqual(AP.refill(cfg={**self.cfg, **cfg}, review=self.review, repo=self.repo, vault=self.vault,
                                   state=self.state, available=self.available, power={"ac": True}, busy={},
                                   files_of=lambda t: set(), log=self.logs.append, classify=self.classify, at=AT, ask=ask), [])
        self.assertEqual(prompts, [])

    def test_no_claude_answer_the_review_writes_tasks_from_the_facts(self):
        cfg = self.review_repo()

        def ask(prompt, cwd):
            raise RuntimeError("claude exited 1")
        run = lambda: AP.refill(cfg={**self.cfg, **cfg}, review=self.review, repo=self.repo, vault=self.vault,
                                state=self.state, available=self.available, power={"ac": True}, busy={},
                                files_of=lambda t: set(), log=self.logs.append, classify=self.classify, at=AT,
                                must=True, ask=ask)
        made = run()
        heads = [p.read_text(encoding="utf-8").splitlines()[0] for p in made]
        self.assertEqual(heads, ["# Split huge in big.py into smaller tested functions", "# Add unit tests for lonely.py"])
        self.assertTrue(any("Claude planner gave no answer" in l for l in self.logs))
        # Used up: the next review says so, per source and per project, once - never a bare "nothing new".
        self.logs.clear()
        self.assertEqual(run(), [])
        self.assertTrue(any(l.startswith("AUTOPILOT source inbox: ") for l in self.logs), self.logs)
        self.assertTrue(any("review this repo: every idea from it is already queued, parked or done" in l
                            or "review denisse: every idea" in l for l in self.logs), self.logs)
        self.assertFalse(any("nothing new" in l for l in self.logs))
        reasons = lambda: [l for l in self.logs if l.startswith("AUTOPILOT source") or "every idea" in l]
        n = len(reasons())
        self.assertEqual(run(), [])
        self.assertEqual(len(reasons()), n)  # same reasons: not logged again

    def test_projects_rotate_by_weight(self):
        from atrium import autopilot_review
        cfg = {**self.cfg, "autopilot_review_projects": [{"repo": "", "weight": 1}, {"repo": "mmia", "weight": 3},
                                                         {"repo": "off", "weight": 0}]}
        ledger, order = {}, []
        for _ in range(8):
            first = autopilot_review.project_order(cfg, ledger)[0]["repo"]
            order.append(first)
            turns = ledger.setdefault("review_turns", {})
            turns[first] = turns.get(first, 0) + 1
        self.assertEqual(order.count("mmia"), 6)
        self.assertEqual(order.count(""), 2)
        self.assertEqual(order[0], "mmia")  # MMIA highest
        self.assertNotIn("off", order)


class MaintenanceTest(unittest.TestCase):
    """The daily maintenance jobs (task 2026-12-21T0241): config autopilot_maintenance_jobs."""
    setUp, classify, known_gate, header = PlannerTest.setUp, PlannerTest.classify, PlannerTest.known_gate, PlannerTest.header

    JOBS = [{"key": "dead", "title": "Dead-code sweep", "spec": "Remove unused helpers.", "files": "**/*.py"},
            {"key": "dupes", "title": "Merge duplicates", "spec": "Merge near-duplicate code.", "files": "atrium/*.py"}]

    def mrefill(self, at=AT, busy=None, **cfg):
        cfg = {"autopilot_sources": ["maintenance"], "autopilot_sources_off": [], "autopilot_maintenance_jobs": self.JOBS,
               "autopilot_maintenance_repos": [""], "autopilot_gate": self.known_gate(), **cfg}
        return AP.refill(cfg={**self.cfg, **cfg}, review=self.review, repo=self.repo, vault=self.vault, state=self.state,
                         available=self.available, power={"ac": True}, busy=busy or {}, files_of=lambda t: set(),
                         log=self.logs.append, classify=self.classify, at=at)

    def titles(self, made):
        return sorted(Path(p).read_text(encoding="utf-8").splitlines()[0] for p in made)

    def test_shipped_config_lists_the_source_and_five_jobs(self):
        ship = shipped()
        self.assertIn("maintenance", ship["autopilot_sources"])
        self.assertNotIn("maintenance", ship["autopilot_sources_off"])
        self.assertEqual(len(ship["autopilot_maintenance_jobs"]), 5)
        for job in ship["autopilot_maintenance_jobs"]:
            self.assertTrue(job["key"] and job["title"] and job["spec"] and job["files"], job)

    def test_each_job_at_most_once_a_day(self):
        made = self.mrefill()
        self.assertEqual(self.titles(made), ["# Maintenance 2026-11-09 denisse: Dead-code sweep",
                                             "# Maintenance 2026-11-09 denisse: Merge duplicates"])
        self.assertEqual({self.header(p, "Queue") for p in made}, {"auto"})
        self.assertEqual(self.calls, [])  # the job text is the reading: no model call
        self.assertEqual(self.state["maintenance"]["/dead"]["day"], "2026-11-09")
        for p in made:  # the tasks finish and leave the queue
            Path(p).unlink()
        self.assertEqual(self.mrefill(at=AT + dt.timedelta(hours=3)), [])  # same day: not again
        again = self.mrefill(at=AT + dt.timedelta(days=1))
        self.assertEqual(self.titles(again), ["# Maintenance 2026-11-10 denisse: Dead-code sweep",
                                              "# Maintenance 2026-11-10 denisse: Merge duplicates"])

    def test_a_job_whose_last_task_is_queued_or_running_is_skipped(self):
        made = {Path(p).stem: p for p in self.mrefill()}
        dead = next(s for s in made if "dead-code" in s)
        dupes = next(s for s in made if "merge-duplicates" in s)
        Path(made[dupes]).unlink()  # dupes left the queue; dead is still queued
        self.assertEqual(self.titles(self.mrefill(at=AT + dt.timedelta(days=1))),
                         ["# Maintenance 2026-11-10 denisse: Merge duplicates"])
        Path(made[dead]).unlink()  # dead left the queue but is running
        self.assertEqual(self.mrefill(at=AT + dt.timedelta(days=2), busy={dead: set()}, autopilot_maintenance_jobs=self.JOBS[:1]),
                         [])

    def test_job_text_comes_from_config(self):
        jobs = [{**self.JOBS[0], "title": "Prune the attic", "spec": "Sweep the attic clean."}]
        made = self.mrefill(autopilot_maintenance_jobs=jobs, autopilot_maintenance_title="Daily {title} ({day})")
        self.assertEqual(self.titles(made), ["# Daily Prune the attic (2026-11-09)"])
        body = Path(made[0]).read_text(encoding="utf-8")
        self.assertIn("Sweep the attic clean.", body)
        self.assertIn("**/*.py", body)  # the rules name the files glob it may touch

    def test_off_in_sources_off(self):
        self.assertEqual(self.mrefill(autopilot_sources_off=["maintenance"]), [])
        self.assertNotIn("maintenance", self.state)

    def test_a_job_parked_twice_stops_being_offered(self):
        parked = self.review / "parked"
        parked.mkdir()
        for s in ("2026-11-07T0100-a", "2026-11-08T0100-b"):
            (parked / f"{s}.md").write_text("# x\n", encoding="utf-8")
        self.state["maintenance"] = {"/dead": {"day": "2026-11-08", "slugs": ["2026-11-07T0100-a", "2026-11-08T0100-b"]}}
        self.assertEqual(self.titles(self.mrefill()), ["# Maintenance 2026-11-09 denisse: Merge duplicates"])
        self.assertEqual(len(self.mrefill(at=AT + dt.timedelta(days=1), autopilot_maintenance_park_limit=0)), 1)

    def test_caps_still_apply(self):
        self.assertEqual(len(self.mrefill(autopilot_max_per_refill=1)), 1)


# ---------------------------------------------------------------- the runner

class RunnerPartsTest(unittest.TestCase):
    """The runner side, in TR's throwaway git repo with its fake lane (no model calls)."""
    add, state = TR.RunnerTest.add, TR.RunnerTest.state

    def setUp(self):
        # TR's setUp sets ORCHESTRA_* env vars for its own module; put them back afterwards, or
        # test_config (which runs after this module) reads a 3 s timeout and 0 min backoff.
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        TR.RunnerTest.setUp(self)

    def tearDown(self):
        TR.RunnerTest.tearDown(self)

    def start_log(self):
        return [l for l in self.R.LOG_FILE.read_text(encoding="utf-8").splitlines() if " START " in l]

    def lanes(self):
        lanes = json.loads((self.repo / ".review" / "lanes.json").read_text())
        lanes["fake2"] = lanes["fake"]
        (self.repo / ".review" / "lanes.json").write_text(json.dumps(lanes))

    def test_a_draft_does_not_claim_files_but_an_auto_task_does(self):
        import conflicts
        self.add("2026-11-09T1300-draft", queue="draft", extra=" `tray.py`")
        self.add("2026-11-09T1301-auto", queue="auto", extra=" `runner.py`")
        known = {"tray.py", "runner.py"}

        def busy():
            with mock.patch.object(conflicts, "known_files", return_value=known),                     mock.patch.object(conflicts, "load_map", return_value={"words": {}}),                     mock.patch.object(self.R, "running_tasks", return_value=set()):
                return self.R.busy_files()[0]
        b = busy()
        self.assertEqual(b["2026-11-09T1300-draft"], set(), "a draft claims nothing, but its slug is still known")
        self.assertEqual(b["2026-11-09T1301-auto"], {"runner.py"})
        # the planner's check: an idea on tray.py is not held by the draft, one on runner.py is held by the auto task
        for path, held in (("tray.py", False), ("runner.py", True)):
            self.assertEqual(any({path} & theirs for theirs in b.values()), held, path)
        self.R.C["autopilot_claiming_queues"] = []
        self.assertEqual(busy()["2026-11-09T1301-auto"], set())

    def test_a_bugfix_kind_is_a_valid_header_and_runs_on_bugfix_lane(self):
        self.lanes()
        self.R.C["bugfix_lane"] = "fake2"
        self.add("2026-11-09T1300-bug", kind="bugfix")
        self.assertIsNone(self.R.header_problem(self.R.load_queue()[0]))
        self.assertEqual(self.R.tick(), "PASS")
        self.assertIn("lane=fake2 (fake2: bug fix; header lane fake)", self.start_log()[-1])
        h = self.state()["tasks"]["2026-11-09T1300-bug"]["history"][-1]
        self.assertEqual(h["lane"], "fake2")
        self.assertEqual(h["spent"], "$0.25")

    def test_lane_auto_is_picked_at_dispatch_and_recorded(self):
        import contextlib
        import io
        self.lanes()
        # fake2 fits by far the best, so no real lane (claude, codex, ...) can win and run
        self.R.C["lane_strengths"] = {**self.R.C["lane_strengths"], "fake2": {self.R.C["lane_work_default"]: 9.0}}
        auto = self.R.C["lane_auto_word"]
        slug = "2026-11-11T1700-auto"
        self.add(slug, lane=auto)
        t = self.R.load_queue()[0]
        self.assertIsNone(self.R.header_problem(t))
        self.assertIsNone(self.R.why_not_runnable(t, self.R.load_state()))
        self.assertEqual(t.lane, "fake2")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.R.tick(dry_run=True)
        self.assertIn("-> fake2:", out.getvalue(), "dry-run prints the winner")
        self.assertRegex(out.getvalue(), r"fake2\s+score 9\.")
        self.assertEqual(self.R.tick(), "PASS")
        self.assertIn(f"PICK {slug} -> fake2: ", self.R.LOG_FILE.read_text(encoding="utf-8"))
        h = self.state()["tasks"][slug]["history"][-1]
        self.assertEqual((h["lane"], h["lane_asked"]), ("fake2", auto))
        self.assertIn("fake2", h["pick_why"])
        names = self.R.C["lane_pick_headers"]
        done = next(self.R.ARCHIVE.rglob(f"{slug}.md")).read_text(encoding="utf-8")
        self.assertIn(f"\n{names['picked']}: fake2\n", done)
        self.assertIn(f"\n{names['why']}: ", done)

    def test_a_bugfix_stays_put_when_the_bug_lane_is_limited_or_the_lane_is_fixed(self):
        self.lanes()
        self.R.C["bugfix_lane"] = "fake2"
        until = (dt.datetime.now() + dt.timedelta(hours=1)).isoformat(timespec="seconds")
        state = {"tasks": {}, "lanes": {"fake2": {"limited_until": until}}}
        self.add("2026-11-09T1300-bug", kind="bugfix")
        self.add("2026-11-09T1301-pinned", kind="bugfix", headers="Lane-Fixed: yes\n")
        tasks = self.R.route(self.R.load_queue(), state)
        self.assertEqual([t.lane for t in tasks], ["fake", "fake"])
        tasks = self.R.route(self.R.load_queue(), {"tasks": {}, "lanes": {}})
        self.assertEqual([t.lane for t in tasks], ["fake2", "fake"])
        self.add("2026-11-09T1302-work")
        self.assertEqual(self.R.route(self.R.load_queue()[2:], {"tasks": {}, "lanes": {}})[0].lane, "fake")

    def test_the_lane_gets_its_tab_and_the_runner_keeps_everything_else(self):
        spawned = []
        self.R.C["lane_tab_lanes"] = ["fake"]
        self.R.C["lane_tabs"] = True  # the feature under test; shipped default is off since 23 Dec 2026
        with mock.patch.object(self.R, "tabs_enabled", lambda: True), \
                mock.patch.multiple(visible, SPAWN=lambda argv, env: spawned.append(argv) or 99,
                                    WHICH=lambda exe: "C:/wt.exe"):
            self.add("2026-11-09T1300-seen", title="Watch me")
            self.assertEqual(self.R.tick(), "PASS")
        self.assertEqual(len(spawned), 1)
        self.assertIn("Fake: Watch me", spawned[0])
        done = json.loads((self.R.REPORTS / "2026-11-09T1300-seen.lane.done").read_text())
        self.assertEqual(done, {"outcome": "ran", "result": "PASS"})
        h = self.state()["tasks"]["2026-11-09T1300-seen"]["history"][-1]
        self.assertEqual(h["spent"], "$0.25")  # cost still read from the same lane log

    def test_no_tab_from_a_test_repo_by_default(self):
        with mock.patch.multiple(visible, SPAWN=no_real, WHICH=no_real):
            self.add("2026-11-09T1300-quiet")
            self.assertEqual(self.R.tick(), "PASS")
        self.assertFalse((self.R.REPORTS / "2026-11-09T1300-quiet.lane.done").exists())

    def test_autopilot_step_refills_only_an_empty_queue(self):
        shutil.copy(ROOT / ".review" / "TEMPLATE.md", self.R.REVIEW / "TEMPLATE.md")
        vault = self.tmp / "vault"
        (vault / "Atlas").mkdir(parents=True)
        (vault / "Atlas" / "Task Ideas.md").write_text("## Inbox\n- Add a tray tooltip\n", encoding="utf-8")
        # The fake lane counts as guarded here and the test gate (python -c) as a known shape, for
        # the runner's check and for new_task.create()'s (which reads the config files otherwise).
        self.R.C.update(vault_dir=str(vault), autopilot_lanes=["fake"], autopilot_sources=["inbox"],
                        autopilot_gate=GATE, guarded_lanes=["fake"], unattended_gate_patterns=[re.escape(GATE[0])],
                        autopilot_empty_ticks=1)
        from orchestra import new_task
        rules = mock.patch.object(new_task, "unattended_rules",
                                  lambda: {k: self.R.C.get(k) for k in [*new_task.unattended.KEYS,
                                                                        *self.R.C["unattended_source_keys"]]})
        rules.start()
        self.addCleanup(rules.stop)
        seen = []

        def classify(c, cfg):
            seen.append(c.text)
            return {"actionable": True, "repo_only": True, "bugfix": False, "title": "", "files": []}

        self.add("2026-11-09T1200-queued")
        self.assertEqual(self.R.autopilot_step(self.R.load_state(), classify, lambda: {"ac": True}), [])
        self.assertEqual(seen, [])  # an auto task is still queued: no planning
        (self.R.QUEUE / "2026-11-09T1200-queued.md").unlink()
        made = self.R.autopilot_step(self.R.load_state(), classify, lambda: {"ac": True})
        self.assertEqual(len(made), 1)
        task = self.R.parse_task(made[0])
        self.assertTrue(task.auto)
        self.assertEqual(task.lane, "fake")
        self.assertIsNone(self.R.header_problem(task))
        log = self.R.LOG_FILE.read_text(encoding="utf-8")
        self.assertIn("AUTOPILOT created", log)
        # The picked Inbox line moved to "Turned into tasks"; a merged PASS ticks it (task 2026-12-16T1340).
        ideas = vault / "Atlas" / "Task Ideas.md"
        self.assertIn(f"- [ ] Add a tray tooltip → {task.slug}", ideas.read_text(encoding="utf-8"))
        self.assertFalse(self.R.idea_tick(vault, task, {"merge": "parked"}, "PASS"))
        self.assertTrue(self.R.idea_tick(vault, task, {"merge": "merged"}, "PASS"))
        self.assertIn(f"- [x] Add a tray tooltip → {task.slug}", ideas.read_text(encoding="utf-8"))
        self.assertEqual(self.R.tick(), "PASS")  # and the runner runs what the planner wrote

    def idle_setup(self, ticks):
        """A fake vault whose hot.md "Active right now" has one repo line, the fake lane guarded,
        and autopilot_empty_ticks = ticks. Returns the list the fake classifier appends to."""
        shutil.copy(ROOT / ".review" / "TEMPLATE.md", self.R.REVIEW / "TEMPLATE.md")
        vault = self.tmp / "vault"
        vault.mkdir(parents=True, exist_ok=True)
        (vault / "hot.md").write_text("# Hot\n\n## Active right now\n- Add a tray tooltip\n\n## Waiting on Chuen\n"
                                      "- Send the forms\n", encoding="utf-8")
        self.R.C.update(vault_dir=str(vault), autopilot_lanes=["fake"], autopilot_sources=["hot_active"],
                        autopilot_gate=GATE, guarded_lanes=["fake"], unattended_gate_patterns=[re.escape(GATE[0])],
                        autopilot_empty_ticks=ticks, autopilot_chuen_sources=[], autopilot_sources_off=[])
        from orchestra import new_task
        rules = mock.patch.object(new_task, "unattended_rules",
                                  lambda: {k: self.R.C.get(k) for k in [*new_task.unattended.KEYS,
                                                                        *self.R.C["unattended_source_keys"]]})
        rules.start()
        self.addCleanup(rules.stop)
        seen = []

        def classify(c, cfg):
            seen.append(c.text)
            return {"actionable": True, "repo_only": True, "bugfix": False, "title": "", "files": []}
        self.classify = classify
        return seen

    def step(self):
        return self.R.autopilot_step(self.R.load_state(), self.classify, lambda: {"ac": True})

    def test_an_empty_queue_for_the_configured_ticks_triggers_one_refill(self):
        seen = self.idle_setup(3)
        self.assertEqual([self.step(), self.step()], [[], []])
        self.assertEqual(seen, [])  # two idle ticks: not yet
        made = self.step()
        self.assertEqual(len(made), 1)
        self.assertEqual(seen, ["Add a tray tooltip"])
        text = made[0].read_text(encoding="utf-8")
        self.assertIn("\nSource: autopilot (hot.md line 4)\n", text)
        self.assertIn("```\n" + GATE[0] + "\n```", text)  # a real gate the runner re-runs
        task = self.R.parse_task(made[0])
        self.assertTrue(task.auto)
        log = self.R.LOG_FILE.read_text(encoding="utf-8")
        self.assertEqual(log.count(" REFILL "), 1)
        self.assertIn("REFILL 1 task(s) from hot.md", log)
        # Its own task is now runnable: no planning, and the idle count starts again.
        self.assertEqual(self.step(), [])
        made[0].unlink()
        self.assertEqual([self.step(), self.step()], [[], []])
        self.assertEqual(seen, ["Add a tray tooltip"])

    def test_a_non_empty_queue_never_refills(self):
        seen = self.idle_setup(1)
        self.add("2026-11-09T1200-queued")
        for _ in range(5):
            self.assertEqual(self.step(), [])
        self.assertEqual(seen, [])
        self.assertNotIn("REFILL", self.R.LOG_FILE.read_text(encoding="utf-8") if self.R.LOG_FILE.exists() else "")

    def test_a_queued_task_that_cannot_run_no_longer_blocks_the_planner(self):
        seen = self.idle_setup(1)
        self.add("2026-11-09T1200-stuck")
        with mock.patch.object(self.R, "why_not_runnable", return_value="lane fake limited until 23:00"):
            made = self.step()
        self.assertEqual(len(made), 1)
        self.assertEqual(seen, ["Add a tray tooltip"])

    def test_idle_for_the_configured_minutes_means_the_refill_must_give_work(self):
        self.idle_setup(1)
        from atrium import autopilot
        seen = []
        with mock.patch.object(autopilot, "refill", lambda **kw: seen.append(kw["must"]) or []):
            self.R.C["autopilot_idle_minutes"] = 60
            self.step()
            self.R.C["autopilot_idle_minutes"] = 0
            self.step()
        self.assertEqual(seen, [False, True])

    def test_a_free_slot_with_allowance_counts_as_idle_while_another_lane_runs(self):
        self.idle_setup(1)
        self.R.C.update(autopilot_lanes=["fake", "fake2"], lane_slots={"fake": 1, "fake2": 1})
        with mock.patch.object(self.R, "running_tasks", return_value={"2026-11-09T1100-other"}), \
                mock.patch.object(self.R, "lane_busy", return_value={"fake": 1}):
            self.assertTrue(self.R.planner_idle(self.R.load_state(), {"fake": None, "fake2": None}))
            self.assertFalse(self.R.planner_idle(self.R.load_state(), {"fake": None, "fake2": "limited until 23:00"}))
            self.R.C["autopilot_idle_when_slot_free"] = False
            self.assertFalse(self.R.planner_idle(self.R.load_state(), {"fake": None, "fake2": None}))

    def test_autopilot_step_never_raises(self):
        self.R.C["autopilot_empty_ticks"] = 1
        with mock.patch.object(self.R, "busy_files", side_effect=RuntimeError("boom")):
            self.assertEqual(self.R.autopilot_step(self.R.load_state(), None, lambda: {"ac": True}), [])
        self.assertIn("AUTOPILOT failed: RuntimeError: boom", self.R.LOG_FILE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
