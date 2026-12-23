"""python -m unittest atrium.test_autopilot_reports -v

How the autopilot reads a session report (atrium/autopilot.py report_sections), the follow-ups
it makes from one (atrium/autopilot_review.py from_followups) and what the improvement review
says its ideas came from. A temp .review, the shipped orchestra/config.json: no model, no vault."""
import datetime as dt
import json
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from atrium import autopilot as AP
from atrium import autopilot_review as RV

ROOT = Path(__file__).resolve().parent.parent
AT = dt.datetime(2026, 12, 22, 9, 0)


def shipped() -> dict:
    text = (ROOT / "orchestra" / "config.json").read_text(encoding="utf-8")
    return {k: v for k, v in json.loads(text).items() if not k.startswith("_")}


class ReportSectionsTest(unittest.TestCase):
    def test_result_is_the_one_word_whatever_follows_it(self):
        for text, want in (("RESULT: PARTIAL\nGATE: g -> ok\n", "PARTIAL"),
                           ("RESULT: PARTIAL\n\nGATE: g -> ok\n", "PARTIAL"),  # a blank line before GATE
                           ("RESULT: PARTIAL (the gate broke)\nGATE: g\n", "PARTIAL"),
                           ("RESULT: partial\nGATE: g\n", "PARTIAL"),
                           ("RESULT: FAIL\nsee below\nGATE: g\n", "FAIL"),
                           ("Report of the run\nRESULT: pass\nGATE: g\n", "PASS"),  # a preamble above it
                           ("GATE: g\n", ""), ("", "")):
            self.assertEqual(AP.report_sections(text)["RESULT"], want, text)

    def test_the_blocks_keep_their_lines(self):
        sec = AP.report_sections("RESULT: PARTIAL\n\nGATE: g -> ok\nNOT DONE:\n- one\n- two\nODD:\n- none\n")
        self.assertEqual(sec["GATE"], "g -> ok")
        self.assertEqual(sec["NOT DONE"].split(), ["-", "one", "-", "two"])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="reports-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        self.review = self.repo / ".review"
        (self.review / "parked").mkdir(parents=True)
        self.cfg = shipped()

    def park(self, slug: str, report: str) -> None:
        (self.review / "parked" / f"{slug}.md").write_text(f"# Task {slug}\nQueue: auto\n", encoding="utf-8")
        (self.review / "parked" / f"{slug}.report.md").write_text(report, encoding="utf-8")


class FollowupsTest(Base):
    def test_repo_examples_below_the_configured_header_do_not_reassign_a_report(self):
        self.park("a", "RESULT: FAIL\n")
        self.cfg["autopilot_key_header_lines"] = 2
        with (self.review / "parked" / "a.md").open("a", encoding="utf-8") as f:
            f.write("\nExample\nRepo: elsewhere\n")
        self.assertEqual(len(RV.weak_reports(self.review, "", self.cfg, AT)), 1)

    def test_a_partial_report_with_a_blank_line_after_result_still_gets_its_follow_up(self):
        self.park("a", "RESULT: PARTIAL\nGATE: g -> ok\nNOT DONE:\n- the last step\n")
        self.park("b", "RESULT: PARTIAL\n\nGATE: g -> ok\nNOT DONE:\n- the other step\n")
        self.park("c", "RESULT: PASS\n\nGATE: g -> ok\nNOT DONE:\n- nothing much\n")
        self.cfg["autopilot_followups"] = dict(self.cfg["autopilot_followups"], globs=["parked/*.report.md"],
                                               results=["PARTIAL"], days=30)
        got = RV.from_followups(self.review, self.cfg, dt.datetime.now())
        self.assertEqual([(c.origin, c.text, c.bugfix) for c in got], [("a", "Task a", True), ("b", "Task b", True)])

    def test_a_passed_report_is_not_a_weak_one_and_a_bug_result_marks_its_not_done_lines(self):
        self.park("b", "RESULT: PARTIAL\n\nGATE: g\nNOT DONE:\n- the other step\n")
        self.park("c", "RESULT: PASS\n\nGATE: g\nNOT DONE:\n- nothing much\n")
        weak = RV.weak_reports(self.review, "", self.cfg, AT)
        self.assertEqual(len(weak), 1, weak)
        self.assertTrue(weak[0].startswith("b: PARTIAL; NOT DONE: the other step"), weak)
        bug = {c.origin: c.bugfix for c in AP.from_reports(self.review, self.cfg, AT) if c.source == "not_done"}
        self.assertEqual(bug, {"b": True, "c": False})


class StateWriteTest(Base):
    def test_failed_replacements_leave_no_scratch_file(self):
        before = set(self.review.iterdir())
        with mock.patch.object(AP.os, "replace", side_effect=PermissionError):
            for write in (lambda: AP.idle_ticks(self.review, True),
                          lambda: AP.planner_failed(self.review, "key", "busy", AT)):
                with self.assertRaises(PermissionError):
                    write()
                self.assertEqual(set(self.review.iterdir()), before)


class ReviewLabelTest(Base):
    def test_ideas_from_the_facts_are_not_said_to_be_claudes(self):
        (self.repo / "big.py").write_text("def huge():\n" + "    x = 1\n" * 200, encoding="utf-8")
        cfg = dict(self.cfg, autopilot_review_projects=[{"repo": "", "weight": 1}], autopilot_review_gap_minutes=0)
        taken = "Tidy the thing Claude proposed"
        known = {AP.Candidate("improve", "review:" + str(cfg.get("autopilot_home_repo_name") or "this repo"),
                              taken, repo="").key}

        def run(ask):
            return RV.review_candidates(cfg=cfg, review=self.review, home=self.repo, vault=None, ledger={}, at=AT,
                                        log=lambda _s: None, claude_ok=False, gate_of=lambda _n: ["g"],
                                        known=known, ask=ask)
        out, why = run(lambda prompt, cwd: {"tasks": [{"title": taken, "files": ["big.py"]}]})
        self.assertTrue(out)  # Claude's one idea is already written: the facts give the tasks
        self.assertTrue(all("(templates)" in c.context for c in out), [c.context for c in out])
        self.assertIn("(templates)", why[-1])
        out, why = run(lambda prompt, cwd: {"tasks": [{"title": "Split huge() in two", "files": ["big.py"]}]})
        self.assertEqual([c.text for c in out], ["Split huge() in two"])
        self.assertIn("(claude)", why[-1])


if __name__ == "__main__":
    unittest.main()
