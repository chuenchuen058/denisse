"""list_stale_worktrees on a throwaway git repo: never touches the real one."""
import subprocess
import sys
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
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

PORCELAIN = """stray line before any worktree
worktree /r/main
HEAD aaa
branch refs/heads/master

worktree /r/locked
branch refs/heads/lk
locked reason text

worktree /r/gone
branch refs/heads/gn
prunable gitdir file points to non-existent location

worktree /r/det
detached

worktree /r/onbase
branch refs/heads/master

worktree /r/um
branch refs/heads/um

worktree /r/dirty
branch refs/heads/dirty

worktree /r/b ok
branch refs/heads/ok2

worktree /r/a
branch refs/heads/ok1
"""

READ_ONLY = {"worktree list --porcelain", "rev-parse --show-toplevel", "merge-base --is-ancestor",
             "status --porcelain", "symbolic-ref --short", "rev-parse --verify"}


class FakeGit:
    """Stands in for lsw.git; records every call and rejects anything but read-only git."""

    def __init__(self, porcelain=PORCELAIN, here="/elsewhere", symref=(1, ""), heads=()):
        self.calls, self.porcelain, self.here = [], porcelain, here
        self.symref, self.heads = symref, set(heads)

    def __call__(self, repo, *args):
        self.calls.append((str(repo), args))
        key = " ".join(args[:3] if args[0] == "worktree" else args[:2])
        assert key in READ_ONLY, f"non read-only git call: {args}"
        if args[0] == "worktree":
            return 0, self.porcelain
        if args[0] == "rev-parse" and args[1] == "--show-toplevel":
            return 0, self.here
        if args[0] == "rev-parse":
            return (0 if args[-1].removeprefix("refs/heads/") in self.heads else 1), ""
        if args[0] == "symbolic-ref":
            return self.symref
        if args[0] == "merge-base":
            return (1 if args[2] == "um" else 0), ""
        if args[0] == "status":
            return 0, ("?? x" if repo == "/r/dirty" else "")
        raise AssertionError(args)


class Branches(unittest.TestCase):
    def removable(self, fake, base="master"):
        with mock.patch.object(lsw, "git", fake):
            return lsw.removable("/r/main", base)

    def test_parse_worktrees_flags(self):
        rows = {r["path"]: r for r in lsw.parse_worktrees(PORCELAIN)}
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows["/r/main"]["branch"], "master")
        self.assertTrue(rows["/r/locked"]["locked"])
        self.assertTrue(rows["/r/gone"]["prunable"])
        self.assertTrue(rows["/r/det"]["detached"])
        self.assertFalse(rows["/r/a"]["locked"] or rows["/r/a"]["prunable"] or rows["/r/a"]["detached"])

    def test_parse_empty(self):
        self.assertEqual(lsw.parse_worktrees(""), [])

    def test_every_skip_reason_and_sorted_deterministic_keep(self):
        keep, skipped = self.removable(FakeGit(here="/r/a"))
        self.assertEqual([w["path"] for w in keep], ["/r/b ok"])
        reasons = dict(skipped)
        self.assertEqual(reasons["/r/a"], "current worktree")
        self.assertEqual(reasons["/r/locked"], "locked")
        self.assertIn("directory missing", reasons["/r/gone"])
        self.assertEqual(reasons["/r/det"], "detached HEAD")
        self.assertEqual(reasons["/r/onbase"], "on base branch master")
        self.assertEqual(reasons["/r/um"], "unmerged")
        self.assertEqual(reasons["/r/dirty"], "dirty")
        self.assertNotIn("/r/main", reasons)

    def test_clean_merged_worktrees_are_kept(self):
        keep, _ = self.removable(FakeGit())
        self.assertEqual([w["path"] for w in keep], ["/r/b ok", "/r/a"])

    def test_no_branch_counts_as_detached(self):
        fake = FakeGit(porcelain="worktree /r/main\nbranch refs/heads/master\n\nworktree /r/x\nHEAD abc\n")
        keep, skipped = self.removable(fake)
        self.assertEqual((keep, skipped), ([], [("/r/x", "detached HEAD")]))

    def test_only_main_checkout_gives_nothing(self):
        fake = FakeGit(porcelain="worktree /r/main\nbranch refs/heads/master\n")
        self.assertEqual(self.removable(fake), ([], []))

    def test_not_a_repo_exits(self):
        with mock.patch.object(lsw, "git", lambda *a: (128, "")):
            with self.assertRaises(SystemExit):
                lsw.removable("/nope", "master")

    def test_default_base_from_remote_head(self):
        with mock.patch.object(lsw, "git", FakeGit(symref=(0, "origin/trunk"))):
            self.assertEqual(lsw.default_base("/r"), "trunk")

    def test_default_base_falls_back_to_main(self):
        with mock.patch.object(lsw, "git", FakeGit(heads={"main"})):
            self.assertEqual(lsw.default_base("/r"), "main")

    def test_default_base_none(self):
        with mock.patch.object(lsw, "git", FakeGit()):
            self.assertIsNone(lsw.default_base("/r"))

    def test_quote(self):
        self.assertEqual(lsw.quote("/a b"), '"/a b"')
        self.assertEqual(lsw.quote("/ab"), "/ab")

    def run_main(self, fake, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(lsw, "git", fake), redirect_stdout(out), redirect_stderr(err):
            code = lsw.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_main_prints_remove_commands_and_summary(self):
        fake = FakeGit()
        code, out, err = self.run_main(fake, "--repo", "/r/main", "--base", "master")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ['git worktree remove "/r/b ok"', "git worktree remove /r/a"])
        self.assertIn("# 2 removable, 6 skipped (base: master)", err)
        self.assertIn("skipped /r/dirty: dirty", err)
        # read-only: FakeGit asserts every call; also no remove/branch/prune ever issued
        verbs = {c[1][0] for c in fake.calls}
        self.assertFalse(verbs & {"remove", "branch", "prune", "reset", "checkout", "clean"})

    def test_main_empty_list_is_clear(self):
        fake = FakeGit(porcelain="worktree /r/main\nbranch refs/heads/master\n")
        code, out, err = self.run_main(fake, "--repo", "/r/main", "--base", "master")
        self.assertEqual((code, out), (0, ""))
        self.assertIn("# 0 removable, 0 skipped (base: master)", err)

    def test_main_without_base_uses_default(self):
        fake = FakeGit(symref=(0, "origin/master"))
        code, _, err = self.run_main(fake, "--repo", "/r/main")
        self.assertEqual(code, 0)
        self.assertIn("base: master", err)

    def test_main_no_base_found_returns_2(self):
        code, out, err = self.run_main(FakeGit(), "--repo", "/r/main")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("pass --base", err)

    def test_script_source_has_no_write_git_verbs(self):
        src = Path(lsw.__file__).read_text(encoding="utf-8")
        for verb in ('"remove"', '"prune"', '"branch", "-d', '"reset"', '"clean"'):
            self.assertNotIn(verb, src)


if __name__ == "__main__":
    unittest.main()
