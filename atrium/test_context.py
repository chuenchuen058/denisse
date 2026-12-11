"""python -m unittest atrium.test_context -v  (temp vault, never the real one)"""
import datetime as dt
import importlib
import os
import tempfile
import time
import unittest
from pathlib import Path


def w(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class ContextPackTest(unittest.TestCase):
    def setUp(self):
        self.v = Path(tempfile.mkdtemp())
        self._old = os.environ.get("DENISSE_VAULT")
        os.environ["DENISSE_VAULT"] = str(self.v)
        from atrium import context
        self.ctx = importlib.reload(context)
        self.today = dt.date.today().isoformat()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("DENISSE_VAULT", None)
        else:
            os.environ["DENISSE_VAULT"] = self._old
        importlib.reload(self.ctx)

    def fill(self, waiting=300, state_lines=2000):
        w(self.v, "Atlas/Standing-Asks.md", "---\nname: x\n---\n- STANDING-RULE commit and push\n- second rule\n")
        w(self.v, "hot.md", "# Hot\n\n## Active right now\n- ACTIVE-ITEM voice is local\n\n## Waiting on Chuen\n"
          + "- ~~DONE-ITEM already approved~~\n- [x] TICKED-ITEM\n"
          + "".join(f"- waiting item {i} " + "w" * 30 + "\n" for i in range(waiting)) + "\n## Open hazards\n- z\n")
        w(self.v, "Denisse/STATE NOW.md", "---\nname: s\n---\n## STATE NOW\n**Running:** RUNNING-NOW\n\n**Waiting on Chuen:**\n"
          + "".join(f"- parked {i} " + "p" * 80 + "\n" for i in range(state_lines)) + "\n**Spend today:** SPEND-LINE\n")
        w(self.v, "Atlas/Settled.md", "---\nname: s\n---\n" + "".join(f"- 2026-10-{i % 28 + 1:02d} fact {i}\n" for i in range(60)))
        w(self.v, f"Calendar/Handoff-{self.today}.md", "## Log\n- 09:00 [codex] HANDOFF-LINE\n")
        w(self.v, "Atlas/Concepts/Learning/Learner-Model.md",
          "## Before planning anything about Chuen\n### Format\n- worked example first\n")

    def test_every_lane_stays_within_budget_and_keeps_essentials(self):
        self.fill()
        for lane in self.ctx.LANES:
            pack = self.ctx.build(lane)
            self.assertLessEqual(len(pack.text), pack.budget, lane)
            for must in ("STANDING-RULE", "RUNNING-NOW", "ACTIVE-ITEM", "## STATE NOW", "## Settled", "fact 59"):
                if lane == "copilot" and must in ("fact 59",):
                    continue
                self.assertIn(must, pack.text, f"{lane}: {must}")
            self.assertNotIn("fact 0\n", pack.text)
            self.assertFalse(pack.too_small, lane)

    def test_long_waiting_list_cannot_starve_later_sections(self):
        self.fill(waiting=2000)
        out = self.ctx.show("codex")
        self.assertIn("## STATE NOW", out)
        self.assertIn("## Settled", out)
        self.assertIn("full list in hot.md", out)  # the cut says where the rest is
        self.assertLessEqual(len(out), self.ctx.BUDGET["codex"])

    def test_done_items_are_excluded(self):
        self.fill(waiting=3)
        out = self.ctx.show("gemini")
        self.assertNotIn("DONE-ITEM", out)
        self.assertNotIn("TICKED-ITEM", out)
        self.assertIn("waiting item 0", out)

    def test_huge_state_note_is_cut_by_block_and_says_so(self):
        self.fill()
        out = self.ctx.show("claude")
        self.assertIn("more lines in this block", out)
        self.assertIn("SPEND-LINE", out)  # later blocks of STATE NOW survive the long one

    def test_missing_note_is_named_not_silent(self):
        self.fill()
        (self.v / "Atlas/Settled.md").unlink()
        out = self.ctx.show("claude")
        self.assertIn("source missing: Atlas/Settled.md", out)

    def test_optional_missing_note_is_marked_as_none_yet(self):
        self.fill()
        (self.v / f"Calendar/Handoff-{self.today}.md").unlink()
        self.assertIn("none yet", self.ctx.show("claude"))

    def test_unreadable_note_is_named(self):
        self.fill()
        orig = self.ctx._read_status
        def flaky(rel):
            return ("", "unreadable", 0.0) if rel == "hot.md" else orig(rel)
        self.ctx._read_status = flaky
        out = self.ctx.show("claude")
        self.assertIn("source unreadable: hot.md", out)

    def test_stale_note_is_flagged(self):
        self.fill()
        old = time.time() - 30 * 86400
        os.utime(self.v / "Denisse/STATE NOW.md", (old, old))
        out = self.ctx.show("claude")
        self.assertIn("possibly stale: Denisse/STATE NOW.md", out)

    def test_fresh_note_is_not_flagged(self):
        self.fill()
        self.assertNotIn("possibly stale", self.ctx.show("claude"))

    def test_impossible_budget_is_explicit_and_still_bounded(self):
        self.fill()
        self.ctx.BUDGET["tiny"] = 300
        pack = self.ctx.build("tiny")
        self.assertTrue(pack.too_small)
        self.assertIn("BUDGET TOO SMALL", pack.text)
        self.assertIn("Atlas/Standing-Asks.md", pack.text)
        self.assertLessEqual(len(pack.text), 300)

    def test_tiny_budget_below_the_header_is_still_bounded(self):
        self.fill()
        self.ctx.BUDGET["tiny"] = 40
        self.assertLessEqual(len(self.ctx.show("tiny")), 40)

    def test_small_budget_omits_low_priority_sections_by_name(self):
        self.fill()
        self.ctx.BUDGET["small"] = 900
        pack = self.ctx.build("small")
        self.assertLessEqual(len(pack.text), 900)
        self.assertIn("STANDING-RULE", pack.text)
        if pack.omitted:
            self.assertIn("Omitted for room", pack.text)

    def test_emptied_waiting_list_is_not_a_section(self):
        self.fill(waiting=0)
        self.assertNotIn("## Waiting on Chuen", self.ctx.show("claude"))

    def test_missing_vault_is_fine_and_explicit(self):
        os.environ["DENISSE_VAULT"] = str(self.v / "nope")
        importlib.reload(self.ctx)
        out = self.ctx.show("codex")
        self.assertIn("Shared context", out)
        self.assertIn("source missing", out)
        self.assertLessEqual(len(out), self.ctx.BUDGET["codex"])


if __name__ == "__main__":
    unittest.main()
