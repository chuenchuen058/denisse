"""Tests for orchestra/status.py (state dicts and temp dirs only; no real queue, git or model).

    .venv\\Scripts\\python.exe -m unittest orchestra.test_status -v
"""
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import unittest.mock as mock
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import status as S  # noqa: E402

NOW = dt.datetime(2026, 12, 20, 12, 0)


def hist(end, result="PASS", sha="aaa", seconds=60):
    return {"end": end.isoformat(), "result": result, "prompt_file_sha": sha, "seconds": seconds}


class ByPromptTest(unittest.TestCase):
    def run_by_prompt(self, state, days=7):
        with mock.patch.object(S.R, "now", return_value=NOW):
            return S.by_prompt(state, days)

    def test_groups_counts_and_median(self):
        state = {"tasks": {"t1": {"history": [hist(NOW, "PASS", "aaa", 60), hist(NOW, "FAIL", "aaa", 180),
                                              hist(NOW, "TIMEOUT", "aaa", 120)]},
                           "t2": {"history": [hist(NOW, "PASS", None, "bad")]}}}
        rows = {r["prompt_file_sha"]: r for r in self.run_by_prompt(state)}
        a = rows["aaa"]
        self.assertEqual((a["PASS"], a["FAIL"], a["other"], a["runs"]), (1, 1, 1, 3))
        self.assertEqual(a["median_min"], 2.0)
        self.assertIsNone(rows[None]["median_min"])
        self.assertNotIn("_mins", a)

    def test_old_and_malformed_dates_skipped(self):
        state = {"tasks": {"t": {"history": [hist(NOW - dt.timedelta(days=30)), {"end": "garbage"},
                                             {"result": "PASS"}]}}}
        self.assertEqual(self.run_by_prompt(state), [])

    def test_empty_state_and_newest_first(self):
        self.assertEqual(self.run_by_prompt({}), [])
        state = {"tasks": {"t": {"history": [hist(NOW - dt.timedelta(days=2), sha="old"),
                                             hist(NOW, sha="new")]}}}
        self.assertEqual([r["prompt_file_sha"] for r in self.run_by_prompt(state)], ["new", "old"])


class RenderByPromptTest(unittest.TestCase):
    def test_empty(self):
        self.assertIn("no runs", S.render_by_prompt([], 3))
        self.assertIn("last 3 days", S.render_by_prompt([], 3))

    def test_rows(self):
        row = {"prompt_file_sha": None, "PASS": 2, "PARTIAL": 0, "FAIL": 1, "NO_REPORT": 0, "other": 0,
               "median_min": None, "last": "2026-12-20T12:00:00"}
        out = S.render_by_prompt([row])
        self.assertIn("(unrecorded)", out)
        self.assertIn("2026-12-20T12:00", out)
        self.assertNotIn("no runs", out)


class RecentRunsTest(unittest.TestCase):
    def test_newest_first_limited_and_keys(self):
        state = {"tasks": {"a": {"history": [{"end": "2026-12-01", "result": "PASS", "extra": 1}]},
                           "b": {"history": [{"end": "2026-12-05", "result": "FAIL"},
                                             {"result": "PASS"}]}}}
        runs = S.recent_runs(state, 2)
        self.assertEqual([r["slug"] for r in runs], ["b", "a"])
        self.assertNotIn("extra", runs[1])
        self.assertIsNone(runs[0]["model"])

    def test_empty(self):
        self.assertEqual(S.recent_runs({}), [])


class LockNameTest(unittest.TestCase):
    def test_patterns(self):
        m = S.LOCK_NAME.match("runner.claude.2.lock")
        self.assertEqual((m["lane"], m["slot"]), ("claude", "2"))
        self.assertIsNone(S.LOCK_NAME.match("runner.lock")["lane"])
        self.assertIsNone(S.LOCK_NAME.match("other.lock"))


class RunningTest(unittest.TestCase):
    def test_running_models_no_slug(self):
        self.assertEqual(S._running_models(None), {"model": "default", "actual_model": None})

    def test_running_models_missing_files_tolerated(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(S.R, "QUEUE", Path(d) / "q"), mock.patch.object(S.R, "REPORTS", Path(d) / "r"):
                self.assertEqual(S._running_models("gone"), {"model": "default", "actual_model": None})

    def test_running_models_reads_task_and_log(self):
        with tempfile.TemporaryDirectory() as d:
            q, r = Path(d) / "q", Path(d) / "r"
            q.mkdir(), r.mkdir()
            (r / "t.lane.log").write_text("noise\nmore\n", encoding="utf-8")
            task = mock.Mock(fields={"model": " opus "})
            with mock.patch.object(S.R, "QUEUE", q), mock.patch.object(S.R, "REPORTS", r), \
                    mock.patch.object(S.R, "parse_task", return_value=task), \
                    mock.patch.object(S, "session_model", side_effect=lambda l: "m-1" if l.startswith("more") else None):
                self.assertEqual(S._running_models("t"), {"model": "opus", "actual_model": "m-1"})

    def test_running_reads_locks_and_survives_corrupt(self):
        with tempfile.TemporaryDirectory() as d:
            rev = Path(d)
            (rev / "runner.claude.2.lock").write_text(
                json.dumps({"task": "t", "since": "x", "pid": 5, "repo": "r"}), encoding="utf-8")
            (rev / "runner.lock").write_text("{not json", encoding="utf-8")
            (rev / "runnerX.lock").write_text("{}", encoding="utf-8")  # does not match LOCK_NAME
            with mock.patch.object(S.R, "REVIEW", rev), \
                    mock.patch.object(S, "_running_models", return_value={"model": "default", "actual_model": None}):
                out = {r["lock"]: r for r in S._running()}
        self.assertEqual(set(out), {"runner.claude.2.lock", "runner.lock"})
        self.assertEqual((out["runner.claude.2.lock"]["lane"], out["runner.claude.2.lock"]["slot"]), ("claude", 2))
        self.assertEqual((out["runner.lock"]["lane"], out["runner.lock"]["task"]), ("(single)", None))


def fake_state():
    return {"tasks": {"t": {"attempts": 1, "history": [hist(NOW, "PASS")]}}, "days": {"2026-12-20": {"cost_usd": 1.234}}}


class CollectRenderTest(unittest.TestCase):
    def collect(self, **extra):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            parked, log = d / "parked", d / "log.txt"
            parked.mkdir()
            (parked / "p1.md").write_text("x", encoding="utf-8")
            (parked / "p1.why.txt").write_text("because\nsecond", encoding="utf-8")
            (parked / "p1.report.md").write_text("r", encoding="utf-8")
            (parked / "p2.md").write_text("x", encoding="utf-8")
            log.write_text("\n".join(f"l{i}" for i in range(8)), encoding="utf-8")
            patches = [mock.patch.object(S.R, "now", return_value=NOW),
                       mock.patch.object(S.R, "load_state", return_value=fake_state()),
                       mock.patch.object(S.R, "QUEUE", d / "nope"),
                       mock.patch.object(S.R, "PARKED", parked),
                       mock.patch.object(S.R, "LOG_FILE", log),
                       mock.patch.object(S.R, "allowance_rows", return_value=[]),
                       mock.patch.dict(S.R.C, {"followups_file": ""}),
                       mock.patch.object(S, "_running", return_value=[])]
            patches += extra.get("patches", [])
            for p in patches:
                p.start()
            try:
                return S.collect()
            finally:
                mock.patch.stopall()

    def test_collect(self):
        s = self.collect()
        self.assertEqual(s["parked"], [{"slug": "p1", "why": "because"}, {"slug": "p2", "why": ""}])
        self.assertEqual(s["log_tail"], ["l3", "l4", "l5", "l6", "l7"])
        self.assertEqual(s["today"]["results"], {"PASS": 1})
        self.assertEqual(s["today"]["cost_usd"], 1.23)
        self.assertEqual(s["queue"], [])
        self.assertEqual(s["followups"], [])
        self.assertIn("text", s["power"])

    def test_power_failure_does_not_break_status(self):
        import power
        s = self.collect(patches=[mock.patch.object(power, "power_status", side_effect=RuntimeError("boom"))])
        self.assertIsNone(s["power"]["ac"])
        self.assertIn("boom", s["power"]["text"])

    def test_render_full(self):
        s = self.collect()
        s["running"] = [{"lane": "claude", "slot": 1, "task": None, "since": None, "model": "m",
                         "actual_model": "m2", "repo": "denisse"}]
        s["queue"] = [{"slug": "q", "priority": "normal", "kind": "work", "lane": "claude", "repo": "",
                       "attempts": 0, "why_not_runnable": None}]
        s["followups"] = [{"slug": "f", "when": "w", "blocked": True, "commands": ["cmd"]}]
        s["today"]["estimated_runs"] = 2
        out = S.render(s)
        for frag in ("(starting)", "(actual m2)", "in repo denisse", "q [normal/work/claude, attempts 0]: runnable",
                     "p1: because", "p2: (no why file)", "[BLOCKED]", "    cmd", "(2 estimated)",
                     "Re-queue a parked task", "no allowance model"):
            self.assertIn(frag, out)

    def test_render_empty(self):
        s = self.collect()
        s.update(parked=[], recent=[], log_tail=[], followups=[])
        s["today"]["results"] = {}
        out = S.render(s)
        for frag in ("  nothing", "  empty", "  none", "no runs", "(empty)"):
            self.assertIn(frag, out)
        self.assertNotIn("Re-queue", out)


class MainTest(unittest.TestCase):
    def run_main(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = S.main(argv)
        return rc, buf.getvalue()

    def test_json(self):
        with mock.patch.object(S, "collect", return_value={"a": 1}):
            rc, out = self.run_main(["--json"])
        self.assertEqual((rc, json.loads(out)), (0, {"a": 1}))

    def test_text(self):
        with mock.patch.object(S, "collect", return_value={}), mock.patch.object(S, "render", return_value="TXT"):
            self.assertEqual(self.run_main([]), (0, "TXT\n"))

    def test_by_prompt(self):
        with mock.patch.object(S.R, "load_state", return_value={}):
            rc, out = self.run_main(["--by-prompt"])
            self.assertIn("no runs", out)
            rc2, out2 = self.run_main(["--by-prompt", "--json"])
        self.assertEqual((rc, rc2, json.loads(out2)), (0, 0, []))

    def test_bad_flag_exits(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            S.main(["--nope"])


if __name__ == "__main__":
    unittest.main()
