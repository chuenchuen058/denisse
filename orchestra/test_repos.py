"""Tests for another repo's config (a Repo: header, config repos; orchestra/repos.py) and for
project plans as a planner source (atrium/autopilot.py "plans"). A temp vault and queue only:
the real queue, the real MMIA checkout and the real vault are never touched. The two-repo runs
and merges are in test_repo_merge.py (slow: real git repos and a fake lane).

    .venv\\Scripts\\python.exe -m unittest orchestra.test_repos -v
"""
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


class RepoUnitTest(unittest.TestCase):
    def test_never_commit_patterns(self):
        pats = ["samples/", "out-study/", "dist/demo/", "*.nii.gz", "*.vtu", "*.stl"]
        files = ["samples/case.txt", "pipeline/samples/x.json", "out-study/convergence2.json", "dist/demo/a/index.html",
                 "a/b/liver.nii.gz", "mesh.vtu", "x/organ.stl", "dist/other/demo.html", "physics/planning.py",
                 "samples_readme.md", "physics/demo/x.py"]
        self.assertEqual(repos.never_commit_hits(files, pats),
                         sorted(["samples/case.txt", "pipeline/samples/x.json", "out-study/convergence2.json",
                                 "dist/demo/a/index.html", "a/b/liver.nii.gz", "mesh.vtu", "x/organ.stl"]))
        self.assertEqual(repos.never_commit_hits(["a.py"], []), [])

    def test_resolve_no_header_known_and_unknown(self):
        cfg = shipped()
        home, why = repos.resolve({}, cfg, Path("C:/home"))
        self.assertTrue(home.home)
        self.assertIsNone(why)
        mmia, why = repos.resolve({"repo": "MMIA"}, cfg, Path("C:/home"))
        self.assertIsNone(why)
        self.assertEqual((mmia.name, mmia.land_on, mmia.push), ("mmia", "chuen/accurate-physics", False))
        self.assertEqual(mmia.land_ref, "refs/heads/chuen/accurate-physics")
        none, why = repos.resolve({"repo": "nope"}, cfg, Path("C:/home"))
        self.assertIsNone(none)
        self.assertIn("'nope'", why)
        self.assertIn("mmia", why)

    def test_shipped_mmia_entry(self):
        """The first entry, as Chuen asked (13 Dec 2026): not main, .venv-build, never pushed,
        scan data never committed."""
        cfg, defaults = shipped(), shipped("config_defaults.json")
        for k in [k for k in defaults if k.startswith(("repo", "autopilot_plans", "plan_item"))]:
            self.assertEqual(cfg[k], defaults[k], k)
        m = repos.named("mmia", cfg)
        self.assertEqual(m.path, Path(r"C:\Users\Xichu\GitHub\scantovr-case-lab"))
        self.assertEqual(m.land_on, "chuen/accurate-physics")
        self.assertEqual(m.python, r".venv-build\Scripts\python.exe")
        self.assertEqual(m.gate_commands(), [r".venv-build\Scripts\python.exe -m unittest physics/test_physics.py "
                                             "physics/test_contact_conform.py physics/test_planning.py"])
        self.assertIs(m.push, False)
        for p in ("samples/", "out-study/", "dist/demo/", "*.nii.gz", "*.vtu", "*.stl"):
            self.assertIn(p, m.never_commit)
        self.assertEqual(cfg["autopilot_plans"], [{"note": "Atlas/Projects/Codex Hackathon/MMIA plan.md", "repo": "mmia"}])

    def test_a_repo_gate_is_a_known_shape_for_unattended_work(self):
        cfg = shipped()
        gate = repos.named("mmia", cfg).gate_commands()
        self.assertIsNone(unattended.problem("autopilot", "claude", gate, cfg))
        other = [gate[0] + " physics/test_other.py"]  # not the configured command: not trusted
        self.assertIn("known shape", unattended.problem("autopilot", "claude", other, cfg))
        self.assertIn("known shape", unattended.problem("autopilot", "claude", gate, {**cfg, "repos": {}}))


class PlanSourceTest(unittest.TestCase):
    PLAN = ("# P plan\n\n## Why\n- [ ] not a stage item\n\n"
            "## Stage 1: physics\n- [x] Done one. (4 Dec)\n"
            "- [ ] Convergence study on case 240. 11 Dec: re-run in progress (`out-study/c.json`).\n"
            "- [ ] Sensitivity bands over stiffness.\n\n"
            "## Stage 2: features\n- [ ] Measuring tool on the page. 11 Dec: numbers done; not yet on the page\n"
            "- [ ] ~~Old idea~~ dropped\n- [ ] Couinaud segments from the veins.\n"
            "- [ ] Email the results to the supervisor.\n\n"
            "## Stage 3: proof\n- [ ] 20 minutes with a surgeon.\n\n## Log\n- [ ] not a stage either\n")

    def setUp(self):
        from atrium import autopilot as AP
        self.AP = AP
        self.tmp = Path(tempfile.mkdtemp(prefix="plans-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.review, self.vault, self.home = self.tmp / "home" / ".review", self.tmp / "vault", self.tmp / "home"
        self.other = self.tmp / "other"
        self.review.mkdir(parents=True)
        shutil.copy(ROOT / ".review" / "TEMPLATE.md", self.review / "TEMPLATE.md")
        (self.vault / "Plans").mkdir(parents=True)
        (self.vault / "Plans" / "P.md").write_text(self.PLAN, encoding="utf-8")
        exe = self.other / ".venv" / "Scripts" / "python.exe"  # gate_runnable finds the repo's python
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")
        self.cfg = {**shipped(), "autopilot_sources": ["plans"],
                    "autopilot_plans": [{"note": "Plans/P.md", "repo": "other"}],
                    "repos": {"other": {"path": str(self.other), "land_on": LAND, "python": ".venv\\Scripts\\python.exe",
                                        "gate": ["{python} -m unittest discover"], "push": False, "never_commit": [],
                                        "about": "a test repo"}},
                    "autopilot_max_per_hour": 20, "autopilot_max_per_day": 20, "autopilot_max_per_refill": 10}
        self.logs, self.answers = [], {}

    def classify(self, c, cfg):
        a = {"actionable": True, "repo_only": True, "bugfix": False, "title": "", "files": [], "why": "fake"}
        a.update(self.answers.get(c.text, {}))
        return a

    def refill(self, **cfg):
        return self.AP.refill(cfg={**self.cfg, **cfg}, review=self.review, repo=self.home, vault=self.vault,
                              state={"tasks": {}, "lanes": {}}, available={"claude": None, "codex": None, "copilot": None},
                              power={"ac": True}, busy={}, files_of=lambda text: set(), log=self.logs.append,
                              classify=self.classify, at=dt.datetime(2026, 12, 13, 14, 0))

    def header(self, path, key):
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.startswith(key + ":"):
                return line.split(":", 1)[1].strip()
        return None

    def test_unticked_items_round_robin_over_the_stages(self):
        cands = self.AP.candidates(cfg=self.cfg, review=self.review, vault=self.vault, state={}, at=dt.datetime.now())
        self.assertEqual([c.text for c in cands], [
            "Convergence study on case 240.", "Measuring tool on the page.", "20 minutes with a surgeon.",
            "Sensitivity bands over stiffness.", "Couinaud segments from the veins.",
            "Email the results to the supervisor."])
        self.assertTrue(all(c.source == "plans" and c.repo == "other" and c.origin == "Plans/P.md" for c in cands))
        conv, meas = cands[0], cands[1]
        self.assertEqual(conv.line, 8)
        self.assertIn("11 Dec: re-run in progress", conv.context)
        self.assertIn("Stage 1: physics", conv.context)
        self.assertIn("11 Dec: numbers done; not yet on the page", meas.context)
        self.assertNotIn("atlas/", " ".join(c.context.lower() for c in cands), "context never trips the vault cue")

    def test_plan_items_become_repo_tasks_and_errands_stay_drafts(self):
        self.answers = {"20 minutes with a surgeon.": {"actionable": False, "repo_only": False},
                        # the model names the outside action (task 2026-12-16T0001: no keyword list)
                        "Email the results to the supervisor.": {"outside_action": "email the supervisor"}}
        made = self.refill()
        by_item = {self.header(p, "Plan-Item").split(": ", 1)[1]: p for p in made}
        self.assertNotIn("20 minutes with a surgeon.", by_item, "not actionable: dropped")
        conv = by_item["Convergence study on case 240."]
        self.assertEqual(self.header(conv, "Repo"), "other")
        self.assertEqual(self.header(conv, "Queue"), "auto")
        self.assertEqual(self.header(conv, "Plan-Item"), "Plans/P.md line 8: Convergence study on case 240.")
        text = conv.read_text(encoding="utf-8")
        self.assertIn(".venv\\Scripts\\python.exe -m unittest discover", text, "the repo's own gate")
        self.assertNotIn("run_checks", text)
        self.assertIn("Source: autopilot (Plans/P.md line 8)", text)
        self.assertIn("11 Dec: re-run in progress", text, "the progress note is context in the task")
        email = by_item["Email the results to the supervisor."]
        self.assertEqual(self.header(email, "Queue"), "draft", "sends as Chuen: a draft even if called repo-only")
        self.assertTrue(any("from plans" in l and "repo other" in l for l in self.logs))
        # the 14-day dedupe: nothing is made again from the same lines
        self.assertEqual(self.refill(), [])

    def test_in_person_and_bench_work_stays_a_draft_when_the_model_names_it(self):
        """Chuen's examples (13 Dec 2026): a surgeon meeting and a gel phantom test are never Queue: auto.
        Since 16 Dec the model names that action (the rule in the plans prompt), not a keyword list."""
        self.answers = {"Gel phantom push test with an embedded inclusion.": {"outside_action": "a bench experiment"},
                        "20 minutes with a surgeon.": {"outside_action": "meet a surgeon in person"}}
        (self.vault / "Plans" / "P.md").write_text(
            "## Stage 3: proof\n- [ ] Gel phantom push test with an embedded inclusion.\n"
            "- [ ] 20 minutes with a surgeon.\n", encoding="utf-8")
        made = self.refill()  # the fake model calls both actionable and repo-only
        self.assertEqual(len(made), 2)
        for p in made:
            self.assertEqual(self.header(p, "Queue"), "draft", p.name)
            self.assertIn("(outside the repo, as Chuen", p.read_text(encoding="utf-8"))
        self.assertIn("a meeting, a call, a lab or bench experiment",
                      self.cfg["autopilot_classify_prompt_by_source"]["plans"])

    def test_a_plan_whose_repo_is_not_configured_is_dropped(self):
        made = self.refill(autopilot_plans=[{"note": "Plans/P.md", "repo": "nope"}])
        self.assertEqual(made, [])
        self.assertTrue(any("not in config repos" in l for l in self.logs))

    def test_no_model_answer_holds_plan_items(self):
        def no_model(c, cfg):
            raise RuntimeError("Ollama down")
        made = self.AP.refill(cfg=self.cfg, review=self.review, repo=self.home, vault=self.vault,
                              state={"tasks": {}, "lanes": {}}, available={"claude": None},
                              power={"ac": True}, busy={}, files_of=lambda text: set(), log=self.logs.append,
                              classify=no_model, at=dt.datetime(2026, 12, 13, 14, 0))
        self.assertEqual(made, [])
        self.assertTrue(any("AUTOPILOT held plans" in l for l in self.logs))

    def test_the_vault_note_names_a_merged_plan_item_for_the_next_tidy(self):
        import runner
        R = importlib.reload(runner)
        task = R.Task(Path("t.md"), "T", {"plan-item": "Plans/P.md line 8: Convergence study"}, "", "")
        line = R.plan_item_line(task, {"merge": "merged", "integration": {"land_on": LAND}}, "PASS")
        self.assertIn("Plans/P.md line 8: Convergence study", line)
        self.assertIn(LAND, line)
        self.assertEqual(R.plan_item_line(task, {"merge": "merge conflict; merge by hand"}, "PASS"), "")
        self.assertEqual(R.plan_item_line(task, {"merge": "merged"}, "PARTIAL"), "")
        plain = R.Task(Path("t.md"), "T", {}, "", "")
        self.assertEqual(R.plan_item_line(plain, {"merge": "merged"}, "PASS"), "")

    def test_new_task_writes_extra_headers(self):
        sys.path.insert(0, str(HERE))
        import new_task
        p = new_task.create("Do a thing", body="b", gate=["x"], review=self.review, source="autopilot",
                            headers={"Repo": "other", "Plan-Item": "Plans/P.md line 8: thing", "Empty": ""})
        lines = p.read_text(encoding="utf-8").splitlines()
        i = lines.index("From: autopilot")
        self.assertEqual(lines[i + 1:i + 3], ["Repo: other", "Plan-Item: Plans/P.md line 8: thing"])
        self.assertNotIn("Empty:", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
