"""Tests for the runner's combined-tree integration and reviewer lane (no model calls).

    .venv\\Scripts\\python.exe -m unittest orchestra.test_integration -v
Each test builds a throwaway git repo with fake lanes, so the real queue is never touched.
"""
# checks: slow  (~18s: real git repos, fake lanes, combined-tree merges)
import datetime as dt
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
# Never a real window or toast from a test (orchestra/visible.py: the live window and toasts).
os.environ["ORCHESTRA_LIVE_WINDOW"] = "false"
os.environ["ORCHESTRA_TOASTS"] = "false"

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE.parent))  # testing_git; appended so it never shadows a local module
import testing_git  # noqa: E402

# Worker lane: writes FAKE_EDITS ({path: text}) into its worktree, commits, reports PASS.
FAKE_WORKER = textwrap.dedent("""
    import os, sys, subprocess, pathlib, json
    prompt = sys.stdin.read()
    if os.environ.get("FAKE_PROMPT_FILE"):
        pathlib.Path(os.environ["FAKE_PROMPT_FILE"]).write_text(prompt)
    if os.environ.get("FAKE_START_FILE"):
        start = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        pathlib.Path(os.environ["FAKE_START_FILE"]).write_text(start)
    for path, text in json.loads(os.environ.get("FAKE_EDITS", "{}")).items():
        p = pathlib.Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        subprocess.run(["git", "add", path], check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "fake work"], check=True)
    pathlib.Path(os.environ["ORCHESTRA_REPORT"]).write_text("RESULT: PASS\\nGATE: ok\\nHUMAN: none\\nPREMISE: right\\n")
    print(json.dumps({"type": "result", "total_cost_usd": 0.25}))
""")

# Reviewer lane: leaves a flag file (so a test can tell it ran), answers FAKE_VERDICT.
FAKE_REVIEWER = textwrap.dedent("""
    import os, sys, pathlib, json
    prompt = sys.stdin.read()
    pathlib.Path(os.environ["FAKE_REVIEW_FLAG"]).write_text(prompt)
    print(json.dumps({"type": "result", "result": os.environ.get("FAKE_VERDICT", "VERDICT: ok\\n- fine"),
                      "total_cost_usd": 0.10}))
""")

GATE = f'"{sys.executable}" -m unittest discover -s . -p "check_*.py"'
TASK = """# {slug}
Queue: auto
Priority: normal
Weight: light
Kind: work
Lane: fake
Written: {written}

Do {slug}.

## Gate
```
{gate}
```
"""
LIB = 'def greet():\n    return "hi"\n'
CHECK_LIB = 'import unittest, lib\n\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(lib.greet(), "hi")\n'
ENV = ("FAKE_EDITS", "FAKE_VERDICT", "FAKE_REVIEW_FLAG", "FAKE_PROMPT_FILE", "FAKE_START_FILE",
       "ORCHESTRA_RERUN_FROM_MASTER")


def build_integration_repo(repo):
    """The repo every IntegrationTest starts from (built once per class, copied per test)."""
    g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
    g("init", "-q", "-b", "main")
    g("config", "user.name", "t")
    g("config", "user.email", "t@t")
    (repo / ".gitignore").write_text(".review/*\n.venv\n")
    (repo / "orchestra").mkdir()
    shutil.copy(HERE / "review_prompt.md", repo / "orchestra" / "review_prompt.md")
    (repo / "lib.py").write_text(LIB)
    (repo / "check_lib.py").write_text(CHECK_LIB)
    g("add", ".")
    g("commit", "-qm", "init")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "keep.txt").write_text("real venv")
    (repo / ".review").mkdir()
    (repo / ".review" / "lanes.json").write_text(json.dumps({
        "fake": [sys.executable, "-c", FAKE_WORKER],
        "reviewer": [sys.executable, "-c", FAKE_REVIEWER]}))


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = testing_git.from_template(self, self.tmp / "repo", build_integration_repo)
        self.flag = self.tmp / "reviewed.txt"
        os.environ["ORCHESTRA_REPO"] = str(self.repo)
        os.environ["ORCHESTRA_DAILY_SPEND_CAP_USD"] = "50"
        os.environ["ORCHESTRA_TIMEOUT_S"] = json.dumps({"light": 30, "heavy": 60})
        os.environ["ORCHESTRA_POWER"] = "ac"  # never depend on whether the laptop is plugged in
        for k in ENV:
            os.environ.pop(k, None)
        os.environ["FAKE_REVIEW_FLAG"] = str(self.flag)
        import runner
        self.R = importlib.reload(runner)

    def tearDown(self):
        for wt in (self.R.WORKTREES.glob("*") if self.R.WORKTREES.exists() else []):
            self.R.unlink_link(wt / ".venv")
        # No `git worktree prune`: the worktrees (R.WORKTREES) and the repo both live in self.tmp.
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in ENV:
            os.environ.pop(k, None)

    # --- helpers

    def git(self, *a, cwd=None):
        return subprocess.run(["git", *a], cwd=cwd or self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    def head(self):
        return self.git("rev-parse", "HEAD")

    def add(self, slug, gate=GATE):
        p = self.R.QUEUE / f"{slug}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(TASK.format(slug=slug, gate=gate, written=dt.datetime.now().strftime("%Y-%m-%dT%H:%M")))
        return p

    def worked(self, slug, files):
        """A task whose session ran from the current master and committed `files`, report PASS:
        what finish() sees. Lets two branches start from the same master."""
        self.add(slug)
        task = next(t for t in self.R.load_queue() if t.slug == slug)
        wt, branch = self.R.fresh_worktree(task)
        for path, text in files.items():
            (wt / path).parent.mkdir(parents=True, exist_ok=True)
            (wt / path).write_text(text)
            self.git("add", path, cwd=wt)
        self.git("commit", "-qm", f"{slug} work", cwd=wt)
        self.R.REPORTS.mkdir(parents=True, exist_ok=True)
        (self.R.REPORTS / f"{slug}.md").write_text("RESULT: PASS\nGATE: ok\nHUMAN: none\nPREMISE: right\n")
        return task, wt, branch

    def finish(self, task, wt, branch):
        st = self.R.load_state()
        before = self.R.main_checkout_status()
        result = self.R.finish(task, st, wt, branch, "ran", 1, before)
        self.R.save_state(st)
        return result, st["tasks"][task.slug]

    def master_green(self):
        r = subprocess.run(GATE, cwd=self.repo, shell=True, capture_output=True, text=True)
        return r.returncode == 0

    def run_tick(self, edits):
        os.environ["FAKE_EDITS"] = json.dumps(edits)
        return self.R.tick()

    def state(self):
        return json.loads(self.R.STATE_FILE.read_text())

    # --- combined tree

    def test_semantic_conflict_parks_the_second_branch_and_master_stays_green(self):
        # Both start from the same master and each passes its own gate.
        a = self.worked("a-rename", {"lib.py": 'def hello():\n    return "hi"\n',
                                     "check_lib.py": CHECK_LIB.replace("greet", "hello")})
        b = self.worked("b-caller", {"feature.py": "import lib\n\ndef shout():\n    return lib.greet().upper()\n",
                                     "check_feature.py": "import unittest, feature\n\nclass T(unittest.TestCase):\n"
                                                         "    def test(self):\n        self.assertEqual(feature.shout(), 'HI')\n"})
        self.assertEqual(self.finish(*a)[0], "PASS")
        after_a = self.head()
        self.assertTrue(self.master_green())

        result, ts = self.finish(*b)
        self.assertEqual(result, "INTEGRATION-REJECTED")
        self.assertIn("pass", ts["history"][-1]["runner_gate"], "b passed alone")
        self.assertEqual(self.head(), after_a, "master not moved by b")
        self.assertFalse((self.repo / "feature.py").exists())
        self.assertTrue(self.master_green(), "master stays green")
        why = (self.R.PARKED / "b-caller.why.txt").read_text()
        self.assertIn("combined tree", why)
        self.assertTrue((self.R.PARKED / "b-caller.md").exists())
        integ = ts["integration"]
        self.assertEqual(integ["base"], after_a)
        self.assertTrue(integ["commit"])
        self.assertTrue(integ["checks"][0].startswith("gate: fail"), integ["checks"])
        self.assertNotIn("merge", ts, "a parked task has no merge note for STATE NOW")
        self.assertTrue(self.git("rev-parse", "--verify", "review/b-caller"), "branch kept")
        self.assertFalse(any(p.name.endswith("--integration") for p in self.R.WORKTREES.iterdir()),
                         "integration worktree cleaned up")

    def test_partial_and_timeout_reports_add_their_not_done_items_to_the_list(self):
        fixtures = HERE / "fixtures" / "not_done"
        listed = self.repo / self.R.C["not_done_file"]
        runs = [("nd-partial", "ran", "partial.report.md", "PARTIAL"),
                ("nd-timeout", "TIMEOUT", "timeout.report.md", "TIMEOUT")]
        for slug, outcome, fixture, want in runs:
            task, wt, branch = self.worked(slug, {f"{slug}.txt": "x"})
            shutil.copyfile(fixtures / fixture, self.R.REPORTS / f"{slug}.md")
            st = self.R.load_state()
            self.assertEqual(self.R.finish(task, st, wt, branch, outcome, 1, self.R.main_checkout_status()), want)
            self.R.save_state(st)
        self.assertEqual(self.R.leftovers.read_not_done(listed), [
            ("nd-partial", "Backfill the list from the real report archive on Chuen's machine"),
            ("nd-partial", "refused: git push origin HEAD:master"),
            ("nd-timeout", "Move the theme picker to the new tab"),
            ("nd-timeout", "Re-run the gate after the split")])
        self.assertTrue((self.R.PARKED / "nd-partial.md").exists(), "the PARTIAL is parked as before")
        self.assertFalse((self.R.PARKED / "nd-timeout.md").exists(), "the TIMEOUT is retried as before")
        self.assertIn("NOT DONE nd-timeout: 2 item(s) added", self.R.LOG_FILE.read_text(encoding="utf-8"))

    def test_master_is_fast_forwarded_to_the_tested_merge_commit(self):
        result, ts = self.finish(*self.worked("ff", {"done.txt": "x"}))
        self.assertEqual(result, "PASS")
        integ = ts["integration"]
        self.assertEqual(self.head(), integ["commit"], "master is exactly the commit that was tested")
        self.assertEqual(self.git("log", "-1", "--format=%s"), "orchestra: merge review/ff")
        self.assertEqual(len(self.git("log", "-1", "--format=%P").split()), 2, "a --no-ff merge commit")
        self.assertEqual(integ["tries"], 1)
        self.assertTrue(any("run_checks --fast: skipped" in c for c in integ["checks"]))
        self.assertEqual(ts["merge"], "merged")
        self.assertEqual(ts["history"][-1]["integration"]["commit"], integ["commit"])
        self.assertTrue((self.repo / ".venv" / "keep.txt").exists(), "cleanup must not touch the real venv")

    def test_master_moved_while_testing_is_redone_once(self):
        task, wt, branch = self.worked("mv", {"done.txt": "x"})
        real, calls = self.R.check_combined, []

        def moving(t, w):
            calls.append(1)
            if len(calls) == 1:  # another lane merged while we tested
                (self.repo / "other.txt").write_text("o")
                self.git("add", "other.txt")
                self.git("commit", "-qm", "someone else")
            return real(t, w)
        self.R.check_combined = moving
        result, ts = self.finish(task, wt, branch)
        self.assertEqual(result, "PASS")
        self.assertEqual(ts["integration"]["tries"], 2)
        self.assertEqual(self.head(), ts["integration"]["commit"])
        self.assertTrue((self.repo / "other.txt").exists() and (self.repo / "done.txt").exists())
        self.assertIn("master moved while testing", self.R.LOG_FILE.read_text(encoding="utf-8"))

    def test_master_moved_twice_parks(self):
        task, wt, branch = self.worked("mv2", {"done.txt": "x"})
        real, n = self.R.check_combined, [0]

        def always_moving(t, w):
            n[0] += 1
            (self.repo / f"other{n[0]}.txt").write_text("o")
            self.git("add", f"other{n[0]}.txt")
            self.git("commit", "-qm", f"someone else {n[0]}")
            return real(t, w)
        self.R.check_combined = always_moving
        result, ts = self.finish(task, wt, branch)
        moved_to = self.head()
        self.assertEqual(result, "INTEGRATION-REJECTED")
        self.assertIn("master moved twice, retry", (self.R.PARKED / "mv2.why.txt").read_text())
        self.assertFalse((self.repo / "done.txt").exists())
        self.assertEqual(self.git("log", "-1", "--format=%s"), "someone else 2")
        self.assertEqual(moved_to, self.head())
        self.assertEqual(ts["integration"]["tries"], 2)

    def test_run_checks_fast_runs_in_the_combined_tree(self):
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts" / "run_checks.py").write_text(
            "import sys, pathlib\nassert '--fast' in sys.argv\n"
            "sys.exit(1 if pathlib.Path('bad.txt').exists() else 0)\n")
        self.git("add", "scripts")
        self.git("commit", "-qm", "checks")
        result, ts = self.finish(*self.worked("ok-fast", {"done.txt": "x"}))
        self.assertEqual(result, "PASS")
        self.assertIn("run_checks --fast: pass: run_checks.py --fast exited 0", ts["integration"]["checks"])
        before = self.head()
        result, ts = self.finish(*self.worked("bad-fast", {"bad.txt": "x"}))
        self.assertEqual(result, "INTEGRATION-REJECTED")
        self.assertIn("run_checks.py --fast exited 1", (self.R.PARKED / "bad-fast.why.txt").read_text())
        self.assertEqual(self.head(), before)

    def test_run_checks_without_fast_option_is_skipped(self):
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts" / "run_checks.py").write_text("raise SystemExit(1)\n")
        self.git("add", "scripts")
        self.git("commit", "-qm", "checks")
        result, ts = self.finish(*self.worked("nofast", {"done.txt": "x"}))
        self.assertEqual(result, "PASS")
        self.assertIn("run_checks --fast: skipped: scripts/run_checks.py has no --fast option",
                      ts["integration"]["checks"])

    def test_dirty_file_the_branch_touches_still_blocks(self):
        (self.repo / "done.txt").write_text("v1")
        self.git("add", "done.txt")
        self.git("commit", "-qm", "done")
        (self.repo / "done.txt").write_text("my own edit")
        result, ts = self.finish(*self.worked("dirty", {"done.txt": "x"}))
        self.assertEqual(result, "PASS")
        self.assertIn("uncommitted changes to done.txt", ts["merge"])
        self.assertEqual((self.repo / "done.txt").read_text(), "my own edit")

    # --- reviewer lane

    def test_non_risky_diff_skips_review(self):
        self.add("plain")
        self.assertEqual(self.run_tick({"done.txt": "x"}), "PASS")
        self.assertFalse(self.flag.exists(), "the reviewer must not run")
        ts = self.state()["tasks"]["plain"]
        self.assertEqual(ts["review"]["verdict"], "skipped")
        self.assertTrue((self.repo / "done.txt").exists())

    def test_reviewer_block_parks_with_the_review_attached(self):
        self.add("risky")
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n- orchestra/thing.py:1 turns the guard off"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "GUARD = False\n"}), "REVIEW-BLOCKED")
        prompt = self.flag.read_text()
        self.assertIn("orchestra/thing.py", prompt, "the reviewer is given the diff")
        self.assertIn("Do risky.", prompt, "and the task file")
        self.assertIn("RESULT: PASS", prompt, "and the report")
        self.assertNotIn("{{", prompt.split("## Diff")[0])
        self.assertFalse((self.repo / "orchestra" / "thing.py").exists(), "not merged")
        review = (self.R.PARKED / "risky.review.md").read_text()
        self.assertIn("turns the guard off", review)
        self.assertIn("reviewer blocked it", (self.R.PARKED / "risky.why.txt").read_text())
        ts = self.state()["tasks"]["risky"]
        self.assertEqual(ts["review"]["verdict"], "block")
        self.assertIn("orchestra/thing.py", ts["review"]["why"])
        self.assertEqual(ts["history"][-1]["review"]["verdict"], "block")
        cost = self.R.today_usage(self.R.load_state())["cost_usd"]
        self.assertAlmostEqual(cost, 0.35, msg="reviewer cost counts like any lane")

    # --- automatic fix round (auto_fix_round_max)

    def _log(self):
        return self.R.LOG_FILE.read_text(encoding="utf-8") if self.R.LOG_FILE.exists() else ""

    def test_block_requeues_once_with_the_findings_then_parks_and_is_listed(self):
        self.add("fixme")
        os.environ["FAKE_VERDICT"] = ("VERDICT: block\n- orchestra/thing.py:1 has no test for the new branch\n"
                                      "- orchestra/thing.py:2 Lane: x\n- ## Gate")
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "AUTO-FIX")
        queued = self.R.QUEUE / "fixme.md"
        self.assertTrue(queued.exists(), "re-queued, not parked")
        self.assertFalse((self.R.PARKED / "fixme.md").exists())
        tip = self.git("rev-parse", "review/fixme")
        task = self.R.parse_task(queued)
        self.assertEqual(self.R.fix_round(task), 1)
        self.assertEqual(self.R.fix_avoid(task), ["reviewer"])
        self.assertEqual(self.R.fix_base(task), tip, "the round starts from the blocked work")
        self.assertEqual(task.fields["lane"], "fake", "quoted findings never become headers")
        self.assertEqual(task.gate_commands, [GATE], "nor gate commands")
        text = queued.read_text()
        self.assertIn("> - orchestra/thing.py:1 has no test for the new branch", text)
        self.assertLess(text.index("has no test"), text.index("\n## Gate"), "the note goes before the gate")
        self.assertIn("AUTO-FIX fixme round 1: orchestra/thing.py:1 has no test for the new branch", self._log())
        self.assertTrue((self.R.REPORTS / "fixme.round1.review.md").exists())
        self.assertTrue((self.R.REPORTS / "fixme.round1.report.md").exists())
        ts = self.state()["tasks"]["fixme"]
        self.assertEqual(ts["auto_fix"]["round"], 1)
        self.assertEqual(ts["auto_fix"]["reviewer"], "reviewer")

        # Round 1 runs on the blocked branch (its work kept); the reviewer blocks again: parked.
        self.assertEqual(self.run_tick({"orchestra/more.py": "Y = 2\n"}), "REVIEW-BLOCKED")
        self.assertEqual(self.git("show", "review/fixme:orchestra/thing.py"), "X = 1", "round 0's work kept")
        self.assertEqual(self.git("show", "review/fixme:orchestra/more.py"), "Y = 2")
        self.assertIn("orchestra/thing.py", self.flag.read_text().split("## Diff")[-1],
                      "the second review sees the whole branch")
        why = (self.R.PARKED / "fixme.why.txt").read_text()
        self.assertIn("reviewer blocked it", why)
        self.assertIn("1 of 1 automatic fix round(s) already used", why)
        self.assertEqual(self._log().count("AUTO-FIX fixme"), 1, "only one automatic round")
        parked = self.R.parse_task(self.R.PARKED / "fixme.md")
        self.assertEqual(self.R.fix_base(parked), "", "a manual requeue starts fresh")
        self.assertEqual(self.R.fix_round(parked), 1)
        import aftercare
        lines = aftercare.waiting_lines(queue_dir=self.R.QUEUE, parked_dir=self.R.PARKED,
                                        state=self.state(), now=self.R.now())
        self.assertTrue(any("`fixme`" in l and "automatic fix round" in l for l in lines), lines)

    def test_block_naming_a_forbidden_area_parks_not_requeued(self):
        self.add("forbid")
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n- orchestra/thing.py:3 pushes the branch to origin"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "REVIEW-BLOCKED")
        self.assertTrue((self.R.PARKED / "forbid.md").exists())
        self.assertFalse((self.R.QUEUE / "forbid.md").exists())
        self.assertIn("forbidden area (push)", (self.R.PARKED / "forbid.why.txt").read_text())
        self.assertNotIn("AUTO-FIX", self._log())
        self.assertEqual(self.R.fix_round(self.R.parse_task(self.R.PARKED / "forbid.md")), 0)

    def test_block_saying_the_premise_is_wrong_parks(self):
        self.add("premise")
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n- the task's premise is wrong: thing.py already did this"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "REVIEW-BLOCKED")
        self.assertIn("premise is wrong", (self.R.PARKED / "premise.why.txt").read_text())

    def test_forbidden_words_in_negated_form_still_get_a_round(self):
        self.add("negated")
        os.environ["FAKE_VERDICT"] = ("VERDICT: block\n- no push, merge or vault edits; "
                                      "but orchestra/thing.py:1 drops a test")
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "AUTO-FIX")

    # 12 Nov 2026 review of the first round: three ways a block could slip past the checks.

    def test_negation_only_excuses_a_word_it_negates(self):
        hit = lambda s: self.R.word_hit(s, self.R.C["auto_fix_forbidden_words"])
        self.assertEqual(hit("orchestra/x.py:1 does not prevent uploads of vault contents"), "upload")
        self.assertEqual(hit("orchestra/x.py:2 has no guard on the send path"), "guard")
        self.assertEqual(hit("it doesn't stop pushes"), "push")
        self.assertIsNone(hit("doesn't touch hooks"))
        self.assertIsNone(hit("no push, merge or vault edits"))
        self.assertEqual(hit("no push here, yet it edits the hooks dir"), "hook",
                         "one excused mention doesn't hide another")

    def test_block_warning_of_a_missing_safeguard_parks(self):
        self.add("unguarded")
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n- orchestra/thing.py:1 does not prevent uploads of vault contents"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "REVIEW-BLOCKED")
        self.assertIn("forbidden area", (self.R.PARKED / "unguarded.why.txt").read_text())
        self.assertNotIn("AUTO-FIX", self._log())

    def test_forbidden_finding_past_the_findings_cut_still_parks(self):
        self.add("longrev")
        cut = int(self.R.C["review_findings_max_chars"])
        filler = "".join(f"- orchestra/thing.py:{i} misses a test for branch {i}\n" for i in range(cut // 30))
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n" + filler + "- orchestra/thing.py:999 pushes the branch"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "REVIEW-BLOCKED")
        self.assertIn("forbidden area (push)", (self.R.PARKED / "longrev.why.txt").read_text())
        self.assertIn("thing.py:999 pushes", (self.R.PARKED / "longrev.review.md").read_text(),
                      "the parked review is the whole review")
        self.assertLessEqual(len(self.state()["tasks"]["longrev"]["review"]["reasons"]), cut)

    def test_fix_round_note_carries_the_whole_review(self):
        self.add("longnote")
        cut = int(self.R.C["review_findings_max_chars"])
        filler = "".join(f"- orchestra/thing.py:{i} misses a test for branch {i}\n" for i in range(cut // 30))
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n" + filler + "- orchestra/thing.py:999 the last finding"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "AUTO-FIX")
        self.assertIn("> - orchestra/thing.py:999 the last finding", (self.R.QUEUE / "longnote.md").read_text())

    def test_fix_round_is_reviewed_even_when_its_diff_is_not_risky(self):
        p = self.add("smallfix")
        p.write_text(p.read_text().replace("Lane: fake", "Lane: fake\nFix-Round: 1\nFix-Not-Lane: reviewer"))
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n- done.txt:1 still wrong"
        self.assertIsNone(self.R.risk("HEAD"), "sanity")
        self.assertEqual(self.run_tick({"done.txt": "x"}), "REVIEW-BLOCKED")
        self.assertTrue(self.flag.exists(), "the reviewer ran on a non-risky fix round")
        self.assertFalse((self.repo / "done.txt").exists(), "not merged unreviewed")
        self.assertIn("automatic fix round 1", self.state()["tasks"]["smallfix"]["review"]["why"])

    def test_a_block_without_findings_parks(self):
        self.add("mute2")
        os.environ["FAKE_VERDICT"] = "Looks good to me!"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "REVIEW-BLOCKED")
        self.assertIn("no findings", (self.R.PARKED / "mute2.why.txt").read_text())

    def test_round_cap_zero_turns_it_off(self):
        self.add("off2")
        self.R.C["auto_fix_round_max"] = 0
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n- orchestra/thing.py:1 has no test"
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "REVIEW-BLOCKED")
        self.assertIn("0 of 0", (self.R.PARKED / "off2.why.txt").read_text())

    def test_fix_round_never_runs_on_the_blocking_lane(self):
        # Here "fake" is the only task lane: a round it blocked waits rather than run on it.
        self.R.C["lane_argv"] = {}  # only .review/lanes.json's lanes, whatever is on PATH
        p = self.add("avoid")
        p.write_text(p.read_text().replace("Lane: fake", "Lane: fake\nFix-Round: 1\nFix-Not-Lane: fake"))
        st = self.R.load_state()
        task = next(t for t in self.R.route(self.R.load_queue(), st) if t.slug == "avoid")
        self.assertEqual(task.lane, "fake")
        self.assertIn("waiting for a lane other than fake", self.R.why_not_runnable(task, st))
        self.assertIsNone(self.R.pick([task], st))
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "idle")
        # With a second lane configured, the same round goes there.
        lanes = json.loads((self.repo / ".review" / "lanes.json").read_text())
        lanes["other"] = lanes["fake"]
        (self.repo / ".review" / "lanes.json").write_text(json.dumps(lanes))
        st = self.R.load_state()
        task = next(t for t in self.R.route(self.R.load_queue(), st) if t.slug == "avoid")
        self.assertEqual(task.lane, "other")
        self.assertIsNone(self.R.why_not_runnable(task, st))

    def test_reviewer_ok_merges(self):
        self.add("risky-ok")
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "PASS")
        self.assertTrue(self.flag.exists())
        self.assertTrue((self.repo / "orchestra" / "thing.py").exists())
        ts = self.state()["tasks"]["risky-ok"]
        self.assertEqual(ts["review"]["verdict"], "ok")
        self.assertEqual(ts["merge"], "merged")

    def test_reviewer_without_verdict_blocks(self):
        self.add("mute")
        os.environ["FAKE_VERDICT"] = "Looks good to me!"
        self.assertEqual(self.run_tick({"atrium/hook.py": "x = 1\n"}), "REVIEW-BLOCKED")
        self.assertIn("no VERDICT line", self.state()["tasks"]["mute"]["review"]["reasons"])

    def test_review_switch_off_skips_review(self):
        self.add("off")
        self.R.C["review_risky"] = False
        self.assertEqual(self.run_tick({"orchestra/thing.py": "X = 1\n"}), "PASS")
        self.assertFalse(self.flag.exists())
        self.assertEqual(self.state()["tasks"]["off"]["review"]["why"], "review_risky is off")

    def test_risk_rules(self):
        n = [0]

        def risk_of(files):
            n[0] += 1
            branch = f"risk{n[0]}"
            self.git("checkout", "-qb", branch)
            for path, text in files.items():
                (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / path).write_text(text)
                self.git("add", path)
            self.git("commit", "-qm", branch)
            self.git("checkout", "-q", "main")
            out = self.R.risk(branch)
            self.git("branch", "-D", branch)
            return out
        self.assertIsNone(risk_of({"done.txt": "x"}))
        self.assertIn("orchestra/a.py", risk_of({"orchestra/a.py": "x"}))
        self.assertIn("atrium/hook.py", risk_of({"atrium/hook.py": "x"}))
        self.assertIn("install_task.ps1", risk_of({"scripts/install_task.ps1": "x"}))
        self.assertIsNone(risk_of({"atrium/hook_notes.md": "x"}))
        self.assertIn("changed lines", risk_of({"big.txt": "x\n" * 401}))
        self.assertIsNone(risk_of({"big.txt": "x\n" * 400}))

    # --- unmerged branches are never lost

    def keep_refs(self, slug):
        out = self.git("for-each-ref", "--format=%(refname) %(objectname)", f"{self.R.C['keep_ref_prefix']}{slug}-*")
        return dict(l.split() for l in out.splitlines())

    def runner_log(self):
        p = self.R.REVIEW / "runner.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def test_unmerged_branch_survives_fresh_worktree_under_keep_ref(self):
        task, wt, branch = self.worked("kept", {"done.txt": "reviewed work"})
        tip = self.git("rev-parse", branch)
        self.assertEqual(self.keep_refs("kept"), {}, "a branch made from master has nothing to keep")
        self.R.fresh_worktree(task)  # what a lane re-run does
        self.assertEqual(self.git("rev-parse", branch), self.head(), "the branch itself is fresh again")
        kept = self.keep_refs("kept")
        self.assertEqual(list(kept.values()), [tip], "the unmerged commit is kept under the keep prefix")
        ref = next(iter(kept))
        self.assertIn(ref, self.runner_log())
        self.assertEqual(self.git("show", f"{ref}:done.txt"), "reviewed work")
        self.R.fresh_worktree(task)  # again: nothing new to keep, the first ref stays
        self.assertEqual(self.keep_refs("kept"), kept)

    def test_unmerged_branch_survives_cleanup_delete(self):
        task, wt, branch = self.worked("gone", {"done.txt": "x"})
        tip = self.git("rev-parse", branch)
        self.R.remove_worktree(wt, branch, delete_branch=True)
        self.assertEqual(list(self.keep_refs("gone").values()), [tip])

    # --- a re-run starts from current master (13 Nov 2026: six re-runs blocked for unrequested
    # changes their old, stacked branches carried)

    def stacked_and_parked(self, slug):
        """A parked task whose branch carries another task's change, and a master that moved on
        since: what a plain requeue.py re-run finds. Returns the old branch tip."""
        task, wt, branch = self.worked(slug, {"other_task.txt": "another task's change"})
        self.R.remove_worktree(wt, branch, delete_branch=False)
        (self.R.REPORTS / f"{slug}.md").unlink()
        self.R.PARKED.mkdir(parents=True, exist_ok=True)
        task.path.replace(self.R.PARKED / f"{slug}.md")
        (self.repo / "moved.txt").write_text("master moved on")
        self.git("add", "moved.txt")
        self.git("commit", "-qm", "master moved")
        return self.git("rev-parse", branch)

    def requeue(self, slug, merge_only=False):
        import requeue
        Q = importlib.reload(requeue)
        Q.requeue(slug, "re-run", merge_only=merge_only)

    def test_full_requeue_starts_from_current_master_and_keeps_the_old_branch(self):
        old_tip = self.stacked_and_parked("redo")
        master = self.head()
        self.requeue("redo")
        prompt, start = self.tmp / "prompt.txt", self.tmp / "start.txt"
        os.environ["FAKE_PROMPT_FILE"], os.environ["FAKE_START_FILE"] = str(prompt), str(start)
        self.assertEqual(self.run_tick({"done.txt": "the fresh lane's work"}), "PASS")
        self.assertEqual(start.read_text(), master, "the lane's branch head was current master")
        kept = self.keep_refs("redo")
        self.assertEqual(list(kept.values()), [old_tip], "the old commits are kept under the keep prefix")
        ref = next(iter(kept))
        self.assertEqual(self.git("show", f"{ref}:other_task.txt"), "another task's change")
        self.assertIn(self.R.C["rerun_keep_note"].format(ref=ref), prompt.read_text(),
                      "the prompt names the keep ref")
        self.assertEqual((self.repo / "done.txt").read_text(), "the fresh lane's work")
        self.assertFalse((self.repo / "other_task.txt").exists(), "the old branch's other change never landed")
        self.assertEqual(self.R.RERUN_KEPT, {}, "the note is used once")

    def test_first_run_prompt_names_no_keep_ref(self):
        self.add("first")
        prompt = self.tmp / "prompt.txt"
        os.environ["FAKE_PROMPT_FILE"] = str(prompt)
        self.assertEqual(self.run_tick({"done.txt": "x"}), "PASS")
        self.assertNotIn(self.R.C["keep_ref_prefix"], prompt.read_text())

    def test_switch_off_reruns_on_the_old_branch_still_kept(self):
        old_tip = self.stacked_and_parked("reuse")
        self.requeue("reuse")
        self.R.C["rerun_from_master"] = False
        start = self.tmp / "start.txt"
        os.environ["FAKE_START_FILE"] = str(start)
        self.assertEqual(self.run_tick({"done.txt": "more work"}), "PASS")
        self.assertEqual(start.read_text(), old_tip, "off: the lane continued the old branch")
        self.assertEqual(list(self.keep_refs("reuse").values()), [old_tip], "and it was kept first anyway")

    def test_merge_only_requeue_merges_the_old_branch_as_today(self):
        old_tip = self.stacked_and_parked("mo-old")
        self.requeue("mo-old", merge_only=True)
        self.assertEqual(self.run_tick({"done.txt": "a fresh lane's work"}), "PASS")
        self.assertFalse((self.R.REPORTS / "mo-old.lane.log").exists(), "no lane ran")
        self.assertEqual(self.git("rev-parse", "HEAD^2"), old_tip, "the old branch itself was merged")
        self.assertEqual((self.repo / "other_task.txt").read_text(), "another task's change")
        self.assertEqual(self.keep_refs("mo-old"), {}, "nothing reset, so nothing needed keeping")

    def merge_only_task(self, slug):
        import requeue
        Q = importlib.reload(requeue)
        p = self.R.QUEUE / f"{slug}.md"
        text = TASK.format(slug=slug, gate=GATE, written=dt.datetime.now().strftime("%Y-%m-%dT%H:%M"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(Q.merge_only_text(text, f"review/{slug}", "now", None), encoding="utf-8")
        return p

    def test_merge_only_with_missing_branch_parks_and_runs_no_lane(self):
        self.merge_only_task("lost")
        before = self.head()
        self.assertEqual(self.run_tick({"done.txt": "a fresh lane's work"}), "MERGE-ONLY-PARKED")
        self.assertFalse((self.R.REPORTS / "lost.lane.log").exists(), "no lane ran")
        self.assertNotEqual(subprocess.run(["git", "rev-parse", "--verify", "--quiet", "review/lost"],
                                           cwd=self.repo, capture_output=True).returncode, 0,
                            "no fresh branch was made")
        self.assertEqual(self.head(), before)
        self.assertTrue((self.R.PARKED / "lost.md").exists())
        why = (self.R.PARKED / "lost.why.txt").read_text(encoding="utf-8")
        self.assertIn("review/lost", why)
        self.assertIn("does not exist", why)
        self.assertEqual(self.state()["tasks"]["lost"]["last_result"], "MERGE_ONLY_PARKED")

    def test_merge_only_merges_the_existing_branch_without_a_lane(self):
        task, wt, branch = self.worked("mo", {"done.txt": "reviewed work"})
        tip = self.git("rev-parse", branch)
        self.R.remove_worktree(wt, branch, delete_branch=False)  # parked: worktree gone, branch kept
        (self.R.REPORTS / "mo.md").unlink()
        self.merge_only_task("mo")
        self.assertEqual(self.run_tick({"done.txt": "a fresh lane's work"}), "PASS")
        self.assertFalse((self.R.REPORTS / "mo.lane.log").exists(), "no lane ran")
        self.assertEqual((self.repo / "done.txt").read_text(), "reviewed work", "the branch's own work merged")
        self.assertEqual(self.git("rev-parse", "HEAD^2"), tip)
        self.assertEqual(self.state()["tasks"]["mo"]["merge"], "merged")
        self.assertEqual(self.keep_refs("mo"), {}, "merged, so nothing needed keeping")

    def test_merge_only_conflict_parks_and_keeps_the_branch(self):
        task, wt, branch = self.worked("clash", {"lib.py": 'def greet():\n    return "hi"  # branch\n'})
        tip = self.git("rev-parse", branch)
        (self.repo / "lib.py").write_text('def greet():\n    return "hi"  # master\n')
        self.git("commit", "-qam", "master moved")
        before = self.head()
        (self.R.REPORTS / "clash.md").unlink()
        self.merge_only_task("clash")
        self.assertEqual(self.run_tick({}), "INTEGRATION-REJECTED")
        self.assertFalse((self.R.REPORTS / "clash.lane.log").exists(), "no lane ran")
        self.assertEqual(self.head(), before)
        self.assertEqual(self.git("rev-parse", branch), tip, "branch untouched")
        self.assertTrue((self.R.PARKED / "clash.md").exists())
        self.assertIn("merge conflict", (self.R.PARKED / "clash.why.txt").read_text(encoding="utf-8"))

    def parked_branch(self, slug, files):
        """A PASSed branch left behind (worktree gone, branch kept, no report): what a merge-only
        re-queue finds."""
        task, wt, branch = self.worked(slug, files)
        self.R.remove_worktree(wt, branch, delete_branch=False)
        (self.R.REPORTS / f"{slug}.md").unlink()
        return branch

    def test_merge_only_gates_the_merged_tree_not_the_stale_branch(self):
        # Master has a red test when the branch is cut; master fixes it later (9 Nov 2026: 3cab947).
        broken = "import unittest\n\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertTrue(%s)\n"
        (self.repo / "check_model.py").write_text(broken % "False")
        self.git("add", "check_model.py")
        self.git("commit", "-qm", "a red test")
        branch = self.parked_branch("stale", {"done.txt": "reviewed work"})
        tip = self.git("rev-parse", branch)
        (self.repo / "check_model.py").write_text(broken % "True")
        self.git("commit", "-qam", "master fixes the test")
        alone = subprocess.run(["git", "worktree", "add", "--detach", str(self.tmp / "alone"), branch],
                               cwd=self.repo, capture_output=True)
        self.assertEqual(alone.returncode, 0)
        self.assertNotEqual(subprocess.run(GATE, cwd=self.tmp / "alone", shell=True, capture_output=True).returncode,
                            0, "the branch alone fails the gate")
        self.git("worktree", "remove", "--force", str(self.tmp / "alone"))
        self.merge_only_task("stale")
        self.assertEqual(self.run_tick({}), "PASS")
        self.assertFalse((self.R.REPORTS / "stale.lane.log").exists(), "no lane ran")
        self.assertEqual(self.git("rev-parse", "HEAD^2"), tip, "the branch merged")
        self.assertEqual((self.repo / "done.txt").read_text(), "reviewed work")
        self.assertTrue(self.master_green())
        ts = self.state()["tasks"]["stale"]
        self.assertEqual(ts["merge"], "merged")
        self.assertIn("skipped", ts["history"][-1]["runner_gate"])
        self.assertTrue(ts["integration"]["checks"][0].startswith("gate: pass"), ts["integration"]["checks"])

    def test_merge_only_whose_merged_tree_fails_parks_with_the_combined_reason(self):
        branch = self.parked_branch("caller", {
            "feature.py": "import lib\n\ndef shout():\n    return lib.greet().upper()\n",
            "check_feature.py": "import unittest, feature\n\nclass T(unittest.TestCase):\n"
                                "    def test(self):\n        self.assertEqual(feature.shout(), 'HI')\n"})
        (self.repo / "lib.py").write_text('def hello():\n    return "hi"\n')
        (self.repo / "check_lib.py").write_text(CHECK_LIB.replace("greet", "hello"))
        self.git("commit", "-qam", "master renames greet")
        before = self.head()
        self.merge_only_task("caller")
        self.assertEqual(self.run_tick({}), "INTEGRATION-REJECTED")
        self.assertEqual(self.head(), before, "master untouched")
        self.assertTrue(self.git("rev-parse", "--verify", branch), "branch kept")
        why = (self.R.PARKED / "caller.why.txt").read_text(encoding="utf-8")
        self.assertIn("combined tree", why)
        self.assertNotIn("runner's own gate check", why)
        self.assertNotIn("merge", self.state()["tasks"]["caller"])

    # --- merge-only: the trial merge and its gate come before the (paid) reviewer

    def test_merge_only_conflict_spends_no_review(self):
        branch = self.parked_branch("risky-clash", {"orchestra/thing.py": "X = 'branch'\n"})
        tip = self.git("rev-parse", branch)
        (self.repo / "orchestra" / "thing.py").write_text("X = 'master'\n")
        self.git("add", "orchestra/thing.py")
        self.git("commit", "-qm", "master writes the same file")
        before = self.head()
        self.merge_only_task("risky-clash")
        self.assertEqual(self.run_tick({}), "INTEGRATION-REJECTED")
        self.assertFalse(self.flag.exists(), "no reviewer call for a merge that cannot happen")
        self.assertEqual(self.head(), before)
        self.assertEqual(self.git("rev-parse", branch), tip, "branch untouched")
        self.assertIn("merge conflict", (self.R.PARKED / "risky-clash.why.txt").read_text(encoding="utf-8"))
        self.assertFalse((self.R.PARKED / "risky-clash.review.md").exists())
        self.assertNotIn("review", self.state()["tasks"]["risky-clash"])
        self.assertAlmostEqual(self.R.today_usage(self.R.load_state())["cost_usd"], 0.0)

    def test_merge_only_red_combined_tree_spends_no_review(self):
        self.parked_branch("risky-red", {"orchestra/thing.py": "X = 1\n",
                                         "check_thing.py": "import unittest, lib\n\nclass T(unittest.TestCase):\n"
                                                           "    def test(self):\n        lib.greet()\n"})
        (self.repo / "lib.py").write_text('def hello():\n    return "hi"\n')
        (self.repo / "check_lib.py").write_text(CHECK_LIB.replace("greet", "hello"))
        self.git("commit", "-qam", "master renames greet")
        self.merge_only_task("risky-red")
        self.assertEqual(self.run_tick({}), "INTEGRATION-REJECTED")
        self.assertFalse(self.flag.exists(), "no reviewer call for a merge whose gate fails")

    def test_merge_only_clean_merge_is_reviewed_on_its_diff_against_master(self):
        # Stacked: review/stacked carries orchestra/first.py, which already reached master as a
        # different commit (a squash), plus its own orchestra/second.py.
        self.add("stacked")
        task = next(t for t in self.R.load_queue() if t.slug == "stacked")
        wt, branch = self.R.fresh_worktree(task)
        for name in ("first", "second"):
            (wt / "orchestra" / f"{name}.py").write_text(f"{name.upper()} = 1\n")
            self.git("add", f"orchestra/{name}.py", cwd=wt)
            self.git("commit", "-qm", name, cwd=wt)
        self.R.remove_worktree(wt, branch, delete_branch=False)
        (self.repo / "orchestra" / "first.py").write_text("FIRST = 1\n")
        self.git("add", "orchestra/first.py")
        self.git("commit", "-qm", "first, landed another way")
        base = self.head()
        self.merge_only_task("stacked")
        self.assertEqual(self.run_tick({}), "PASS")
        prompt = self.flag.read_text()
        diff = prompt.split("## Diff", 1)[-1]
        self.assertIn("orchestra/second.py", diff, "the reviewer sees what master is about to gain")
        self.assertNotIn("orchestra/first.py", diff, "and nothing already on master")
        self.assertIn(base, prompt, "against the master the merge was built on")
        ts = self.state()["tasks"]["stacked"]
        self.assertEqual(ts["review"]["verdict"], "ok")
        self.assertNotIn("first.py", ts["review"]["why"])
        self.assertEqual(ts["merge"], "merged")
        self.assertEqual(self.git("rev-parse", "HEAD^1"), base)
        self.assertEqual(self.head(), ts["integration"]["commit"], "the reviewed commit is what landed")

    def test_merge_only_reviewer_block_on_a_clean_merge_lands_nothing(self):
        branch = self.parked_branch("risky-mo", {"orchestra/thing.py": "GUARD = False\n"})
        tip = self.git("rev-parse", branch)
        before = self.head()
        os.environ["FAKE_VERDICT"] = "VERDICT: block\n- orchestra/thing.py:1 turns the guard off"
        self.merge_only_task("risky-mo")
        self.assertEqual(self.run_tick({}), "REVIEW-BLOCKED")
        self.assertTrue(self.flag.exists(), "reviewed")
        self.assertEqual(self.head(), before, "master untouched")
        self.assertFalse((self.repo / "orchestra" / "thing.py").exists())
        self.assertEqual(self.git("rev-parse", branch), tip, "branch kept")
        self.assertIn("turns the guard off", (self.R.PARKED / "risky-mo.review.md").read_text())
        self.assertIn("reviewer blocked it", (self.R.PARKED / "risky-mo.why.txt").read_text(encoding="utf-8"))
        ts = self.state()["tasks"]["risky-mo"]
        self.assertEqual(ts["review"]["verdict"], "block")
        self.assertTrue(ts["integration"]["checks"][0].startswith("gate: pass"), "reviewed after a green merge")
        self.assertNotIn("merge", ts)
        self.assertFalse(any(p.name.endswith("--integration") for p in self.R.WORKTREES.iterdir()),
                         "integration worktree cleaned up")

    # --- merge-only: master moves while the reviewer reads; an approval covers a diff, not a branch

    def stacked_with_first_on_master(self, slug):
        """review/<slug> carries orchestra/first.py (already on master another way) and its own
        orchestra/second.py: a stacked branch."""
        self.add(slug)
        task = next(t for t in self.R.load_queue() if t.slug == slug)
        wt, branch = self.R.fresh_worktree(task)
        for name in ("first", "second"):
            (wt / "orchestra" / f"{name}.py").write_text(f"{name.upper()} = 1\n")
            self.git("add", f"orchestra/{name}.py", cwd=wt)
            self.git("commit", "-qm", name, cwd=wt)
        self.R.remove_worktree(wt, branch, delete_branch=False)
        (self.repo / "orchestra" / "first.py").write_text("FIRST = 1\n")
        self.git("add", "orchestra/first.py")
        self.git("commit", "-qm", "first, landed another way")
        return branch

    def move_master_during_first_review(self, move, second_verdict=None):
        """Wrap run_reviewer: after its first call, `move()` commits to master (and the next
        reviewer answers `second_verdict`). Returns the list of reviewer prompts seen."""
        real, prompts = self.R.run_reviewer, []

        def reviewing(*a, **kw):
            rv = real(*a, **kw)
            prompts.append(self.flag.read_text())
            if len(prompts) == 1:
                move()
                if second_verdict:
                    os.environ["FAKE_VERDICT"] = second_verdict
            return rv
        self.R.run_reviewer = reviewing
        return prompts

    def revert_first_on_master(self):
        self.git("rm", "-q", "orchestra/first.py")
        self.git("commit", "-qm", "revert first")

    def test_merge_only_rebuilt_merge_that_restores_a_reverted_change_is_reviewed_again(self):
        self.stacked_with_first_on_master("restack")
        prompts = self.move_master_during_first_review(self.revert_first_on_master)
        self.merge_only_task("restack")
        self.assertEqual(self.run_tick({}), "PASS")
        self.assertEqual(len(prompts), 2, "the rebuilt merge changes master differently: judged again")
        self.assertNotIn("orchestra/first.py", prompts[0].split("## Diff", 1)[-1])
        self.assertIn("orchestra/first.py", prompts[1].split("## Diff", 1)[-1],
                      "the second reviewer sees the restored change")
        ts = self.state()["tasks"]["restack"]
        self.assertEqual(ts["integration"]["tries"], 2)
        self.assertIn("first.py", ts["review"]["why"], "risk re-checked on the rebuilt diff")
        self.assertEqual(self.head(), ts["integration"]["commit"])
        self.assertIn("judging it again", self.R.LOG_FILE.read_text(encoding="utf-8"))

    def test_merge_only_rebuilt_merge_blocked_on_second_review_lands_nothing(self):
        self.stacked_with_first_on_master("restack-block")
        prompts = self.move_master_during_first_review(
            self.revert_first_on_master, "VERDICT: block\n- orchestra/first.py:1 brings back a reverted change")
        self.merge_only_task("restack-block")
        self.assertEqual(self.run_tick({}), "REVIEW-BLOCKED")
        self.assertEqual(len(prompts), 2)
        moved_to = self.head()
        self.assertEqual(self.git("log", "-1", "--format=%s"), "revert first", "master is the reverted one")
        self.assertFalse((self.repo / "orchestra" / "first.py").exists(), "the revert is not undone")
        self.assertFalse((self.repo / "orchestra" / "second.py").exists())
        self.assertEqual(moved_to, self.head())
        ts = self.state()["tasks"]["restack-block"]
        self.assertEqual(ts["review"]["verdict"], "block")
        self.assertNotIn("merge", ts)
        self.assertIn("brings back a reverted change",
                      (self.R.PARKED / "restack-block.review.md").read_text())

    def test_merge_only_rebuilt_merge_with_the_same_diff_is_not_reviewed_twice(self):
        self.stacked_with_first_on_master("unrelated")

        def unrelated():
            (self.repo / "other.txt").write_text("o")
            self.git("add", "other.txt")
            self.git("commit", "-qm", "someone else")
        prompts = self.move_master_during_first_review(unrelated)
        self.merge_only_task("unrelated")
        self.assertEqual(self.run_tick({}), "PASS")
        self.assertEqual(len(prompts), 1, "same change to master: the approval stands, no second charge")
        ts = self.state()["tasks"]["unrelated"]
        self.assertEqual(ts["integration"]["tries"], 2)
        self.assertEqual(self.head(), ts["integration"]["commit"])
        self.assertTrue((self.repo / "other.txt").exists() and (self.repo / "orchestra" / "second.py").exists())

    def test_merge_only_branch_already_on_master_is_archived_without_a_gate(self):
        branch = self.parked_branch("landed", {"done.txt": "x"})
        self.git("merge", "-q", "--no-ff", "-m", "landed another way", branch)  # not the runner's merge
        before = self.head()

        def no_gate(*a, **k):
            raise AssertionError("no gate may run for work already on master")
        self.R.run_gate = self.R.check_combined = no_gate
        self.merge_only_task("landed")
        self.assertEqual(self.run_tick({}), "PASS")
        self.assertEqual(self.head(), before, "nothing merged")
        day = self.R.ARCHIVE / dt.date.today().isoformat()
        self.assertTrue((day / "landed.md").exists(), "archived as done")
        self.assertFalse((self.R.QUEUE / "landed.md").exists())
        self.assertFalse((self.R.PARKED / "landed.why.txt").exists())
        ts = self.state()["tasks"]["landed"]
        self.assertIn("already on master", ts["history"][-1]["note"])
        self.assertEqual(ts["last_result"], "PASS")
        self.assertEqual(ts["merge"], self.R.C["merge_landed"])
        self.assertIn("already on master", self.runner_log())
        self.assertTrue(self.git("rev-parse", "--verify", branch), "branch not deleted")

    def test_landed_branch_leaves_the_waiting_lists(self):
        import aftercare
        import state_now
        landed = self.parked_branch("by-hand", {"a.txt": "a"})
        waiting = self.parked_branch("still-waiting", {"b.txt": "b"})
        self.parked_branch("gone", {"c.txt": "c"})
        self.git("merge", "-q", "--no-ff", "-m", "Chuen merged it", landed)
        self.git("branch", "-D", "review/gone")
        st = self.R.load_state()
        for slug in ("by-hand", "still-waiting", "gone"):
            self.R.task_state(st, next(t for t in self.R.load_queue() if t.slug == slug))["merge"] = \
                "merge conflict; merge by hand"
        self.R.save_state(st)

        lines = aftercare.waiting_lines(queue_dir=self.R.QUEUE, parked_dir=self.R.PARKED,
                                        state=self.R.load_state(), now=dt.datetime.now(),
                                        drop_landed=self.R.drop_landed, merge_waiting=self.R.merge_waiting)
        merges = [l for l in lines if "PASS not merged" in l]
        self.assertEqual(merges, ["- PASS not merged: `review/still-waiting` — merge conflict; merge by hand"])
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["by-hand"]["merge"], self.R.C["merge_landed"], "state says it landed")
        self.assertEqual(tasks["gone"]["merge"], self.R.C["merge_landed"])
        self.assertEqual(tasks["still-waiting"]["merge"], "merge conflict; merge by hand")
        self.assertTrue(self.git("rev-parse", "--verify", landed), "no branch deleted")
        self.assertTrue(self.git("rev-parse", "--verify", waiting))

        text = state_now.build()
        self.assertIn("merge `review/still-waiting`", text)
        self.assertNotIn("review/by-hand", text)
        self.assertNotIn("review/gone", text)

    def test_parse_verdict(self):
        P = self.R.parse_verdict
        self.assertEqual(P(json.dumps({"type": "result", "result": "VERDICT: ok\n- fine"}))[0], "ok")
        self.assertEqual(P("**VERDICT: block**\n- bad")[0], "block")
        self.assertIsNone(P("I think it is fine")[0])
        # a hook's error line after the JSON must not hide the verdict (10 Nov)
        noisy = json.dumps({"result": "VERDICT: ok\n- fine"}) + "\nSessionEnd hook [x.exe] failed: No such file"
        self.assertEqual(P(noisy)[0], "ok")
        self.assertEqual(P("warning: something\n" + json.dumps({"result": "VERDICT: block\n- no"}))[0], "block")


if __name__ == "__main__":
    unittest.main(verbosity=2)
