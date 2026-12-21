"""python -m unittest atrium.test_snapshot -v

atrium/snapshot.py _usage and its helpers: one row per configured model, what it did today,
whether it can take work. Fixture state and a temp .review; the allowance plan, exam scores
and the Ollama probe are stubbed. No Ollama, no GPU, no network."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import snapshot

TODAY = dt.date.today().isoformat()


def hist(lane, end, result="PASS", seconds=120, spent="$0.50"):
    return {"lane": lane, "end": end, "result": result, "seconds": seconds, "spent": spent}


class UsageBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.review = Path(tmp.name)
        self.cfg = snapshot._c()
        self.lanes = [u for u in self.cfg["usage"] if u.get("source") != "ollama" and not u.get("status")]
        self.lane = self.lanes[0]["lane"]
        self.state = {"tasks": {}}
        for p in (mock.patch.object(snapshot, "REVIEW", self.review),
                  mock.patch.object(snapshot, "_state", lambda: self.state),
                  mock.patch.object(snapshot, "_slots", lambda: {}),
                  mock.patch.object(snapshot, "_exam_pass_rates", lambda: {}),
                  mock.patch.object(snapshot, "_allowance", lambda: {}),
                  mock.patch.object(snapshot, "_ollama_status", lambda o: "local-stub"),
                  mock.patch.object(snapshot, "lane_limits", lambda st, now=None: {})):
            p.start()
            self.addCleanup(p.stop)

    def row(self, running=(), lane=None):
        rows = snapshot._usage(list(running))
        return next(r for r in rows if r["lane"] == (lane or self.lane))


class UsageTests(UsageBase):
    def test_empty_state_gives_one_idle_row_per_configured_model(self):
        rows = snapshot._usage([])
        self.assertEqual([r["lane"] for r in rows], [u["lane"] for u in self.cfg["usage"]])
        r = self.row()
        self.assertEqual((r["runs_today"], r["passed_today"], r["minutes_today"], r["est_cost_today"]),
                         (0, 0, 0, 0.0))
        self.assertEqual(r["last_run"], "")
        self.assertEqual(r["status"], self.cfg["usage_status"]["available"])
        self.assertEqual(r["state"], "ok")

    def test_normal_day_counts_runs_passes_minutes_and_cost(self):
        self.state["tasks"] = {"a": {"history": [hist(self.lane, f"{TODAY}T09:05:00", seconds=120, spent="$0.50"),
                                                 hist(self.lane, f"{TODAY}T10:30:00", "FAIL", 60, "$0.25")]}}
        r = self.row()
        self.assertEqual((r["runs_today"], r["passed_today"], r["minutes_today"]), (2, 1, 3))
        self.assertEqual(r["est_cost_today"], 0.75)
        self.assertEqual(r["last_run"], "10:30")

    def test_running_task_marks_lane_busy(self):
        r = self.row([{"task": "t", "lane": self.lane}, {"task": "", "lane": self.lane}])
        self.assertEqual((r["busy"], r["state"]), (1, "busy"))

    def test_malformed_history_records_do_not_break_rows(self):
        self.state["tasks"] = {"a": {"history": [{"lane": self.lane, "end": f"{TODAY}T08:00:00", "spent": None,
                                                  "seconds": 0},
                                                 {"end": None}]}}
        r = self.row()
        self.assertEqual((r["runs_today"], r["est_cost_today"]), (1, 0.0))
        self.assertEqual(self.row(lane=self.cfg["usage"][0]["lane"])["lane"], self.cfg["usage"][0]["lane"])

    def test_boundary_date_only_today_counts(self):
        yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
        self.state["tasks"] = {"a": {"history": [hist(self.lane, f"{yesterday}T23:59:59"),
                                                 hist(self.lane, f"{TODAY}T00:00:00")]}}
        r = self.row()
        self.assertEqual((r["runs_today"], r["last_run"]), (1, "00:00"))

    def test_local_lane_takes_the_ollama_words(self):
        local = [u["lane"] for u in self.cfg["usage"] if u.get("source") == "ollama"]
        if local:
            self.assertEqual(self.row(lane=local[0])["status"], "local-stub")


class HelperTests(UsageBase):
    def test_runs_today_groups_by_lane_and_defaults_missing_lane(self):
        per = snapshot._runs_today({"tasks": {"a": {"history": [hist("x", f"{TODAY}T01:00:00"),
                                                                {"end": f"{TODAY}T02:00:00"}]}}}, TODAY)
        self.assertEqual(per["x"]["runs"], 1)
        self.assertEqual(per["?"]["runs"], 1)

    def test_runs_today_does_not_share_the_blank_record(self):
        snapshot._runs_today({"tasks": {"a": {"history": [hist("x", f"{TODAY}T01:00:00")]}}}, TODAY)
        self.assertEqual(snapshot._NO_RUNS["runs"], 0)

    def test_busy_lanes_ignores_idle_slots(self):
        self.assertEqual(snapshot._busy_lanes([{"task": "t", "lane": "a"}, {"task": "u", "lane": "a"},
                                               {"task": "", "lane": "b"}]), {"a": 2})

    def test_runner_log_limit_in_the_future_limits_the_lane(self):
        # fixed clock: "wall clock + 1h" as HH:MM wraps past midnight when the suite runs at 23:xx
        now = dt.datetime.fromisoformat(f"{TODAY} 12:00")
        (self.review / "runner.log").write_text(
            f"{TODAY}T00:00:00 LIMITED slug lane=zed until 13:00\n", encoding="utf-8")
        limits, said = {}, {}
        snapshot._runner_limits(self.cfg, TODAY, now, limits, said)
        self.assertIn("zed", limits)
        self.assertIn("zed", said)

    def test_runner_log_limit_already_lifted_is_dropped(self):
        (self.review / "runner.log").write_text(f"{TODAY}T00:00:00 LIMITED slug lane=zed until 00:01\n",
                                                encoding="utf-8")
        limits, said = {"zed": "old"}, {"zed": 1}
        snapshot._runner_limits(self.cfg, TODAY, dt.datetime.fromisoformat(f"{TODAY} 12:00"), limits, said)
        self.assertEqual((limits, said), ({}, {}))


if __name__ == "__main__":
    unittest.main()
