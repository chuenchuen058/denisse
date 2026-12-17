"""python -m unittest atrium.test_autopilot_goals -v

The autopilot's goal-driven idea source (atrium/autopilot_goals.py, through atrium/autopilot.py
refill). A temp vault and repo, a fake planner, a recording vault lock: no Claude, no model, no
network, never the real vault or queue."""
import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from atrium import autopilot as AP
from atrium import autopilot_goals as AG

ROOT = Path(__file__).resolve().parent.parent
AT = dt.datetime(2026, 12, 17, 14, 0)
NOTE = "Atlas/Task Ideas.md"
TAIL = "Atlas/Projects/Robotic Tail/Robotic Tail.md"
MMIA = "Atlas/Projects/MMIA/MMIA.md"


def shipped() -> dict:
    text = (ROOT / "orchestra" / "config.json").read_text(encoding="utf-8")
    return {k: v for k, v in json.loads(text).items() if not k.startswith("_")}


def w(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def ideas_note(inbox: list[str], turned: list[str] = ()) -> str:
    return ("# Task Ideas\n\n## Inbox\n\n" + "".join(f"- {l}\n" for l in inbox)
            + "\n## Turned into tasks\n\n" + "".join(f"{l}\n" for l in turned))


class Lock:
    def __init__(self):
        self.held = False

    def __enter__(self):
        self.held = True
        return self

    def __exit__(self, *exc):
        self.held = False


class Planner:
    """A fake Claude planner: records each prompt, answers `reply`."""

    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def __call__(self, prompt, cfg):
        self.prompts.append(prompt)
        return self.reply


def idea(project, text, changes="docs/validation.md Dice table", check="rerun eval on 5 cases", kind="result",
         outside=""):
    return {"project": project, "text": text, "changes": changes, "check": check, "kind": kind, "outside": outside}


REPLY = {"ideas": [
    idea("MMIA", "Report tumour Dice on the LiTS subset against the fine-tuned model"),
    idea("MMIA", "Rename helper modules for clarity", kind="refactor"),
    idea("MMIA", "Show the breathing liver in a one-click viewer demo", kind="demo"),
    idea("MMIA", "Publish the demo page with one de-identified case", kind="demo", outside="publishes a web page"),
    idea("MMIA", "A fourth MMIA idea over the per-project cap", kind="result"),
    idea("Tail", "Simulate tendon tail bend angle for 8 versus 12 segments", kind="question", changes="", check="x"),
    idea("Tail", "Simulate tendon tail bend angle for 8 versus 12 segments", kind="question",
         changes="scripts/tail_sim.py bend angle", check="plot of angle per segment count"),
    idea("Nope", "An idea for a project that is not configured"),
]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="goals-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault, self.repo = self.tmp / "vault", self.tmp / "repo"
        self.review = self.repo / ".review"
        self.review.mkdir(parents=True)
        w(self.repo, "README.md", "# Home repo\nWhat it does.\n")
        cfg = shipped()
        g = dict(cfg["autopilot_goals"])
        g.update({"on": True, "min_open": 3, "per_project": 3, "interval_hours": 6,
                  "projects": [{"name": "MMIA", "about": "flagship", "notes": [MMIA], "repo": ""},
                               {"name": "Tail", "about": "supporting", "notes": [TAIL]}]})
        cfg.update({"autopilot_goals": g, "autopilot_sources": ["inbox", "goals"], "autopilot_sources_off": [],
                    "autopilot_gate": [], "autopilot_max_per_refill": 9, "autopilot_max_per_hour": 9,
                    "autopilot_max_per_day": 9, "autopilot_max_drafts_per_day": 9})
        cfg["autopilot_spec"] = {**cfg["autopilot_spec"], "on": False}
        self.cfg = cfg
        w(self.vault, "Atlas/Goals.md", "# Goals\n## Master's\n- research evidence, measured results\n")
        w(self.vault, MMIA, "# MMIA\n## Latest numbers\n- tumour Dice 0.64\n## Open questions\n- is FLR right?\n")
        w(self.vault, TAIL, "# Robotic Tail\n## Open questions\n- how many segments?\n")
        w(self.vault, NOTE, ideas_note(["Fix the tray"]))
        self.lock, self.logs, self.ledger = Lock(), [], {}

    def note(self) -> str:
        return (self.vault / NOTE).read_text(encoding="utf-8")

    def inbox(self) -> list[str]:
        return [l for _n, l in AP.section_lines(self.note(), "Inbox") if l.strip()]

    def step(self, planner, at=AT, **cfg):
        return AG.step(self.vault, {**self.cfg, **cfg}, self.ledger, at, home=self.repo, review=self.review,
                       lock=self.lock, log=self.logs.append, ask=planner)


class GoalsSourceTest(Base):
    def test_writes_ideas_when_the_inbox_is_low(self):
        planner = Planner(REPLY)
        added = self.step(planner)
        self.assertEqual(len(planner.prompts), 1)
        prompt = planner.prompts[0]
        for text in ("research evidence", "tumour Dice 0.64", "how many segments?", "Fix the tray", "Home repo"):
            self.assertIn(text, prompt)  # goals, project notes, Inbox lines and repo docs reach the planner
        inbox = self.inbox()
        self.assertEqual(len(added), 4)
        self.assertEqual(len(inbox), 5)
        marker = self.cfg["autopilot_ideas_home"]["marker"]
        for line in inbox[1:]:
            self.assertIn(marker, line)
            self.assertIn("(goals)", line)  # the source is on the line
        body = "\n".join(inbox)
        self.assertIn("Report tumour Dice", body)
        self.assertIn("one-click viewer demo", body)
        self.assertIn("8 versus 12 segments", body)
        self.assertIn("scripts/tail_sim.py", body)       # what it changes and how it is checked
        self.assertNotIn("Rename helper", body)          # a refactor does not count
        self.assertNotIn("fourth MMIA idea", body)       # per_project cap
        self.assertNotIn("not configured", body)         # not one of the projects
        self.assertIn(f"[[{TAIL[:-3]}]]", body)           # links the project's page
        flagged = [l for l in inbox if "Publish the demo page" in l]
        self.assertEqual(len(flagged), 1)
        self.assertIn(self.cfg["autopilot_goals"]["draft_flag"], flagged[0])
        self.assertTrue(all(self.cfg["autopilot_goals"]["draft_flag"] not in l for l in inbox if l not in flagged))
        self.assertEqual(self.ledger["goals_at"], AT.isoformat())

    def test_writes_nothing_when_the_inbox_is_full(self):
        w(self.vault, NOTE, ideas_note(["One", "Two", "Three"]))
        before = self.note()
        planner = Planner(REPLY)
        self.assertEqual(self.step(planner), [])
        self.assertEqual(planner.prompts, [])           # not even asked
        self.assertEqual(self.note(), before)
        self.assertNotIn("goals_at", self.ledger)

    def test_skips_duplicates_of_the_inbox_and_turned_into_tasks(self):
        home = self.cfg["autopilot_ideas_home"]
        found = home["line"].format(text="MMIA: report tumour Dice on LiTS subset against fine-tuned model",
                                    link="[[x]]", date="2026-12-16", marker=home["marker"])[2:]
        turned = home["ticked_line"].format(text="Simulate the tendon tail bend angle for 8 versus 12 segments (claude)",
                                            task="2026-12-16T1000-sim")
        w(self.vault, NOTE, ideas_note([found], [turned]))
        added = self.step(Planner(REPLY))
        body = "\n".join(added)
        self.assertNotIn("Report tumour Dice", body)     # fuzzy match of a found Inbox line
        self.assertNotIn("8 versus 12", body)            # fuzzy match of a ticked Turned-into-tasks line
        self.assertIn("one-click viewer demo", body)
        # And within one answer: the same idea twice is written once.
        self.ledger.clear()
        w(self.vault, NOTE, ideas_note([]))
        twice = {"ideas": [idea("MMIA", "Measure liver volume error in mm on IRCAD"),
                           idea("MMIA", "Measure the liver volume error in mm on IRCAD")]}
        self.assertEqual(len(self.step(Planner(twice))), 1)

    def test_respects_the_interval(self):
        planner = Planner({"ideas": []})
        self.step(planner)
        self.step(planner, at=AT + dt.timedelta(hours=5))
        self.assertEqual(len(planner.prompts), 1)        # interval_hours 6: not yet
        self.step(planner, at=AT + dt.timedelta(hours=6))
        self.assertEqual(len(planner.prompts), 2)

    def test_a_failing_planner_is_logged_and_waits_for_the_interval(self):
        def boom(prompt, cfg):
            raise RuntimeError("claude exited 1")
        self.assertEqual(self.step(boom), [])
        self.assertTrue(any("goals: no ideas" in l for l in self.logs))
        planner = Planner(REPLY)
        self.step(planner, at=AT + dt.timedelta(hours=1))
        self.assertEqual(planner.prompts, [])

    def test_off_or_not_a_source_or_no_claude_means_never_asked(self):
        planner = Planner(REPLY)
        self.step(planner, autopilot_goals={**self.cfg["autopilot_goals"], "on": False})
        self.step(planner, autopilot_sources_off=["goals"])
        self.assertEqual(planner.prompts, [])
        self.assertEqual(AG.step(self.vault, self.cfg, self.ledger, AT, home=self.repo, review=self.review,
                                 lock=self.lock, claude_ok=False), [])

    def test_shipped_config_has_every_number_and_the_prompt(self):
        g = shipped()["autopilot_goals"]
        for k in ("min_open", "per_project", "interval_hours", "prompt", "kinds", "projects", "goals_note",
                  "draft_flag", "example"):
            self.assertIn(k, g)
        self.assertIn("goals", shipped()["autopilot_sources"])
        defaults = json.loads((ROOT / "orchestra" / "config_defaults.json").read_text(encoding="utf-8"))
        self.assertEqual(defaults["autopilot_goals"], g)


class RefillTest(Base):
    def classify(self, c, cfg):
        self.seen.append(c)
        return {"actionable": True, "repo_only": True, "bugfix": False, "title": "", "files": [], "why": "fake",
                "outside_action": ""}

    def create(self, title, *, body, gate, kind, lane, auto, source, review, weight, headers=None):
        p = Path(review) / "queue" / f"2026-12-17T1400-{AP.slug_of(title)}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {title}\nQueue: {'auto' if auto else 'draft'}\n\n{body}\n", encoding="utf-8")
        self.made.append((title, auto))
        return p

    def test_refill_appends_and_a_flagged_line_becomes_a_draft(self):
        self.seen, self.made = [], []
        exe = self.repo / ".venv" / "Scripts" / "python.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("", encoding="utf-8")
        reply = {"ideas": [idea("MMIA", "Publish the demo page with one de-identified case", kind="demo",
                                outside="publishes a web page")]}
        AP.refill(cfg={**self.cfg, "autopilot_gate": [".venv\\Scripts\\python.exe scripts\\run_checks.py --fast"],
                       "autopilot_sources": ["inbox", "goals"]},
                  review=self.review, repo=self.repo, vault=self.vault, state={"tasks": {}},
                  available={"claude": None}, power={"ac": True}, busy={}, files_of=lambda t: set(),
                  log=self.logs.append, at=AT, create=self.create, classify=self.classify, lock=self.lock,
                  goals_ask=Planner(reply))
        self.assertTrue(any("Publish the demo page" in l for l in self.inbox() + [
            l for _n, l in AP.section_lines(self.note(), "Turned into tasks")]))
        made = dict(self.made)
        flagged = [t for t in made if "Publish the demo page" in t]
        self.assertEqual(len(flagged), 1, self.made)
        self.assertFalse(made[flagged[0]])               # a draft, whatever the classifier said
        self.assertTrue(made["Fix the tray"])            # Chuen's own repo-only line still auto
        ledger = AP.load_ledger(self.review)
        self.assertEqual(ledger["goals_at"], AT.isoformat())


if __name__ == "__main__":
    unittest.main()
