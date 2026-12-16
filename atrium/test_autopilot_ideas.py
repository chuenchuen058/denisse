"""python -m unittest atrium.test_autopilot_ideas -v

The autopilot's vault-wide idea source and its one home for ideas (atrium/autopilot_ideas.py,
through atrium/autopilot.py refill). A temp vault, a temp .review, a recording vault lock and fakes
for the classifier and task creation: no model, no network, never the real vault or queue."""
import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from atrium import autopilot as AP
from atrium import autopilot_ideas as AI

ROOT = Path(__file__).resolve().parent.parent
AT = dt.datetime(2026, 12, 16, 14, 0)
NOTE = "Atlas/Task Ideas.md"
OWN = "Make the hub show the tail project's next print (claude) — 16 Dec chat"
IDEAS = f"""---
name: Task Ideas
---
# Task Ideas

Write one line per idea under **Inbox**.

## Inbox

- {OWN}

## Turned into tasks
"""
PROJECT = """# Robotic Tail

## Status
- printed v4

## Next steps
- Add a clearance check to the tail sim script
- ~~Order bearings~~ ordered 3 Dec

## Log
- [ ] Write the segment sag test
- [x] Measure friction
"""
LINKS = """# Links Chuen sent

| Date | Link | What it is | Why he sent it |
|---|---|---|---|
| 2026-12-16 | [reel](https://example.org/a) | A tool that mines sessions | Asked if true: yes; ideas worth borrowing: mine agent sessions, spec-grilling |
| 2026-12-15 | [reel](https://example.org/b) | A dashboard ad | Skipped. |
"""


def shipped() -> dict:
    text = (ROOT / "orchestra" / "config.json").read_text(encoding="utf-8")
    return {k: v for k, v in json.loads(text).items() if not k.startswith("_")}


def w(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class Lock:
    """Records that every write happened inside it."""

    def __init__(self):
        self.held, self.entered = False, 0

    def __enter__(self):
        self.held, self.entered = True, self.entered + 1
        return self

    def __exit__(self, *exc):
        self.held = False


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ideas-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault, self.repo = self.tmp / "vault", self.tmp / "repo"
        self.review = self.repo / ".review"
        self.review.mkdir(parents=True)
        self.cfg = shipped()
        self.cfg.update({"autopilot_sources": ["inbox", "vault_ideas"], "autopilot_sources_off": [],
                         "autopilot_gate": [], "autopilot_max_per_refill": 9, "autopilot_max_per_hour": 9,
                         "autopilot_max_per_day": 9, "autopilot_max_drafts_per_day": 9})
        self.cfg["autopilot_spec"] = {**self.cfg["autopilot_spec"], "on": False}
        w(self.vault, NOTE, IDEAS)
        w(self.vault, "Atlas/Projects/Robotic Tail/Robotic Tail.md", PROJECT)
        w(self.vault, "Atlas/Links.md", LINKS)
        w(self.vault, "Atlas/Academic/CAB/Week 1.md", "## Next\n- [ ] Revise lecture 3\n")
        self.lock, self.logs, self.made, self.seen = Lock(), [], [], []
        self.writes = []
        from orchestra import vaultlock
        orig = vaultlock.replace_if_unchanged

        def spy(path, render):
            self.writes.append((Path(path).name, self.lock.held))
            return orig(path, render)
        vaultlock.replace_if_unchanged = spy
        self.addCleanup(setattr, vaultlock, "replace_if_unchanged", orig)

    def note(self) -> str:
        return (self.vault / NOTE).read_text(encoding="utf-8")

    def inbox(self) -> list[str]:
        return [l for _n, l in AP.section_lines(self.note(), "Inbox") if l.strip()]

    def turned(self) -> list[str]:
        return [l for _n, l in AP.section_lines(self.note(), "Turned into tasks") if l.strip()]

    def create(self, title, *, body, gate, kind, lane, auto, source, review, weight, headers=None):
        p = Path(review) / "queue" / f"2026-12-16T1400-{AP.slug_of(title)}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {title}\nQueue: {'auto' if auto else 'draft'}\n\n{body}\n", encoding="utf-8")
        self.made.append(title)
        return p

    def classify(self, c, cfg):
        self.seen.append((c.source, c.text))
        return {"actionable": self.actionable(c), "repo_only": False, "bugfix": False, "title": "", "files": [],
                "why": "fake"}

    def actionable(self, c):
        return False

    def refill(self, **cfg):
        return AP.refill(cfg={**self.cfg, **cfg}, review=self.review, repo=self.repo, vault=self.vault,
                         state={"tasks": {}}, available={"claude": None}, power={"ac": True}, busy={},
                         files_of=lambda t: set(), log=self.logs.append, at=AT, create=self.create,
                         classify=self.classify, lock=self.lock)


class VaultIdeasSourceTest(Base):
    def test_open_items_struck_ticked_and_excluded(self):
        got = [(c.source, c.text, c.link) for c in AI.from_vault_ideas(self.vault, self.cfg)]
        tail = "[[Atlas/Projects/Robotic Tail/Robotic Tail"
        self.assertIn(("vault_ideas", "Add a clearance check to the tail sim script", f"{tail}#Next steps]]"), got)
        self.assertIn(("vault_ideas", "Write the segment sag test", f"{tail}#Log]]"), got)
        texts = " ".join(t for _s, t, _l in got)
        self.assertNotIn("Order bearings", texts)       # struck through
        self.assertNotIn("Measure friction", texts)     # ticked
        self.assertNotIn("printed v4", texts)           # not an idea section
        self.assertNotIn("Revise lecture 3", texts)     # Atlas/Academic is excluded
        self.assertNotIn("Write one line", texts)       # the Inbox note is the Inbox source's

    def test_a_links_takeaway_is_an_idea_and_a_row_without_one_is_not(self):
        rows = [c for c in AI.from_vault_ideas(self.vault, self.cfg) if c.origin == "Atlas/Links.md"]
        self.assertEqual([c.text for c in rows], ["ideas worth borrowing: mine agent sessions, spec-grilling"])
        self.assertEqual(rows[0].link, "[[Atlas/Links#Links Chuen sent]]")
        self.assertIn("A tool that mines sessions", rows[0].context)

    def test_folders_sections_and_cues_are_config(self):
        vi = {**self.cfg["autopilot_vault_ideas"], "sections": [], "checkbox_patterns": [], "tables": []}
        self.assertEqual(AI.from_vault_ideas(self.vault, {**self.cfg, "autopilot_vault_ideas": vi}), [])
        vi = {**self.cfg["autopilot_vault_ideas"], "exclude": []}
        texts = [c.text for c in AI.from_vault_ideas(self.vault, {**self.cfg, "autopilot_vault_ideas": vi})]
        self.assertNotIn("Revise lecture 3", texts)  # not under the configured notes either
        vi = {**vi, "notes": ["Atlas/**/*.md"]}
        texts = [c.text for c in AI.from_vault_ideas(self.vault, {**self.cfg, "autopilot_vault_ideas": vi})]
        self.assertIn("Revise lecture 3", texts)


class IdeasHomeTest(Base):
    def test_a_checkbox_becomes_one_inbox_line_with_its_link_and_is_not_appended_twice(self):
        self.refill()
        lines = self.inbox()
        sag = [l for l in lines if "Write the segment sag test" in l]
        self.assertEqual(len(sag), 1)
        self.assertIn("[[Atlas/Projects/Robotic Tail/Robotic Tail#Log]]", sag[0])
        self.assertIn("2026-12-16", sag[0])
        self.assertIn(self.cfg["autopilot_ideas_home"]["marker"], sag[0])
        self.assertTrue(any("ideas worth borrowing" in l for l in lines))
        self.assertFalse(any("Order bearings" in l for l in lines))
        before = self.note()
        self.refill()
        self.assertEqual(self.note(), before)  # the same ideas: nothing appended again
        # Still not appended when the ledger has forgotten them: the text is already in the note.
        (self.review / AP.LEDGER).unlink()
        self.refill()
        self.assertEqual(sum("Write the segment sag test" in l for l in self.inbox()), 1)

    def test_inbox_is_read_first_chuens_lines_before_found_ones(self):
        self.refill()
        sources = [s for s, _t in self.seen]
        self.assertEqual(sources[0], "inbox")
        self.assertEqual(self.seen[0][1], OWN)
        self.assertEqual(set(sources[1:]), {"found"})  # vault ideas reach the planner only via the Inbox
        # A found line reaches the planner as the idea alone: its link and date stay on the Inbox line
        # (a vault path in the text would trip the acts-as-Chuen "write to the vault" cue).
        self.assertIn(("found", "Write the segment sag test"), self.seen)
        self.assertTrue(self.cfg["autopilot_sources"][0] == "inbox" and shipped()["autopilot_sources"][0] == "inbox")

    def test_a_picked_idea_moves_to_turned_into_tasks_and_is_ticked_when_it_merges(self):
        self.actionable = lambda c: "sag test" in c.text
        made = self.refill()
        self.assertEqual(len(made), 1)
        slug = made[0].stem
        self.assertFalse(any("sag test" in l for l in self.inbox()))
        turned = self.turned()
        self.assertEqual(len(turned), 1)
        self.assertTrue(turned[0].startswith("- [ ] Write the segment sag test"))
        self.assertTrue(turned[0].endswith(f"→ {slug}"))
        self.assertTrue(AI.tick(self.vault, slug, self.cfg, lock=self.lock))
        self.assertTrue(self.turned()[0].startswith("- [x] Write the segment sag test"))
        self.assertFalse(AI.tick(self.vault, slug, self.cfg, lock=self.lock))  # once

    def test_chuens_own_line_text_is_unchanged_after_a_refill_and_when_picked(self):
        self.refill()
        self.assertIn(f"- {OWN}", self.inbox())
        self.assertEqual(self.inbox()[0], f"- {OWN}")  # found ones go after his
        self.actionable = lambda c: c.source == "inbox"
        made = self.refill()
        self.assertEqual(len(made), 1)
        self.assertNotIn(f"- {OWN}", self.inbox())
        self.assertEqual(self.turned(), [f"- [ ] {OWN} → {made[0].stem}"])
        self.assertIn(OWN, self.note())

    def test_every_write_is_under_the_vault_lock(self):
        self.actionable = lambda c: c.source == "inbox"
        self.refill()
        self.assertGreaterEqual(len(self.writes), 2)  # the append and the move
        self.assertTrue(all(held for _name, held in self.writes), self.writes)
        self.assertGreaterEqual(self.lock.entered, 2)

    def test_a_note_changed_under_the_move_is_tried_again_next_refill(self):
        from orchestra import vaultlock
        self.actionable = lambda c: c.source == "inbox"
        spy = vaultlock.replace_if_unchanged
        calls = []

        def busy(path, render):
            calls.append(1)
            return False if len(calls) == 2 else spy(path, render)  # the move loses to an edit once
        vaultlock.replace_if_unchanged = busy
        made = self.refill()
        self.assertIn(f"- {OWN}", self.inbox())
        self.assertTrue(AP.load_ledger(self.review).get("idea_moves"))
        vaultlock.replace_if_unchanged = spy
        self.refill()
        self.assertEqual(self.turned(), [f"- [ ] {OWN} → {made[0].stem}"])
        self.assertFalse(AP.load_ledger(self.review).get("idea_moves"))

    def test_home_off_or_inbox_not_read_plans_the_sources_directly_and_writes_nothing(self):
        before = self.note()
        self.refill(autopilot_ideas_home={**self.cfg["autopilot_ideas_home"], "on": False})
        self.assertEqual(self.note(), before)
        self.assertIn("vault_ideas", {s for s, _t in self.seen})
        self.seen.clear()
        self.refill(autopilot_sources=["vault_ideas"])
        self.assertEqual(self.note(), before)

    def test_shipped_keys_match_the_defaults(self):
        defaults = json.loads((ROOT / "orchestra" / "config_defaults.json").read_text(encoding="utf-8"))
        for k in ("autopilot_vault_ideas", "autopilot_ideas_home", "autopilot_sources"):
            self.assertEqual(shipped()[k], defaults[k], k)
        self.assertIn("vault_ideas", shipped()["autopilot_ideas_home"]["collect"])


if __name__ == "__main__":
    unittest.main()
