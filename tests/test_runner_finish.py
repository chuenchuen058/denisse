"""runner.finish() was split into small helpers; these pin the outcome handling of each.

    python tests/test_runner_finish.py
Temp ORCHESTRA_REPO; park, log and _after_pass are mocked, so no git, lane or queue is touched.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="runner_finish_"))
os.environ["ORCHESTRA_REPO"] = str(TMP)  # before runner is imported: REVIEW is fixed at import
os.environ.setdefault("ORCHESTRA_POWER", "ac")
os.environ["ORCHESTRA_LIVE_WINDOW"] = "false"
os.environ["ORCHESTRA_TOASTS"] = "false"
sys.path.insert(0, str(ROOT / "orchestra"))
import runner  # noqa: E402
import aftercare  # noqa: E402


def task():
    return mock.Mock(slug="t", weight="light", lane="claude", fields={})


class OutcomeHandling(unittest.TestCase):
    def guarded(self, after_pass):
        entry, ts = {}, {}
        with mock.patch.object(runner, "_after_pass", after_pass), mock.patch.object(runner, "park") as park, \
                mock.patch.object(runner, "log"):
            result = runner._guarded_after_pass(task(), {}, ts, entry, Path("wt"), "br", Path("r.md"), [], True)
        return result, entry, ts, park

    def test_merged_pass_returns_the_after_pass_result(self):
        result, entry, ts, park = self.guarded(mock.Mock(return_value="PASS"))
        self.assertEqual(result, "PASS")
        park.assert_not_called()
        self.assertNotIn("crash", entry)

    def test_failed_gate_stage_crash_parks_and_keeps_branch(self):
        def boom(*a):
            raise RuntimeError("gate blew up")  # progress["stage"] is still "gate"
        result, entry, ts, park = self.guarded(boom)
        self.assertEqual(result, "RUNNER-CRASHED")
        self.assertTrue(entry["crash"].startswith("gate:"))
        self.assertEqual(ts["last_result"], "RUNNER_CRASH")
        self.assertIn("Branch br kept", park.call_args[0][1])

    def test_partial_parks_without_blind_rerun(self):
        info = {"result": "PARTIAL", "human": "none"}
        with mock.patch.object(runner, "park") as park:
            runner._park_or_retry(task(), {"attempts": 1}, info, None, Path("r.md"))
        self.assertIn("PARTIAL: a blind re-run", park.call_args[0][1])

    def test_guard_hook_refusals_are_read_from_the_hook_log(self):
        wt = TMP / "wt_guard_read"
        (wt / ".review").mkdir(parents=True, exist_ok=True)
        (wt / ".review" / "hook.log").write_text(
            "Bash ok\nBash DENY Denied by the Orchestra guard (pushing is Chuen's step).\n"
            "Write DENY Writes must stay inside this task's worktree\n"
            "Bash DENY Denied by the Orchestra guard (pushing is Chuen's step).\nEdit ok\n", encoding="utf-8")
        self.assertEqual(runner._guard_refusals(wt), [
            "Bash: Denied by the Orchestra guard (pushing is Chuen's step).",
            "Write: Writes must stay inside this task's worktree"])
        self.assertEqual(runner._guard_refusals(TMP / "no_such_wt"), [])

    def test_guard_hook_refused_partial_is_parked_unmerged_with_the_refusal_logged(self):
        wt = TMP / "wt_guard_partial"
        (wt / ".review").mkdir(parents=True, exist_ok=True)
        why = "Denied by the Orchestra guard (the runner manages worktrees)."
        (wt / ".review" / "hook.log").write_text(f"Bash ok\nBash DENY {why}\n", encoding="utf-8")
        reports = TMP / "reports_guard"
        reports.mkdir(exist_ok=True)
        t = task()
        t.slug = "guarded"
        (reports / "guarded.md").write_text(
            "RESULT: PARTIAL\nGATE: not run\nHUMAN: none\nPREMISE: right\nDONE:\n- most\n"
            f"NOT DONE:\n- worktree remove: guard hook refused it ({why})\n", encoding="utf-8")
        state = {"durations": {}}
        ts = {"attempts": 1, "history": []}
        with mock.patch.object(runner, "REPORTS", reports), mock.patch.object(runner, "log") as log, \
                mock.patch.object(runner, "park") as park, mock.patch.object(runner, "_after_pass") as after, \
                mock.patch.object(runner, "task_state", return_value=ts), \
                mock.patch.object(runner, "lane_result", return_value={}), \
                mock.patch.object(runner, "charge", return_value="$0"), \
                mock.patch.object(runner, "provenance_fields", return_value={"prompt_sha": "x", "tokens": None}), \
                mock.patch.object(runner, "record_allowance_run"), \
                mock.patch.object(runner, "commit_leftovers", return_value=None), \
                mock.patch.object(runner, "main_checkout_status", return_value=set()), \
                mock.patch.object(runner, "append_ledger_entry"), \
                mock.patch.object(runner, "_model_outcome", return_value=None):
            result = runner.finish(t, state, wt, "br", "ran", 30)
        self.assertEqual(result, "PARTIAL")
        after.assert_not_called()  # never merged
        self.assertEqual(ts["last_result"], "PARTIAL")
        self.assertEqual(ts["history"][-1]["guard_refused"], [f"Bash: {why}"])
        logged = "\n".join(str(c.args[0]) for c in log.call_args_list)
        self.assertIn(f"GUARD REFUSED guarded (PARTIAL): Bash: {why}", logged)
        reason = park.call_args[0][1]
        self.assertIn("PARTIAL: a blind re-run", reason)
        self.assertIn(why, reason)

    def finish_with_report(self, slug, report_text):
        reports = TMP / f"reports_{slug}"
        reports.mkdir(exist_ok=True)
        t = task()
        t.slug = slug
        (reports / f"{slug}.md").write_text(report_text, encoding="utf-8")
        ts = {"attempts": 1, "history": []}
        with mock.patch.object(runner, "REPORTS", reports), mock.patch.object(runner, "REVIEW", TMP), \
                mock.patch.object(runner, "log") as log, \
                mock.patch.object(runner, "park") as park, mock.patch.object(runner, "_after_pass") as after, \
                mock.patch.object(runner, "task_state", return_value=ts), \
                mock.patch.object(runner, "lane_result", return_value={}), \
                mock.patch.object(runner, "charge", return_value="$0"), \
                mock.patch.object(runner, "provenance_fields", return_value={"prompt_sha": "x", "tokens": None}), \
                mock.patch.object(runner, "record_allowance_run"), \
                mock.patch.object(runner, "commit_leftovers", return_value=None), \
                mock.patch.object(runner, "main_checkout_status", return_value=set()), \
                mock.patch.object(runner, "append_ledger_entry"), \
                mock.patch.object(runner, "_model_outcome", return_value=None):
            result = runner.finish(t, {"durations": {}}, TMP / f"wt_{slug}", "br", "ran", 30)
        after.assert_not_called()  # never merged
        return result, ts, park, log

    def test_guard_only_partial_is_parked_blocked_with_the_command_listed_not_run(self):
        cmd = "git push origin HEAD:master"
        result, ts, park, log = self.finish_with_report(
            "blocked", "RESULT: PARTIAL\nGATE: ok\nHUMAN: none\nPREMISE: right\nDONE:\n- all of it\n"
                       f"NOT DONE:\n- {runner.C['followup_refused_mark']} `{cmd}`\nCOMMITS: abc\n")
        self.assertEqual(result, "PARTIAL")  # the result merge/waiting logic reads is unchanged
        reason = park.call_args[0][1]
        self.assertTrue(reason.startswith("BLOCKED"), reason)
        self.assertIn(f"`{cmd}`", reason)
        self.assertEqual(ts["history"][-1]["manual_followups"], [cmd])
        self.assertIn(cmd, ts["history"][-1]["blocked"])
        saved = aftercare.read_followups(TMP / runner.C["followups_file"])
        self.assertEqual(saved["blocked"]["commands"], [cmd])
        self.assertTrue(saved["blocked"]["blocked"])

    def test_partial_with_real_work_left_is_not_blocked_but_still_lists_the_command(self):
        cmd = "git worktree remove C:\\wt\\x"
        result, ts, park, log = self.finish_with_report(
            "mixed", "RESULT: PARTIAL\nGATE: ok\nHUMAN: none\nPREMISE: right\nDONE:\n- some\n"
                     f"NOT DONE:\n- {runner.C['followup_refused_mark']} {cmd}\n- the tests\nCOMMITS: none\n")
        self.assertEqual(result, "PARTIAL")
        self.assertIn("PARTIAL: a blind re-run", park.call_args[0][1])
        self.assertNotIn("blocked", ts["history"][-1])
        self.assertEqual(ts["history"][-1]["manual_followups"], [cmd])

    def test_human_question_parks_first(self):
        info = {"result": "FAIL", "human": "ok to spend?"}
        with mock.patch.object(runner, "park") as park:
            runner._park_or_retry(task(), {"attempts": 1}, info, "esc", Path("r.md"))
        self.assertIn("waiting on Chuen: ok to spend?", park.call_args[0][1])

    def test_failed_result_that_escalates_is_set_aside_for_retry(self):
        report = TMP / "t.md"
        report.write_text("x", encoding="utf-8")
        info = {"result": "FAIL", "human": "none"}
        with mock.patch.object(runner, "park") as park, mock.patch.object(runner, "REPORTS", TMP), \
                mock.patch.dict(runner.C, {"infra_retries": 3}):
            runner._park_or_retry(task(), {"attempts": 1}, info, "next-model", report)
        park.assert_not_called()
        self.assertTrue((TMP / "t.attempt1.md").exists())
        self.assertFalse(report.exists())

    def test_too_many_attempts_parks(self):
        info = {"result": "FAIL", "human": "none"}
        with mock.patch.object(runner, "park") as park, mock.patch.dict(runner.C, {"infra_retries": 1}):
            runner._park_or_retry(task(), {"attempts": 2}, info, "esc", Path("r.md"))
        self.assertIn("FAIL again after 2 attempts", park.call_args[0][1])

    def test_aborted_run_is_a_timeout_with_the_charge_note(self):
        state = {"durations": {}}
        info = runner._read_outcome(task(), state, TMP / "none.md", "TIMEOUT", 90, 60, "cut at limit")
        self.assertEqual(info["result"], "TIMEOUT")
        self.assertEqual(info["note"], "killed after 90s (charged 60s of 90s: cut at limit)")
        self.assertEqual(state["durations"], {}, "a timeout is not a duration sample")

    def test_report_records_duration_but_no_report_does_not(self):
        state = {"durations": {}}
        rep = TMP / "r.md"
        rep.write_text("RESULT: PASS\nGATE: ok\nHUMAN: none\nPREMISE: right\n", encoding="utf-8")
        info = runner._read_outcome(task(), state, rep, "ran", 90, 60, None)
        self.assertEqual((info["result"], state["durations"]), ("PASS", {"light": [60]}))
        state = {"durations": {}}
        info = runner._read_outcome(task(), state, TMP / "missing.md", "ran", 90, 60, None)
        self.assertEqual((info["result"], state["durations"]), ("NO_REPORT", {}))

    def test_history_entry_carries_optional_fields_only_when_set(self):
        t = task()
        t.fields = {"lane-from": "codex"}
        info = {"result": "PASS", "note": "n", "premise": "right"}
        e = runner._history_entry(t, info, 5, "$0", {}, {"prompt_sha": "x"}, [], True, {"a": 1}, None, 5, "run1")
        self.assertEqual((e["fallback_from"], e["leftovers"], e["run"]), ("codex", {"a": 1}, "run1"))
        self.assertNotIn("charged_s", e)
        self.assertNotIn("lane_asked", e)


if __name__ == "__main__":
    unittest.main()
