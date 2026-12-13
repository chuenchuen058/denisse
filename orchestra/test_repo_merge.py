"""Tests for Orchestra working in another repo (a Repo: header, config repos; orchestra/repos.py):
a Repo: task runs and lands there, never-commit paths, no push, an unknown repo, and a task
without Repo: as before. Temp repos only: the real queue and the real MMIA checkout are never
touched.

    .venv\\Scripts\\python.exe -m unittest orchestra.test_repo_merge -v
"""
# checks: slow  (real git repos, a fake lane, combined-tree merges in two repos)
import datetime as dt
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["ORCHESTRA_LIVE_WINDOW"] = "false"
os.environ["ORCHESTRA_TOASTS"] = "false"

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))
import testing_git  # noqa: E402
import repos  # noqa: E402
import unattended  # noqa: E402
from test_integration import CHECK_LIB, ENV, GATE, LIB, TASK, build_integration_repo  # noqa: E402

LAND = "land"
REPO_TASK = TASK.replace("Lane: fake\n", "Lane: fake\nRepo: {repo}\n")


def shipped(name="config.json") -> dict:
    return {k: v for k, v in json.loads((HERE / name).read_text(encoding="utf-8")).items() if not k.startswith("_")}


def build_other_repo(repo):
    """The second repo: main, plus a landing branch one commit ahead of it."""
    g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
    g("init", "-q", "-b", "main")
    g("config", "user.name", "t")
    g("config", "user.email", "t@t")
    (repo / ".gitignore").write_text(".venv\n")
    (repo / "lib.py").write_text(LIB)
    (repo / "check_lib.py").write_text(CHECK_LIB)
    g("add", ".")
    g("commit", "-qm", "init")
    g("branch", LAND)
    g("checkout", "-q", LAND)
    (repo / "landed.txt").write_text("on the landing branch only\n")
    g("add", "landed.txt")
    g("commit", "-qm", "landing branch work")
    g("checkout", "-q", "main")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "keep.txt").write_text("other venv")


class TwoRepoTest(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = testing_git.from_template(self, self.tmp / "repo", build_integration_repo)
        self.other = testing_git.from_template(self, self.tmp / "other", build_other_repo)
        self.prompt = self.tmp / "prompt.txt"
        self.cfg_repos = {"other": {"path": str(self.other), "land_on": LAND, "python": sys.executable,
                                    "venv_dir": ".venv", "gate": ['"{python}" -m unittest discover -s . -p "check_*.py"'],
                                    "push": False, "never_commit": ["samples/", "*.stl"], "about": "a test repo"}}
        os.environ.update(ORCHESTRA_REPO=str(self.repo), ORCHESTRA_DAILY_SPEND_CAP_USD="50",
                          ORCHESTRA_TIMEOUT_S=json.dumps({"light": 30, "heavy": 60}), ORCHESTRA_POWER="ac",
                          ORCHESTRA_REPOS=json.dumps(self.cfg_repos))
        for k in ENV:
            os.environ.pop(k, None)
        os.environ["FAKE_REVIEW_FLAG"] = str(self.tmp / "reviewed.txt")
        os.environ["FAKE_PROMPT_FILE"] = str(self.prompt)
        import runner
        self.R = importlib.reload(runner)

    def tearDown(self):
        self.R.TARGET = None
        for root in (self.R.WORKTREES, self.other.parent / f"{self.other.name}-wt"):
            for wt in (root.glob("*") if root.exists() else []):
                self.R.unlink_link(wt / ".venv")
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in (*ENV, "ORCHESTRA_REPOS", "FAKE_PROMPT_FILE"):
            os.environ.pop(k, None)

    def git(self, *a, cwd=None):
        return subprocess.run(["git", *a], cwd=cwd or self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    def add(self, slug, repo=None):
        p = self.R.QUEUE / f"{slug}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmpl = REPO_TASK if repo else TASK
        p.write_text(tmpl.format(slug=slug, gate=GATE, repo=repo,
                                 written=dt.datetime.now().strftime("%Y-%m-%dT%H:%M")))
        return p

    def tick(self, edits):
        os.environ["FAKE_EDITS"] = json.dumps(edits)
        return self.R.tick()

    def state(self, slug):
        return json.loads(self.R.STATE_FILE.read_text())["tasks"][slug]

    FEATURE = {"feature.py": "import lib\n\ndef shout():\n    return lib.greet().upper()\n",
               "check_feature.py": "import unittest, feature\n\nclass T(unittest.TestCase):\n"
                                   "    def test(self):\n        self.assertEqual(feature.shout(), 'HI')\n"}

    def test_a_repo_task_runs_there_and_lands_on_its_landing_branch(self):
        home_head, other_main, other_land = (self.git("rev-parse", "HEAD"), self.git("rev-parse", "main", cwd=self.other),
                                             self.git("rev-parse", LAND, cwd=self.other))
        self.add("mm1", repo="other")
        self.assertEqual(self.tick(self.FEATURE), "PASS")
        # landed on the landing branch of the other repo, on top of its own work
        self.assertIn("shout", self.git("show", f"{LAND}:feature.py", cwd=self.other))
        self.assertEqual(self.git("rev-parse", f"{LAND}^1", cwd=self.other), other_land)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.other), other_main, "main is not the landing branch")
        self.assertEqual(self.git("rev-parse", "HEAD"), home_head, "this repo untouched")
        self.assertFalse((self.repo / "feature.py").exists())
        ts = self.state("mm1")
        self.assertEqual((ts["repo"], ts["merge"]), ("other", "merged"))
        self.assertEqual(ts["integration"]["land_on"], LAND)
        self.assertTrue(any(c.startswith("repo gate: pass") for c in ts["integration"]["checks"]), ts["integration"])
        self.assertIn("not pushed", ts["push"])
        self.assertIn("explicit yes", ts["push"])
        # the lane worked in the other repo's worktree folder, branched from the landing branch
        prompt = self.prompt.read_text()
        self.assertIn("repo other", prompt)
        self.assertIn(f"merged onto {LAND}", prompt)
        self.assertIn(str(self.other), prompt)
        self.assertFalse(any(self.R.WORKTREES.glob("mm1*")) if self.R.WORKTREES.exists() else False)
        log = self.R.LOG_FILE.read_text(encoding="utf-8")
        self.assertIn("push mm1: not pushed", log)
        self.assertEqual(self.R.TARGET, None, "the tick resets the target")

    def test_landing_branch_checked_out_in_the_main_checkout_is_fast_forwarded_there(self):
        self.git("checkout", "-q", LAND, cwd=self.other)
        self.add("mm2", repo="other")
        self.assertEqual(self.tick(self.FEATURE), "PASS")
        self.assertTrue((self.other / "feature.py").exists(), "the checkout's files follow")
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=no", cwd=self.other), "")

    def test_never_commit_paths_are_refused_at_merge(self):
        before = self.git("rev-parse", LAND, cwd=self.other)
        self.add("mm3", repo="other")
        result = self.tick({**self.FEATURE, "samples/scan.txt": "licensed scan\n", "mesh/liver.stl": "solid\n"})
        self.assertEqual(result, "INTEGRATION-REJECTED")
        self.assertEqual(self.git("rev-parse", LAND, cwd=self.other), before, "nothing landed")
        why = (self.R.PARKED / "mm3.why.txt").read_text()
        self.assertIn("must never commit", why)
        self.assertIn("samples/scan.txt", why)
        self.assertIn("mesh/liver.stl", why)
        self.assertTrue(self.git("rev-parse", "--verify", "review/mm3", cwd=self.other), "branch kept")

    def test_push_is_never_called_for_a_push_false_repo(self):
        import aftercare
        self.R.C["auto_push"] = True
        for slug, repo in (("mm4", "other"), ("home4", None)):
            self.add(slug, repo=repo)
            task = next(t for t in self.R.load_queue() if t.slug == slug)
            self.R.use_target(task)
            try:
                wt, branch = self.R.fresh_worktree(task)
                (wt / "feature.py").write_text(self.FEATURE["feature.py"])
                self.git("add", "feature.py", cwd=wt)
                self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "w", cwd=wt)
                self.R.REPORTS.mkdir(parents=True, exist_ok=True)
                (self.R.REPORTS / f"{slug}.md").write_text("RESULT: PASS\nGATE: ok\nHUMAN: none\nPREMISE: right\n")
                st = self.R.load_state()
                with mock.patch.object(aftercare, "push", return_value="pushed (fake)") as push, \
                        mock.patch.object(self.R, "aftercare_on", return_value=True):
                    result = self.R.finish(task, st, wt, branch, "ran", 1, self.R.main_checkout_status())
                self.assertEqual(result, "PASS", slug)
                if repo:
                    push.assert_not_called()
                    self.assertIn("not pushed", st["tasks"][slug]["push"])
                else:  # this repo pushes as before: the mock is the one the runner calls
                    push.assert_called_once()
                    self.assertEqual(Path(push.call_args[0][0]), self.repo)
                    self.assertEqual(st["tasks"][slug]["push"], "pushed (fake)")
            finally:
                self.R.TARGET = None

    def test_an_unknown_repo_is_parked_with_the_reason(self):
        self.add("mm5", repo="nope")
        self.assertEqual(self.tick(self.FEATURE), "idle")
        self.assertFalse((self.R.QUEUE / "mm5.md").exists())
        why = (self.R.PARKED / "mm5.why.txt").read_text()
        self.assertIn("unknown repo 'nope'", why)
        self.assertIn("other", why, "names the repos it does know")
        self.assertFalse(any(self.R.WORKTREES.glob("mm5*")) if self.R.WORKTREES.exists() else False)

    def test_a_task_without_repo_works_here_as_before(self):
        other_land = self.git("rev-parse", LAND, cwd=self.other)
        self.add("plain")
        self.assertEqual(self.tick(self.FEATURE), "PASS")
        self.assertTrue((self.repo / "feature.py").exists(), "merged onto this repo's master")
        self.assertEqual(self.git("rev-parse", LAND, cwd=self.other), other_land, "the other repo untouched")
        ts = self.state("plain")
        self.assertNotIn("repo", ts)
        self.assertNotIn("land_on", ts["integration"])
        self.assertTrue(any(c.startswith("run_checks --fast") for c in ts["integration"]["checks"]))
        self.assertNotIn("## Repo", self.prompt.read_text())

    def test_drop_landed_looks_in_the_tasks_own_repo(self):
        # review/x in the other repo has a commit not on its landing branch: not landed there,
        # while this repo has no such branch at all (which counts as landed).
        self.git("branch", "review/x", LAND, cwd=self.other)
        self.git("checkout", "-q", "review/x", cwd=self.other)
        (self.other / "x.txt").write_text("x\n")
        self.git("add", "x.txt", cwd=self.other)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", cwd=self.other)
        self.git("checkout", "-q", "main", cwd=self.other)
        self.assertFalse(self.R.branch_landed("review/x", "other"))
        self.assertTrue(self.R.branch_landed("review/x"))
        self.assertFalse(self.R.branch_landed("review/x", "gone-from-config"))
        self.git("branch", "-f", LAND, "review/x", cwd=self.other)
        self.assertTrue(self.R.branch_landed("review/x", "other"))

    def test_status_and_state_now_name_the_repo(self):
        self.add("mm6", repo="other")
        import status
        importlib.reload(status)
        q = {r["slug"]: r for r in status.collect()["queue"]}
        self.assertEqual(q["mm6"]["repo"], "other")
        self.assertIn("repo other", status.render(status.collect()))
        import state_now
        importlib.reload(state_now)
        self.assertIn("repo other", state_now.build())


if __name__ == "__main__":
    unittest.main()
