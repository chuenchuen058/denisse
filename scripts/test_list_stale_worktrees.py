"""list_stale_worktrees on a throwaway git repo: never touches the real one."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import list_stale_worktrees as lsw


def run(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], check=True, capture_output=True)


class StaleWorktrees(unittest.TestCase):
    """One shared repo: git is slow here (about 1 s a call), so build it once."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.main = cls.root / "main"
        cls.main.mkdir()
        run(cls.main, "init", "-b", "master")
        (cls.main / "a.txt").write_text("a")
        run(cls.main, "add", "a.txt")
        run(cls.main, "commit", "-m", "init")
        # run from a separate "current" worktree so the others are candidates
        cls.cur = cls.add("current")
        cls.done = cls.add("done")
        cls.add("wip", commit=True)
        (cls.add("dirty") / "scratch.txt").write_text("x")
        cls.add("later", commit=True)
        run(cls.main, "merge", "--no-ff", "later", "-m", "merge later")
        run(cls.main, "worktree", "add", "--detach", str(cls.root / "det"))
        cls.keep, cls.skipped = [
            {Path(w["path"]).name if isinstance(w, dict) else Path(w[0]).name:
             (w if isinstance(w, dict) else w[1]) for w in part}
            for part in lsw.removable(cls.cur, "master")]

    @classmethod
    def add(cls, name, commit=False):
        path = cls.root / name
        run(cls.main, "worktree", "add", "-b", name, str(path))
        if commit:
            (path / f"{name}.txt").write_text(name)
            run(path, "add", f"{name}.txt")
            run(path, "commit", "-m", name)
        return path

    def listed(self):
        return set(self.keep), self.skipped

    def test_merged_and_clean_is_listed(self):
        self.assertIn("done", self.listed()[0])

    def test_unmerged_is_skipped(self):
        keep, skipped = self.listed()
        self.assertNotIn("wip", keep)
        self.assertEqual(skipped["wip"], "unmerged")

    def test_dirty_is_skipped(self):
        keep, skipped = self.listed()
        self.assertNotIn("dirty", keep)
        self.assertEqual(skipped["dirty"], "dirty")

    def test_main_checkout_and_current_worktree_never_listed(self):
        keep, skipped = self.listed()
        self.assertNotIn("main", keep)
        self.assertNotIn("current", keep)
        self.assertEqual(skipped["current"], "current worktree")

    def test_merged_after_merge_commit_is_listed(self):
        self.assertIn("later", self.listed()[0])

    def test_detached_is_skipped(self):
        self.assertEqual(self.listed()[1]["det"], "detached HEAD")

    def test_main_prints_remove_lines_and_removes_nothing(self):
        done = self.done
        import io
        from contextlib import redirect_stdout, redirect_stderr
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = lsw.main(["--repo", str(self.cur), "--base", "master"])
        self.assertEqual(code, 0)
        self.assertIn("git worktree remove", out.getvalue())
        self.assertTrue(done.exists())

    def test_default_base_finds_master(self):
        self.assertEqual(lsw.default_base(self.main), "master")


if __name__ == "__main__":
    unittest.main()
