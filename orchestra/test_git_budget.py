"""One runner tick's git subprocess budget.

    .venv\Scripts\python.exe -m unittest orchestra.test_git_budget -v

Measured 22 Dec 2026 on a temp repo (one risky PASS: lane, review, integration, merge, sweep):
52 git processes (`git` run through subprocess.run in this process; the fake lane's own are not
counted). After the change: 37. The budget below is 25% under the 52, the task's floor; a new
duplicate rev-parse/diff/status in the tick's path fails this test rather than showing up as
slower suites. Windows spawns a git process in ~30-50 ms, and the suite runs hundreds of ticks.
"""
# checks: slow  (~15s: a real git repo, a fake lane, one tick)
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE.parent))
import test_crash_recovery  # noqa: E402  (the module, not the class: unittest would collect its tests here too)

BASELINE = 52   # git calls in the tick below, before the cache and the HEAD-file read
BUDGET = 39     # BASELINE less 25%, rounded down


class GitBudgetTest(unittest.TestCase):
    # The fixture of CrashRecoveryTest without its tests (a subclass would run all of them again).
    _src = test_crash_recovery.CrashRecoveryTest
    setUp, tearDown, git, add, log, state, sleeper = (
        _src.setUp, _src.tearDown, _src.git, _src.add, _src.log, _src.state, _src.sleeper)
    del _src

    def count_tick(self):
        calls = []
        real = subprocess.run

        def counting(argv, *a, **k):
            if isinstance(argv, list) and argv and argv[0] == "git":
                calls.append(list(argv))
            return real(argv, *a, **k)

        self.add("t1")
        os.environ["FAKE_FILE"] = "orchestra/notes.txt"  # risky path: the reviewer and the integration tree run
        os.environ["FAKE_TEXT"] = "changed\n"
        subprocess.run = counting
        try:
            result = self.R.tick()
        finally:
            subprocess.run = real
        self.assertEqual(result, "PASS")
        return calls

    def test_one_tick_stays_inside_the_git_budget(self):
        calls = self.count_tick()
        self.assertLessEqual(len(calls), BUDGET, "git calls this tick:\n" + "\n".join(" ".join(c) for c in calls))

    def test_the_branch_diff_is_asked_once_per_pass(self):
        calls = self.count_tick()
        asked = [c for c in calls if c[1:3] == ["diff", "--name-only"]]
        keys = [tuple(c) for c in asked]
        self.assertEqual(len(keys), len(set(keys)), f"the same diff asked twice: {keys}")


class HeadFileTest(unittest.TestCase):
    def setUp(self):
        import default_branch
        self.db = default_branch
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        (self.tmp / ".git").mkdir()

    def head(self, text):
        (self.tmp / ".git" / "HEAD").write_text(text, encoding="utf-8")

    def test_a_branch_is_read_without_git(self):
        self.head("ref: refs/heads/feature/x\n")
        self.assertEqual(self.db.current_branch(self.tmp), "feature/x")

    def test_a_detached_head_is_none(self):
        self.head("a" * 40 + "\n")
        self.assertIsNone(self.db.current_branch(self.tmp))

    def test_an_unreadable_head_asks_git(self):
        self.head("ref: refs/heads/.invalid\n")  # reftable repos: the file says nothing
        self.assertEqual(self.db._head_file(self.tmp), (False, None))
        self.assertEqual(self.db._head_file(self.tmp / "nowhere"), (False, None))


if __name__ == "__main__":
    unittest.main()
