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
