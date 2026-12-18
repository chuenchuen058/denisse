"""state_now.build(): one named helper per section of the STATE NOW block, each tested, plus a snapshot
of the whole block for a fixed fixture (so splitting build() cannot change what it produces).

    .venv\\Scripts\\python.exe orchestra\\test_state_now.py
Temp ORCHESTRA_REPO; every outside reader (git, power, allowance, campaign) is stubbed.
"""
import datetime as dt
import importlib
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="state_now_"))
os.environ["ORCHESTRA_REPO"] = str(TMP)  # before runner is imported: REVIEW is fixed at import
os.environ.setdefault("ORCHESTRA_POWER", "ac")
os.environ["ORCHESTRA_LIVE_WINDOW"] = "false"
os.environ["ORCHESTRA_TOASTS"] = "false"
sys.path.insert(0, str(HERE))
import runner  # noqa: E402
import state_now  # noqa: E402

NOW = dt.datetime(2026, 12, 18, 13, 0)
SNAPSHOT = """\
## STATE NOW
_generated 2026-12-18 13:00 by orchestra/state_now.py — do not edit by hand_

**Sprint:** the campaign line

**Running:** task-a since 12:00

**Limited lanes:** codex until 2026-12-18 15:30 (tasks fall back to claude unless Lane-Fixed)

MASTER RED

**Default branch:** feature: no dispatch and no merge until it is switched back

**Allowance:** claude 90% left [spend]

**Power:** on AC

**Battery override:** used once

**Waiting on Chuen:**
- Parked one — held for review
- merge `review/slug-m` in repo other — waiting
- `slug-d`: session was refused Bash, Write — widen the lane's allow list if that was needed (orchestra/runner.py, or .review/lanes.json)
- `slug-d`: the main checkout changed during its run: a.py, b.py — a session writing outside its worktree, or you editing
- `slug-d`: the guard hook never fired in its run — check `claude --settings` still loads hooks
- `slug-d`: report says the task's premise was wrong: nothing there

**Open queue:** 1 task(s)
- [normal/work, repo mmia] Queued title — attempts 2, runnable

**Closed (today + yesterday):**
- 2026-12-18: Done today
- 2026-12-17: Done yesterday

**Today's runtime:** 5 min his work, 2 min maintenance (maintenance share 29%, cap 30%)
**Spend today:** $1.25 of the $10.00 cap, 1 run(s) estimated because they were killed before reporting. From claude's own cost figures; check the real balance in the dashboards now and then.
"""

STATE = {
    "lanes": {"codex": {}, "claude": {}},
    "tasks": {
        "slug-m": {"merge": "waiting", "repo": "other"},
        "slug-d": {"history": [{"denied": ["Write", "Bash", "Bash"], "main_checkout_changed": ["a.py", "b.py"],
                                "hooks_loaded": False, "premise": "wrong: nothing there"}]},
        "queued": {"attempts": 2},
    },
}
USAGE = {"work_s": 300, "maint_s": 120, "estimated_runs": 1, "cost_usd": 1.25}


def task_file(path: Path, title: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\nQueue: auto\n", encoding="utf-8")


class Fixture(unittest.TestCase):
    def setUp(self):
        os.environ["ORCHESTRA_REPO"] = str(TMP)
        importlib.reload(runner)
        state_now.R = runner  # the reloaded module is the one build() must read
        assert runner.REVIEW.is_relative_to(TMP), runner.REVIEW
        shutil.rmtree(runner.REVIEW, ignore_errors=True)
        runner.REVIEW.mkdir(parents=True)
        self.R = runner
        self.cfg = mock.patch.dict(runner.C, {"maint_share": 0.3, "daily_spend_cap_usd": 10.0,
                                              "lane_fallback": {"codex": "claude"}})
        self.cfg.start()
        self.addCleanup(self.cfg.stop)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)


class SectionTests(Fixture):
    def test_header_has_title_and_time(self):
        self.patch(self.R, "now", lambda: NOW)
        self.assertEqual(state_now._header(NOW), [
            "## STATE NOW",
            "_generated 2026-12-18 13:00 by orchestra/state_now.py — do not edit by hand_", ""])

    def test_campaign_section_line_and_failure(self):
        self.patch(self.R, "aftercare_on", lambda: False)
        self.patch(self.R, "campaign", types.SimpleNamespace(campaign_line=lambda *a, **k: "LINE"))
        self.assertEqual(state_now._campaign_section(), ["LINE", ""])
        self.patch(self.R, "campaign", types.SimpleNamespace(campaign_line=lambda *a, **k: ""))
        self.assertEqual(state_now._campaign_section(), [])

        def boom(*a, **k):
            raise ValueError("bad file")
        self.patch(self.R, "campaign", types.SimpleNamespace(campaign_line=boom))
        self.assertEqual(state_now._campaign_section(), ["**Sprint:** (campaign line failed: bad file)", ""])

    def test_running_section_states(self):
        self.assertEqual(state_now._running_section(), ["**Running:** nothing", ""])
        self.R.LOCK_FILE.write_text(json.dumps({"task": "t", "since": "9:00"}), encoding="utf-8")
        self.assertEqual(state_now._running_section(), ["**Running:** t since 9:00", ""])
        self.R.LOCK_FILE.write_text("{nope", encoding="utf-8")
        self.assertEqual(state_now._running_section(), ["**Running:** (lock file unreadable)", ""])

    def test_limited_lanes_section(self):
        until = dt.datetime(2026, 12, 18, 15, 30)
        self.patch(self.R, "lane_limited", lambda st, lane: until if lane == "codex" else None)
        self.assertEqual(state_now._limited_lanes_section({"lanes": {"codex": {}, "claude": {}}}), [
            "**Limited lanes:** codex until 2026-12-18 15:30 (tasks fall back to claude unless Lane-Fixed)", ""])
        self.patch(self.R, "lane_limited", lambda st, lane: None)
        self.assertEqual(state_now._limited_lanes_section({"lanes": {"codex": {}}}), ["**Limited lanes:** none", ""])

    def test_master_and_branch_section(self):
        self.patch(self.R, "master_health", types.SimpleNamespace(state_line=lambda r: ""))
        self.patch(self.R, "default_branch", types.SimpleNamespace(off_default=lambda repo, c: ""))
        self.assertEqual(state_now._master_and_branch_section(), [])
        self.patch(self.R, "master_health", types.SimpleNamespace(state_line=lambda r: "RED"))
        self.patch(self.R, "default_branch", types.SimpleNamespace(off_default=lambda repo, c: "feat"))
        self.assertEqual(state_now._master_and_branch_section(), [
            "RED", "", "**Default branch:** feat: no dispatch and no merge until it is switched back", ""])

        def boom(repo, c):
            raise RuntimeError("git down")
        self.patch(self.R, "default_branch", types.SimpleNamespace(off_default=boom))
        self.assertEqual(state_now._master_and_branch_section(),
                         ["RED", "", "**Default branch:** unknown (git down)", ""])

    def test_allowance_section(self):
        self.patch(self.R, "allowance_rows", lambda st: [{"why": "a", "mode": "x"}, {"why": "b", "mode": "y"}])
        self.assertEqual(state_now._allowance_section({}), ["**Allowance:** a [x]; b [y]", ""])
        self.patch(self.R, "allowance_rows", lambda st: [])
        self.assertEqual(state_now._allowance_section({}), ["**Allowance:** no model", ""])

        def boom(st):
            raise KeyError("k")
        self.patch(self.R, "allowance_rows", boom)
        self.assertEqual(state_now._allowance_section({}), ["**Allowance:** unknown ('k')", ""])

    def test_power_section_and_override(self):
        import power
        self.patch(power, "power_status", lambda: "S")
        self.patch(power, "describe", lambda s, c: f"desc {s}")
        self.assertEqual(state_now._power_section(), ["**Power:** desc S", ""])
        self.patch(power, "describe", mock.Mock(side_effect=ValueError("no battery")))
        self.assertEqual(state_now._power_section(), ["**Power:** unknown (no battery)", ""])

        self.patch(power, "override_line", lambda review, c, now: "")
        self.assertEqual(state_now._power_override_section(NOW), [])
        self.patch(power, "override_line", lambda review, c, now: " granted")
        self.patch(power, "text", lambda c, key: "LABEL:")
        self.assertEqual(state_now._power_override_section(NOW), ["LABEL: granted", ""])
        self.patch(power, "override_line", mock.Mock(side_effect=OSError("bad grant")))
        self.assertEqual(state_now._power_override_section(NOW), ["**Battery override:** unreadable (bad grant)", ""])

    def test_parked_waiting(self):
        self.assertEqual(state_now._parked_waiting(), [])
        task_file(self.R.PARKED / "one.md", "Parked one")
        (self.R.PARKED / "one.why.txt").write_text("12:00 held for review\n", encoding="utf-8")
        (self.R.PARKED / "two.why.txt").write_text("nospace", encoding="utf-8")  # no task file: the stem
        self.assertEqual(state_now._parked_waiting(),
                         ["- Parked one — held for review", "- two — nospace"])

    def test_merge_waiting_lines(self):
        self.patch(self.R, "drop_landed", lambda st: None)
        self.patch(self.R, "merge_waiting", lambda m: m == "waiting")
        state = {"tasks": {"a": {"merge": "waiting", "repo": "r"}, "b": {"merge": "waiting"}, "c": {"merge": "done"}}}
        self.assertEqual(state_now._merge_waiting_lines(state),
                         ["- merge `review/a` in repo r — waiting", "- merge `review/b` — waiting"])

        def boom(st):
            raise RuntimeError("git")
        self.patch(self.R, "drop_landed", boom)
        self.assertEqual(state_now._merge_waiting_lines({"tasks": {}}),
                         ["- (could not check which branches have landed: git)"])

    def test_run_flag_lines(self):
        self.assertEqual(state_now._run_flag_lines({"tasks": {"ok": {"history": [{}]}, "none": {}}}), [])
        lines = state_now._run_flag_lines({"tasks": {"s": {"history": [
            {"denied": ["B", "A", "B"], "main_checkout_changed": ["x"], "hooks_loaded": False, "premise": "Wrong: y"}]}}})
        self.assertEqual(len(lines), 4)
        self.assertIn("refused A, B", lines[0])
        self.assertIn("main checkout changed during its run: x", lines[1])
        self.assertIn("guard hook never fired", lines[2])
        self.assertIn("premise was Wrong: y", lines[3])

    def test_waiting_section_empty_says_nothing(self):
        self.patch(self.R, "drop_landed", lambda st: None)
        self.assertEqual(state_now._waiting_section({}), ["**Waiting on Chuen:**", "- nothing", ""])

    def test_queue_section(self):
        t = types.SimpleNamespace(slug="q", priority="high", kind="bug", title="T", fields={})
        self.patch(self.R, "load_queue", lambda: [t] * 12)
        self.patch(self.R, "why_not_runnable", lambda task, st: None)
        self.patch(self.R, "repos", types.SimpleNamespace(name_of=lambda f, c: ""))
        self.R.QUEUE.mkdir(parents=True, exist_ok=True)
        out = state_now._queue_section({"tasks": {"q": {"attempts": 3}}})
        self.assertEqual(out[0], "**Open queue:** 12 task(s)")
        self.assertEqual(len(out), 12)  # header + 10 listed + blank
        self.assertEqual(out[1], "- [high/bug] T — attempts 3, runnable")
        self.assertEqual(out[-1], "")

    def test_closed_section(self):
        self.assertEqual(state_now._closed_section(NOW), ["**Closed (today + yesterday):**", "- nothing", ""])
        task_file(self.R.ARCHIVE / "2026-12-18" / "a.md", "A")
        task_file(self.R.ARCHIVE / "2026-12-18" / "a.report.md", "Report")
        (self.R.ARCHIVE / "2026-12-18" / "note.md").write_text("no heading", encoding="utf-8")
        task_file(self.R.ARCHIVE / "2026-12-16" / "old.md", "Old")
        self.assertEqual(state_now._closed_section(NOW), ["**Closed (today + yesterday):**", "- 2026-12-18: A", ""])

    def test_runtime_and_spend_lines(self):
        self.patch(self.R, "today_usage", lambda st: dict(USAGE))
        lines = state_now._usage_lines({})
        self.assertIn("5 min his work, 2 min maintenance (maintenance share 29%, cap 30%)", lines[0])
        self.assertIn("$1.25 of the $10.00 cap, 1 run(s) estimated", lines[1])
        self.patch(self.R, "today_usage", lambda st: {"work_s": 0, "maint_s": 0, "estimated_runs": 0, "cost_usd": 0})
        lines = state_now._usage_lines({})
        self.assertIn("maintenance share n/a", lines[0])
        self.assertNotIn("estimated", lines[1])


class SnapshotTest(Fixture):
    def test_build_is_byte_identical_for_a_fixed_fixture(self):
        import power
        R = self.R
        self.patch(R, "now", lambda: NOW)
        self.patch(R, "load_state", lambda: json.loads(json.dumps(STATE)))
        self.patch(R, "aftercare_on", lambda: False)
        self.patch(R, "campaign", types.SimpleNamespace(campaign_line=lambda *a, **k: "**Sprint:** the campaign line"))
        R.LOCK_FILE.write_text(json.dumps({"task": "task-a", "since": "12:00"}), encoding="utf-8")
        self.patch(R, "lane_limited", lambda st, lane: dt.datetime(2026, 12, 18, 15, 30) if lane == "codex" else None)
        self.patch(R, "master_health", types.SimpleNamespace(state_line=lambda r: "MASTER RED"))
        self.patch(R, "default_branch", types.SimpleNamespace(off_default=lambda repo, c: "feature"))
        self.patch(R, "allowance_rows", lambda st: [{"why": "claude 90% left", "mode": "spend"}])
        self.patch(power, "power_status", lambda: "ac")
        self.patch(power, "describe", lambda s, c: "on AC")
        self.patch(power, "override_line", lambda review, c, now: "used once")
        self.patch(power, "text", lambda c, key: "**Battery override:** ")
        task_file(R.PARKED / "p1.md", "Parked one")
        (R.PARKED / "p1.why.txt").write_text("12:00 held for review", encoding="utf-8")
        self.patch(R, "drop_landed", lambda st: None)
        self.patch(R, "merge_waiting", lambda m: m == "waiting")
        queued = types.SimpleNamespace(slug="queued", priority="normal", kind="work", title="Queued title",
                                       fields={"repo": "mmia"})
        R.QUEUE.mkdir(parents=True, exist_ok=True)
        self.patch(R, "load_queue", lambda: [queued])
        self.patch(R, "why_not_runnable", lambda t, st: None)
        self.patch(R, "repos", types.SimpleNamespace(name_of=lambda f, c: f.get("repo", "")))
        task_file(R.ARCHIVE / "2026-12-18" / "a.md", "Done today")
        task_file(R.ARCHIVE / "2026-12-17" / "b.md", "Done yesterday")
        self.patch(R, "today_usage", lambda st: dict(USAGE))
        self.assertEqual(state_now.build(), SNAPSHOT)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
