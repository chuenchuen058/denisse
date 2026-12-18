"""Direct unit tests for the small helpers integrate() is built from (runner.py). Git, the lock
and the checks are stubbed, so these never touch a repo.

    .venv\\Scripts\\python.exe orchestra\\test_integrate_helpers.py
"""
import contextlib
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["ORCHESTRA_LIVE_WINDOW"] = "false"
os.environ["ORCHESTRA_TOASTS"] = "false"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE.parent))
import runner as R  # noqa: E402


def out(text=""):
    return SimpleNamespace(stdout=text, returncode=0)


def target(**kw):
    base = dict(home=True, land_ref="main", land_on="main", name="repo", never_commit=[])
    base.update(kw)
    return SimpleNamespace(**base)


@contextlib.contextmanager
def no_lock(*a, **k):
    yield


class FakeLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Helpers(unittest.TestCase):
    task = SimpleNamespace(slug="t")

    def patch(self, name, value):
        p = mock.patch.object(R, name, value)
        p.start()
        self.addCleanup(p.stop)
        return value

    # --- _recover_merged
    def test_recover_nothing_ahead_and_not_on_master_is_no_commits(self):
        self.patch("merged_already", lambda b: None)
        self.assertEqual(R._recover_merged(self.task, "b", {}, None), "no commits")

    def test_recover_records_the_found_merge_and_pushes_it(self):
        self.patch("merged_already", lambda b: "abcdef123456")
        self.patch("git", lambda *a, **k: out("parentsha\n"))
        self.patch("log", lambda m: None)
        self.patch("_FileLock", FakeLock)
        pushed, rec = [], {}
        self.assertEqual(R._recover_merged(self.task, "b", rec, lambda: pushed.append(1)), "merged")
        self.assertEqual((rec["base"], rec["commit"], rec["tries"]), ("parentsha", "abcdef123456", 0))
        self.assertTrue(rec["checks"][0].startswith("recovered"))
        self.assertEqual(pushed, [1])

    # --- _off_default_park
    def test_off_default_park_only_for_the_home_repo(self):
        self.patch("default_branch", SimpleNamespace(off_default=lambda r, c: "side",
                                                    park_reason=lambda off, slug: f"parked {off} {slug}"))
        self.assertEqual(R._off_default_park(self.task, target()), "parked side t")
        self.assertIsNone(R._off_default_park(self.task, target(home=False)))

    def test_off_default_park_none_when_on_the_default(self):
        self.patch("default_branch", SimpleNamespace(off_default=lambda r, c: None))
        self.assertIsNone(R._off_default_park(self.task, target()))

    # --- _clash_outcome
    def test_clash_outcome_names_the_files(self):
        self.patch("dirty_clash", lambda b: ["a.py", "b.py"])
        self.assertEqual(R._clash_outcome("b"),
                         "main checkout has uncommitted changes to a.py, b.py; merge by hand")

    def test_clash_outcome_none_when_clean(self):
        self.patch("dirty_clash", lambda b: [])
        self.assertIsNone(R._clash_outcome("b"))

    # --- _never_commit_park
    def test_never_commit_park_skipped_without_a_rule(self):
        self.patch("git", lambda *a, **k: self.fail("git must not run"))
        self.assertIsNone(R._never_commit_park("b", target()))

    def test_never_commit_park_lists_banned_files(self):
        self.patch("git", lambda *a, **k: out("x\ny\n"))
        self.patch("repos", SimpleNamespace(never_commit_hits=lambda files, rules: ["y"]))
        self.patch("C", {"repo_never_commit_park": "{repo}|{files}|{land_on}"})
        self.assertEqual(R._never_commit_park("b", target(never_commit=["y"])), "repo|y|main")

    def test_never_commit_park_none_when_nothing_banned(self):
        self.patch("git", lambda *a, **k: out("x\n"))
        self.patch("repos", SimpleNamespace(never_commit_hits=lambda files, rules: []))
        self.assertIsNone(R._never_commit_park("b", target(never_commit=["y"])))

    # --- _refusal_before_testing
    def test_refusal_order_is_off_default_then_never_commit_then_clash(self):
        calls = []
        self.patch("_off_default_park", lambda task, t: calls.append("off") or None)
        self.patch("_never_commit_park", lambda b, t: calls.append("never") or "banned")
        self.patch("_clash_outcome", lambda b: calls.append("clash") or "clash")
        self.assertEqual(R._refusal_before_testing(self.task, "b", target()), "banned")
        self.assertEqual(calls, ["off", "never"])

    def test_refusal_none_when_all_clear(self):
        self.patch("_off_default_park", lambda task, t: None)
        self.patch("_never_commit_park", lambda b, t: None)
        self.patch("_clash_outcome", lambda b: None)
        self.assertIsNone(R._refusal_before_testing(self.task, "b", target()))

    # --- _test_and_judge
    def judge(self, commit="c", checks=(True, ["gate: pass"]), before_land=None, judged=None):
        self.patch("check_combined", lambda task, wt: checks)
        self.patch("merge_diff_digest", lambda base, c: "D")
        self.patch("log", lambda m: None)
        rec = {}
        return R._test_and_judge(self.task, Path("wt"), "basesha123", commit, "detail", rec, before_land, judged), rec

    def test_judge_no_commit_returns_the_merge_detail(self):
        (stop, judged), _ = self.judge(commit=None, judged="J")
        self.assertEqual((stop, judged), ("detail", "J"))

    def test_judge_failed_checks_park_with_the_last_check(self):
        (stop, _), rec = self.judge(checks=(False, ["gate: pass", "repo gate: fail: boom"]))
        self.assertIn("fails: repo gate: fail: boom", stop)
        self.assertIn("basesha1", stop)
        self.assertEqual(rec["checks"][-1], "repo gate: fail: boom")

    def test_judge_without_before_land_passes_through(self):
        (stop, judged), _ = self.judge()
        self.assertEqual((stop, judged), (None, None))

    def test_judge_runs_before_land_once_and_remembers_the_digest(self):
        seen = []
        (stop, judged), _ = self.judge(before_land=lambda wt, b, c: seen.append((b, c)))
        self.assertEqual((stop, judged, seen), (None, "D", [("basesha123", "c")]))

    def test_judge_skips_before_land_for_an_already_cleared_diff(self):
        (stop, judged), _ = self.judge(before_land=lambda *a: self.fail("judged twice"), judged="D")
        self.assertEqual((stop, judged), (None, "D"))

    def test_judge_rejudges_a_different_diff(self):
        (stop, judged), _ = self.judge(before_land=lambda *a: None, judged="OLD")
        self.assertEqual((stop, judged), (None, "D"))

    def test_judge_a_stop_is_returned_and_not_remembered(self):
        (stop, judged), _ = self.judge(before_land=lambda *a: "parked: no", judged="OLD")
        self.assertEqual((stop, judged), ("parked: no", "OLD"))

    # --- _land_if_unmoved
    def land(self, head="base", clash=None, off=None, how=None, t=None):
        self.patch("_FileLock", FakeLock)
        self.patch("git", lambda *a, **k: out(head + "\n"))
        self.patch("log", lambda m: None)
        self.patch("_clash_outcome", lambda b: clash)
        self.patch("_off_default_park", lambda task, t: off)
        self.patch("land", lambda commit, base: how)
        events = []
        self.patch("master_health", SimpleNamespace(after_merge=lambda mod, c, checks: events.append("health")))
        res = R._land_if_unmoved(self.task, "b", t or target(), "base", "c", {"checks": []},
                                 lambda: events.append("pushed"))
        return res, events

    def test_land_none_when_master_moved(self):
        self.assertEqual(self.land(head="other"), (None, []))

    def test_land_merged_runs_health_then_push(self):
        self.assertEqual(self.land(), ("merged", ["health", "pushed"]))

    def test_land_other_repo_skips_master_health(self):
        self.assertEqual(self.land(t=target(home=False)), ("merged", ["pushed"]))

    def test_land_stops_on_a_late_clash_or_branch_switch(self):
        self.assertEqual(self.land(clash="clash"), ("clash", []))
        self.assertEqual(self.land(off="parked: off"), ("parked: off", []))

    def test_land_returns_lands_refusal_without_pushing(self):
        self.assertEqual(self.land(how="refused"), ("refused", []))


if __name__ == "__main__":
    unittest.main()
