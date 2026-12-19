"""Tests for orchestra/leftovers.py: the runner commits a lane's uncommitted work itself.

    .venv\\Scripts\\python.exe orchestra\\test_leftovers.py
Temp git repos only (testing_git.hermetic_git first), so no real repo is touched.
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE.parent))  # testing_git; appended so it never shadows an orchestra module
import leftovers  # noqa: E402
import testing_git  # noqa: E402

os.environ["ORCHESTRA_LIVE_WINDOW"] = "false"
os.environ["ORCHESTRA_TOASTS"] = "false"

SHIPPED = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
CFG = {k: SHIPPED[k] for k in ("leftover_skip", "leftover_max_bytes", "leftover_commit_message")}


def git(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class LeftoversTest(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = testing_git.init_repo(self.tmp / "repo", "-b", "main")
        (self.repo / ".gitignore").write_text("*.log\n.review/*\n", encoding="utf-8")
        (self.repo / "kept.py").write_text("a = 1\n", encoding="utf-8")
        (self.repo / "gone.py").write_text("b = 2\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.base = git(self.repo, "rev-parse", "HEAD")

    def files_in_head(self) -> set[str]:
        return set(git(self.repo, "show", "--name-only", "--format=", "HEAD").splitlines())

    def test_leftovers_get_committed(self):
        (self.repo / "kept.py").write_text("a = 2\n", encoding="utf-8")
        (self.repo / "gone.py").unlink()
        (self.repo / "new dir").mkdir()
        (self.repo / "new dir" / "fresh file.md").write_text("hi\n", encoding="utf-8")
        out = leftovers.commit(self.repo, "2026-12-17T1700-x", CFG)
        self.assertIsNone(out["error"])
        self.assertEqual(sorted(out["committed"]), ["gone.py", "kept.py", "new dir/fresh file.md"])
        self.assertEqual(self.files_in_head(), {"gone.py", "kept.py", "new dir/fresh file.md"})
        msg = git(self.repo, "log", "-1", "--format=%B")
        self.assertIn("2026-12-17T1700-x", msg)
        self.assertIn("(committed by the runner: the lane's commit was refused)", msg)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(out["commit"], git(self.repo, "rev-parse", "--short", "HEAD"))

    def test_ignored_and_secret_looking_files_are_not_committed(self):
        (self.repo / "run.log").write_text("ignored\n", encoding="utf-8")
        (self.repo / ".review").mkdir()
        (self.repo / ".review" / "report.md").write_text("RESULT: PASS\n", encoding="utf-8")
        (self.repo / ".env").write_text("KEY=1\n", encoding="utf-8")
        (self.repo / "server.key").write_text("k\n", encoding="utf-8")
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "credentials.json").write_text("{}\n", encoding="utf-8")
        (self.repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
        git(self.repo, "add", "server.key")  # the lane staged it before its commit was refused
        out = leftovers.commit(self.repo, "s", CFG)
        self.assertIsNone(out["error"])
        self.assertEqual(out["committed"], ["ok.py"])
        self.assertEqual(self.files_in_head(), {"ok.py"})
        skipped = {p for p, _ in out["skipped"]}
        self.assertEqual(skipped, {".env", "server.key", "sub/credentials.json"})
        self.assertNotIn("run.log", skipped)  # ignored: git never lists it, so never a candidate
        self.assertTrue((self.repo / ".env").exists() and (self.repo / "server.key").exists(),
                        "a skipped file stays where it was")
        line = leftovers.odd_line(out)
        self.assertIn("ok.py", line)
        self.assertIn("left uncommitted: ", line)

    def test_review_folder_is_skipped_even_where_it_is_not_ignored(self):
        (self.repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "unignore .review")
        head = git(self.repo, "rev-parse", "HEAD")
        (self.repo / ".review").mkdir()
        (self.repo / ".review" / "task.md").write_text("# t\n", encoding="utf-8")
        out = leftovers.commit(self.repo, "s", CFG)
        self.assertEqual(out["committed"], [])
        self.assertEqual(out["skipped"], [[".review/task.md", "matches leftover_skip"]])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)

    def test_extra_patterns_and_size_limit(self):
        (self.repo / "scan.stl").write_text("solid\n", encoding="utf-8")
        (self.repo / "big.bin").write_bytes(b"x" * 64)
        (self.repo / "small.txt").write_text("y\n", encoding="utf-8")
        out = leftovers.commit(self.repo, "s", dict(CFG, leftover_max_bytes=32), extra_skip=["*.stl"])
        self.assertEqual(out["committed"], ["small.txt"])
        why = dict((p, w) for p, w in out["skipped"])
        self.assertIn("leftover_max_bytes", why["big.bin"])
        self.assertIn("scan.stl", why)

    def test_a_clean_worktree_makes_no_commit(self):
        out = leftovers.commit(self.repo, "s", CFG)
        self.assertEqual(out, {"committed": [], "skipped": [], "commit": None, "error": None})
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertIsNone(leftovers.odd_line(out))

    def test_only_skipped_files_makes_no_commit(self):
        (self.repo / ".env").write_text("KEY=1\n", encoding="utf-8")
        out = leftovers.commit(self.repo, "s", CFG)
        self.assertEqual(out["committed"], [])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.base)

    def test_note_in_report_goes_under_odd(self):
        r = self.tmp / "report.md"
        r.write_text("RESULT: PARTIAL\nODD:\n- none\nCOMMITS: none\n", encoding="utf-8")
        leftovers.note_in_report(r, "runner committed x")
        self.assertEqual(r.read_text(encoding="utf-8"),
                         "RESULT: PARTIAL\nODD:\n- runner committed x\nCOMMITS: none\n")
        r.write_text("RESULT: PASS\nODD:\n- took option a\nCOMMITS: abc\n", encoding="utf-8")
        leftovers.note_in_report(r, "y")
        self.assertEqual(r.read_text(encoding="utf-8"), "RESULT: PASS\nODD:\n- took option a\n- y\nCOMMITS: abc\n")
        r.write_text("RESULT: PASS\nODD: none\n", encoding="utf-8")
        leftovers.note_in_report(r, "z")
        self.assertEqual(r.read_text(encoding="utf-8"), "RESULT: PASS\nODD:\n- z\n")
        r.write_text("RESULT: PASS\n", encoding="utf-8")
        leftovers.note_in_report(r, "w")
        self.assertEqual(r.read_text(encoding="utf-8"), "RESULT: PASS\nODD:\n- w\n")


class RunnerLeftoversTest(unittest.TestCase):
    """Through a real tick with test_runner's fake lane: it writes a file and never commits."""

    def setUp(self):
        testing_git.hermetic_git(self)
        import test_runner as TR
        self.TR = TR
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = testing_git.from_template(self, self.tmp / "repo", TR.build_runner_repo)
        env = {"ORCHESTRA_REPO": str(self.repo), "ORCHESTRA_BACKOFF_MIN": "0",
               "ORCHESTRA_DAILY_SPEND_CAP_USD": "5", "ORCHESTRA_POWER": "ac",
               "ORCHESTRA_TIMEOUT_S": json.dumps({"light": 30, "heavy": 60})}
        for k in TR.FAKE_ENV:
            os.environ.pop(k, None)
        os.environ.update(env)
        import runner
        self.R = importlib.reload(runner)

    def tearDown(self):
        for wt in (self.R.WORKTREES.glob("*") if self.R.WORKTREES.exists() else []):
            self.R.unlink_link(wt / ".venv")
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, slug):
        p = self.R.QUEUE / f"{slug}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.TR.TASK.format(title="t", queue="auto", priority="normal", kind="work",
                                         written="2026-12-17T17:00", gate=self.TR.GATE_OK, extra=""))

    def test_pass_with_uncommitted_work_is_committed_gated_and_merged(self):
        self.add("lo")
        os.environ["FAKE_JUNK"] = "1"  # junk.txt left uncommitted in the worktree
        self.assertEqual(self.R.tick(), "PASS")
        self.assertTrue((self.repo / "junk.txt").exists(), "the runner's commit should have merged")
        self.assertIn("committed by the runner", git(self.repo, "log", "--format=%s", "-5"))
        h = json.loads(self.R.STATE_FILE.read_text())["tasks"]["lo"]["history"][-1]
        self.assertEqual(h["leftovers"]["committed"], ["junk.txt"])
        self.assertIn("pass", h["runner_gate"])
        day = next(self.R.ARCHIVE.iterdir())
        self.assertIn("runner committed the lane's uncommitted work", (day / "lo.report.md").read_text())

    def test_partial_keeps_the_committed_work_on_its_branch(self):
        self.add("lp")
        os.environ["FAKE_JUNK"] = "1"
        os.environ["FAKE_RESULT"] = "PARTIAL"
        self.assertEqual(self.R.tick(), "PARTIAL")
        self.assertFalse((self.repo / "junk.txt").exists(), "a PARTIAL never merges")
        self.assertIn("junk.txt", git(self.repo, "show", "--name-only", "--format=", "review/lp"))
        self.assertIn("runner committed", (self.R.PARKED / "lp.report.md").read_text())

    def test_switched_off_commits_nothing(self):
        os.environ["ORCHESTRA_LEFTOVER_COMMIT"] = "false"
        self.addCleanup(os.environ.pop, "ORCHESTRA_LEFTOVER_COMMIT", None)
        self.R = importlib.reload(self.R)
        self.add("off")
        os.environ["FAKE_JUNK"] = "1"
        os.environ["FAKE_RESULT"] = "PARTIAL"
        self.R.tick()
        self.assertEqual(git(self.repo, "rev-parse", "review/off"), git(self.repo, "rev-parse", "main"))


if __name__ == "__main__":
    unittest.main()
