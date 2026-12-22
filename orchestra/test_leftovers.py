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


class WorktreeCleanupTest(unittest.TestCase):
    """classify_worktree / removable / removal_lines on real temp worktrees."""

    def setUp(self):
        testing_git.hermetic_git(self)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = testing_git.init_repo(self.tmp / "repo", "-b", "main")
        (self.repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.wts = self.tmp / "wts"
        self.wts.mkdir()

    def add(self, name):
        wt = self.wts / name
        git(self.repo, "worktree", "add", "-q", "-b", "review/" + name.replace(" ", "-"), str(wt))
        return wt

    def kind(self, wt, current=None):
        return leftovers.classify_worktree(self.repo, wt, "main", current)

    def test_merged_and_clean_is_ok(self):
        self.assertEqual(self.kind(self.add("merged")), leftovers.OK)

    def test_branch_merged_after_commits_is_ok(self):
        wt = self.add("done")
        (wt / "b.py").write_text("b = 1\n", encoding="utf-8")
        git(wt, "add", "b.py")
        git(wt, "commit", "-qm", "work")
        self.assertEqual(self.kind(wt), leftovers.UNMERGED)
        git(self.repo, "merge", "-q", "--no-ff", "review/done", "-m", "merge")
        self.assertEqual(self.kind(wt), leftovers.OK)

    def test_head_as_base_means_the_main_checkouts_head(self):
        # the runner's land_ref for its own repo is "HEAD"; inside a worktree that is its own tip
        wt = self.add("ahead")
        (wt / "b.py").write_text("b = 1\n", encoding="utf-8")
        git(wt, "add", "b.py")
        git(wt, "commit", "-qm", "work")
        rows = leftovers.removable(self.repo, "HEAD", root=self.wts)
        self.assertEqual([r[0] for r in rows], [leftovers.UNMERGED])
        self.assertEqual(leftovers.removable(self.repo, "no-such-base", root=self.wts)[0][0],
                         leftovers.UNMERGED)

    def test_uncommitted_and_untracked_are_dirty(self):
        wt = self.add("edited")
        (wt / "a.py").write_text("a = 2\n", encoding="utf-8")
        self.assertEqual(self.kind(wt), leftovers.DIRTY)
        wt2 = self.add("untracked")
        (wt2 / "new.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.kind(wt2), leftovers.DIRTY)

    def test_dirty_and_unmerged_reads_dirty(self):
        wt = self.add("both")
        (wt / "b.py").write_text("b\n", encoding="utf-8")
        git(wt, "add", "b.py")
        git(wt, "commit", "-qm", "work")
        (wt / "a.py").write_text("a = 3\n", encoding="utf-8")
        self.assertEqual(self.kind(wt), leftovers.DIRTY)

    def test_current_task_worktree_is_never_ok(self):
        wt = self.add("running")  # merged and clean, so only being current protects it
        self.assertEqual(self.kind(wt, current=wt), leftovers.CURRENT)

    def test_main_checkout_and_missing_folder(self):
        self.assertEqual(self.kind(self.repo), leftovers.MAIN)
        wt = self.add("gone")
        shutil.rmtree(wt, ignore_errors=True)
        self.assertEqual(self.kind(wt), leftovers.MISSING)

    def test_unknown_base_is_not_safe(self):
        wt = self.add("nobase")
        self.assertEqual(leftovers.classify_worktree(self.repo, wt, "no-such-branch"), leftovers.UNMERGED)

    def test_removal_lines_only_for_ok_and_quoted(self):
        ok = self.add("ok one")
        dirty = self.add("dirty")
        (dirty / "x.txt").write_text("x\n", encoding="utf-8")
        cur = self.add("cur")
        rows = leftovers.removable(self.repo, "main", current=cur, root=self.wts)
        self.assertEqual({Path(p).name: k for k, p, _b in rows},
                         {"ok one": "ok", "dirty": "dirty", "cur": "current"})
        lines = leftovers.removal_lines(rows)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith('git worktree remove "') and lines[0].endswith('ok one"'))
        text = leftovers.report(rows)
        self.assertIn("1 ok, 1 dirty, 0 unmerged, 1 current", text)
        self.assertNotIn("remove \"" + str(dirty), text)

    def test_root_filter_skips_other_folders(self):
        self.add("inside")
        other = self.tmp / "elsewhere"
        git(self.repo, "worktree", "add", "-q", "-b", "other", str(other))
        rows = leftovers.removable(self.repo, "main", root=self.wts)
        self.assertEqual([Path(p).name for _k, p, _b in rows], ["inside"])

    def test_cli_prints_lines_and_removes_nothing(self):
        wt = self.add("cli")
        r = subprocess.run([sys.executable, str(HERE / "leftovers.py"), "--repo", str(wt), "--base", "main",
                            "--current", str(self.add("me")), "--root", str(self.wts)],
                           capture_output=True, text=True, check=True)
        self.assertIn("git worktree remove", r.stdout)
        self.assertIn("1 current", r.stdout)
        self.assertTrue(wt.is_dir())


class NotDoneListTest(unittest.TestCase):
    """The tracked NOT DONE list: only PARTIAL reports feed it."""

    def report(self, result, not_done):
        body = f"RESULT: {result}\nGATE: x\nHUMAN: none\nDONE:\n- a\n"
        if not_done is not None:
            body += "NOT DONE:\n" + "".join(f"- {i}\n" for i in not_done)
        return body + "ODD:\n- none\nCOMMITS: none\n"

    def test_items_only_from_partial_and_empty_cases(self):
        self.assertEqual(leftovers.not_done_items(self.report("PARTIAL", ["one", "two"])), ["one", "two"])
        self.assertEqual(leftovers.not_done_items(self.report("FAIL", ["one"])), [])
        self.assertEqual(leftovers.not_done_items(self.report("PASS", ["one"])), [])
        self.assertEqual(leftovers.not_done_items(self.report("PARTIAL", None)), [])
        self.assertEqual(leftovers.not_done_items(self.report("PARTIAL", [])), [])
        self.assertEqual(leftovers.not_done_items(self.report("PARTIAL", ["none"])), [])

    def test_collects_exactly_the_open_items_of_partial_reports(self):
        # Fixture: 8 open items across 3 PARTIAL reports; the FAIL, PASS and section-less
        # PARTIAL reports add nothing.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        files = {
            "parked/2026-12-12T0036-context.report.md": self.report(
                "PARTIAL", ["Commit the atrium/context.py diff in the main checkout",
                            "Commit config.json", "Commit test_context.py"]),
            "parked/2026-12-12T0238-links.report.md": self.report(
                "PARTIAL", ["Merge Links.md into Atlas/Links.md", "refused: git merge x"]),
            "reports/2026-12-12T0340-dispatch.report.md": self.report(
                "PARTIAL", ["Remove the old branch", "Remove the old worktree", "Re-run the gate"]),
            "reports/2026-12-13T0000-fail.report.md": self.report("FAIL", ["not tracked"]),
            "reports/2026-12-13T0100-pass.report.md": self.report("PASS", ["not tracked"]),
            "reports/2026-12-13T0200-bare.report.md": self.report("PARTIAL", None),
        }
        for rel, text in files.items():
            f = tmp / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        entries = leftovers.collect_not_done(tmp, SHIPPED["not_done_globs"])
        self.assertEqual([i for _r, i in entries], [
            "Commit the atrium/context.py diff in the main checkout", "Commit config.json",
            "Commit test_context.py", "Merge Links.md into Atlas/Links.md", "refused: git merge x",
            "Remove the old branch", "Remove the old worktree", "Re-run the gate"])
        self.assertEqual({r for r, _i in entries}, {
            "2026-12-12T0036-context", "2026-12-12T0238-links", "2026-12-12T0340-dispatch"})
        repo = tmp / "repo"
        self.assertEqual(leftovers.write_not_done(tmp, repo, SHIPPED), entries)
        text = (repo / SHIPPED["not_done_file"]).read_text(encoding="utf-8")
        self.assertIn("## 2026-12-12T0238-links\n- Merge Links.md into Atlas/Links.md", text)
        self.assertIn("8 open item(s)", text)
        self.assertNotIn("not tracked", text)


FIXTURES = HERE / "fixtures" / "not_done"
PARTIAL_ITEMS = ["Backfill the list from the real report archive on Chuen's machine",
                 "refused: git push origin HEAD:master"]
TIMEOUT_ITEMS = ["Move the theme picker to the new tab", "Re-run the gate after the split"]


class RecordNotDoneTest(unittest.TestCase):
    """The runner's hook (record_not_done): one report's text in, its items added to the list."""

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.out = self.repo / SHIPPED["not_done_file"]
        self.partial = (FIXTURES / "partial.report.md").read_text(encoding="utf-8")
        # A lane killed mid-write: its report has no RESULT line, only the runner's verdict says TIMEOUT.
        self.timeout = (FIXTURES / "timeout.report.md").read_text(encoding="utf-8")

    def record(self, rid, text, result=None):
        return leftovers.record_not_done(self.repo, SHIPPED, rid, text, result)

    def test_partial_and_timeout_reports_add_every_item(self):
        self.assertEqual([i for _r, i in self.record("t-partial", self.partial, "PARTIAL")], PARTIAL_ITEMS)
        self.assertEqual([i for _r, i in self.record("t-timeout", self.timeout, "TIMEOUT")], TIMEOUT_ITEMS)
        self.assertEqual(leftovers.read_not_done(self.out),
                         [("t-partial", i) for i in PARTIAL_ITEMS] + [("t-timeout", i) for i in TIMEOUT_ITEMS])

    def test_timeout_needs_the_runner_verdict(self):
        self.assertEqual(self.record("t-timeout", self.timeout), [], "no RESULT line and no verdict: not counted")
        self.assertFalse(self.out.exists())

    def test_a_rerun_adds_nothing_twice_and_keeps_what_is_there(self):
        self.out.parent.mkdir(parents=True)
        self.out.write_text(leftovers.render_not_done([("older", "an item from an earlier run")]), encoding="utf-8")
        self.record("t-partial", self.partial, "PARTIAL")
        before = self.out.read_text(encoding="utf-8")
        self.assertEqual(self.record("t-partial", self.partial, "PARTIAL"), [], "the same report again")
        self.assertEqual(self.out.read_text(encoding="utf-8"), before)
        self.assertEqual(leftovers.read_not_done(self.out),
                         [("older", "an item from an earlier run")] + [("t-partial", i) for i in PARTIAL_ITEMS])
        # the archive backfill after the runner already recorded a report adds nothing twice either
        review = self.repo / ".review"
        (review / "parked").mkdir(parents=True)
        (review / "parked" / "t-partial.report.md").write_text(self.partial, encoding="utf-8")
        self.assertEqual(leftovers.write_not_done(review, self.repo, SHIPPED), [])

    def test_other_results_add_nothing(self):
        for result in ("PASS", "FAIL", "NO_REPORT"):
            self.assertEqual(self.record("t", self.partial, result), [], result)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
