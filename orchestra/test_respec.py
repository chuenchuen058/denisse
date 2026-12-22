"""Tests for orchestra/respec.py (temp dirs and an injected planner only; no git, vault, queue or model).

    .venv\\Scripts\\python.exe -m unittest orchestra.test_respec -v
"""
import datetime as dt
import io
import sys
import tempfile
import unittest
import unittest.mock as mock
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import respec as RS  # noqa: E402

AT = dt.datetime(2026, 12, 22, 3, 0)
NO_PLANNER = "no spec (planner: {why})"

CFG = {
    "autopilot_body": "{text}\n\nWritten by the planner from {source} ({origin}); {context}.\nPlanner: {why}.\n\nCheck the premise.",
    "autopilot_source_line": "Source: {source} ({where})",
    "autopilot_source_names": {"improve": "the improvement review"},
    "repo_header": "Repo",
    "autopilot_spec": {
        "prompt": "Idea {text} from {source} ({where}); {context} {title} {repo} {files} {gate} {evidence} {max_decisions} {owner_kinds}",
        "words": {"heading": "## Spec", "goal": "Goal: {text}", "done_when": "Done when: {text}",
                  "files": "Files: {text}", "gate": "Gate: {text}", "risks": "Risks:", "decisions": "Decisions:",
                  "decision": "- {question} -> {answer} {tag}", "backed": "(from {source}: \"{quote}\")",
                  "guess_tag": "(GUESS: {why})", "guess": "GUESS", "no_planner": NO_PLANNER},
        "respec_why": "auto: re-planned {at}",
    },
}
MARK = "no spec (planner: "


def draft_text(why, queue="draft", title="Fix the thing", idea="Fix  the\nthing", extra_headers=""):
    return (f"# {title}\nQueue: {queue}\n{extra_headers}Lane: claude\n\n"
            f"Source: improve (orchestra/x.py line 3)\n\n"
            f"{idea}\n\nWritten by the planner from improve (orchestra/x.py); some context.\n"
            f"Planner: {why}.\n\nCheck the premise.\n\n## Gate\n```\n.venv\\Scripts\\python.exe check.py\n```\n")


ELIGIBLE = "claude ok; draft: " + MARK + "TimeoutError: slow)"
GOOD_SPEC = {"goal": "Fix it", "done_when": "tests pass", "files": ["x.py"], "gate": ["check"], "risks": [],
             "decisions": [], "question": "", "waiting": False}


class TmpQueue(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.q = Path(td.name)

    def put(self, name, text):
        p = self.q / name
        p.write_text(text, encoding="utf-8")
        return p


class HelperTest(unittest.TestCase):
    def test_mark_is_text_before_why(self):
        self.assertEqual(RS._mark(CFG), MARK)

    def test_template_regex_named_and_anonymous_groups(self):
        m = RS._template_regex("a {x} b {y} c", ("x",)).search("a 1 b 2 c")
        self.assertEqual(m.groupdict(), {"x": "1"})

    def test_template_regex_escapes_literals(self):
        self.assertIsNotNone(RS._template_regex("(a.b) {x}", ("x",)).search("(a.b) z"))
        self.assertIsNone(RS._template_regex("(a.b) {x}", ("x",)).search("(aXb) z"))

    def test_source_line_found(self):
        self.assertEqual(RS._source_line(draft_text(ELIGIBLE), CFG), ("improve", "orchestra/x.py line 3"))

    def test_source_line_missing_or_unconfigured(self):
        self.assertIsNone(RS._source_line("# t\nQueue: draft\n\nno source here\n", CFG))
        self.assertIsNone(RS._source_line(draft_text(ELIGIBLE), {}))

    def test_body_parts_reads_template_back(self):
        parts = RS._body_parts(draft_text(ELIGIBLE), CFG)
        self.assertEqual(parts["source"], "improve")
        self.assertEqual(parts["origin"], "orchestra/x.py")
        self.assertEqual(parts["context"], "some context")
        self.assertEqual(parts["why"], ELIGIBLE)
        self.assertEqual(parts["text"], "Fix  the\nthing")

    def test_body_parts_malformed_body_is_none(self):
        self.assertIsNone(RS._body_parts("# t\nQueue: draft\n\nJust a sentence, no template.\n", CFG))

    def test_body_start_without_source_line_uses_first_blank_line(self):
        text = "# t\nQueue: draft\n\nBody\n"
        self.assertEqual(RS._body_start(text, {}), text.index("Body"))
        self.assertEqual(RS._body_start("no blank line", {}), 0)


class FindTest(TmpQueue):
    def test_with_mark_eligible(self):
        self.put("a.md", draft_text(ELIGIBLE))
        [d] = RS.find(self.q, CFG)
        self.assertTrue(d.eligible)
        self.assertEqual(d.planner, ELIGIBLE)
        self.assertIn("re-plannable", d.why)

    def test_other_draft_reason_first_is_not_eligible(self):
        why = "draft: needs Chuen; " + MARK + "boom)"
        self.put("a.md", draft_text(why))
        [d] = RS.find(self.q, CFG)
        self.assertFalse(d.eligible)
        self.assertIn("stays a draft", d.why)
        self.assertIn("draft: needs Chuen", d.why)

    def test_without_mark_skipped(self):
        self.put("a.md", draft_text("claude ok; draft: needs Chuen"))
        self.assertEqual(RS.find(self.q, CFG), [])

    def test_auto_reports_malformed_and_non_md_skipped(self):
        self.put("auto.md", draft_text(ELIGIBLE, queue="auto"))
        self.put("a.report.md", draft_text(ELIGIBLE))
        self.put("bad.md", "# t\nQueue: draft\n\nno template\n")
        self.put("note.txt", draft_text(ELIGIBLE))
        self.assertEqual(RS.find(self.q, CFG), [])

    def test_sorted_by_name(self):
        self.put("b.md", draft_text(ELIGIBLE))
        self.put("a.md", draft_text(ELIGIBLE))
        self.assertEqual([d.path.name for d in RS.find(self.q, CFG)], ["a.md", "b.md"])

    def test_unreadable_file_skipped(self):
        self.put("a.md", draft_text(ELIGIBLE))
        with mock.patch.object(RS.R, "parse_task", side_effect=OSError("gone")):
            self.assertEqual(RS.find(self.q, CFG), [])

    def test_empty_queue(self):
        self.assertEqual(RS.find(self.q, CFG), [])


class CandidateTest(TmpQueue):
    def test_reads_idea_source_and_gate(self):
        p = self.put("a.md", draft_text(ELIGIBLE, extra_headers="Repo: mmia\n"))
        d = RS.Draft(p, ELIGIBLE, True, "")
        c, cls, gate, title = RS.candidate(d, CFG)
        self.assertEqual(c.source, "improve")  # the display name maps back to the config key
        self.assertEqual(c.origin, "orchestra/x.py line 3")  # the Source line's where wins
        self.assertEqual(c.text, "Fix the thing")  # whitespace collapsed
        self.assertEqual(c.repo, "mmia")
        self.assertEqual(c.context, "some context")
        self.assertTrue(cls["repo_only"])
        self.assertEqual(gate, [".venv\\Scripts\\python.exe check.py"])
        self.assertEqual(title, "Fix the thing")

    def test_malformed_body_gives_empty_candidate(self):
        p = self.put("a.md", "# t\nQueue: draft\n\nnothing\n")
        c, cls, gate, _ = RS.candidate(RS.Draft(p, "", False, ""), CFG)
        self.assertEqual((c.text, c.origin, c.repo), ("", "", ""))
        self.assertFalse(cls["repo_only"])


class RewriteTest(TmpQueue):
    def rewritten(self, text=None):
        p = self.put("a.md", text or draft_text(ELIGIBLE))
        d = RS.find(self.q, CFG)[0]
        RS.rewrite(d, GOOD_SPEC, CFG, AT)
        return p, p.read_text(encoding="utf-8")

    def test_becomes_auto_and_keeps_body(self):
        p, new = self.rewritten()
        self.assertIn("\nQueue: auto\n", new)
        self.assertNotIn("Queue: draft", new)
        self.assertIn("## Spec", new)
        self.assertIn("Goal: Fix it", new)
        self.assertIn("Fix  the\nthing", new)  # the idea is untouched
        self.assertIn("Check the premise.", new)
        self.assertIn("## Gate", new)
        self.assertLess(new.index("## Spec"), new.index("Fix  the"))  # spec above the idea

    def test_planner_reason_replaced_by_respec_why(self):
        _, new = self.rewritten()
        self.assertIn("Planner: claude ok; auto: re-planned 2026-12-22T03:00.", new)
        self.assertNotIn(MARK, new)

    def test_no_temp_file_left_and_result_parses_as_auto(self):
        p, _ = self.rewritten()
        self.assertEqual([x.name for x in self.q.iterdir()], ["a.md"])
        self.assertTrue(RS.R.parse_task(p).auto)
        self.assertEqual(RS.find(self.q, CFG), [])  # no longer a draft to find


class ApplyTest(TmpQueue):
    def setUp(self):
        super().setUp()
        self.p = self.put("a.md", draft_text(ELIGIBLE))
        self.before = self.p.read_text(encoding="utf-8")
        self.said = []
        self.addCleanup(mock.patch.stopall)
        mock.patch("atrium.autopilot_spec.evidence", return_value="-").start()
        mock.patch("atrium.autopilot_spec.backed", return_value=(True, "ok")).start()

    def run_apply(self, ask, drafts=None):
        drafts = RS.find(self.q, CFG) if drafts is None else drafts
        return RS.apply(drafts, CFG, vault=None, repo=self.q, at=AT, ask=ask, say=self.said.append)

    def test_good_spec_rewrites(self):
        self.assertEqual(self.run_apply(lambda prompt, cfg: dict(GOOD_SPEC)), [self.p])
        self.assertIn("Queue: auto", self.p.read_text(encoding="utf-8"))
        self.assertIn("re-planned", self.said[0])

    def test_planner_failure_leaves_file_alone(self):
        def ask(prompt, cfg):
            raise TimeoutError("slow")
        self.assertEqual(self.run_apply(ask), [])
        self.assertEqual(self.p.read_text(encoding="utf-8"), self.before)
        self.assertIn("planner still failed (TimeoutError", self.said[0])

    def test_planner_non_object_leaves_file_alone(self):
        self.assertEqual(self.run_apply(lambda prompt, cfg: "not json"), [])
        self.assertEqual(self.p.read_text(encoding="utf-8"), self.before)

    def test_waiting_spec_needs_chuen(self):
        # no done_when -> spec["waiting"]
        self.assertEqual(self.run_apply(lambda prompt, cfg: {"goal": "g"}), [])
        self.assertEqual(self.p.read_text(encoding="utf-8"), self.before)
        self.assertIn("needs Chuen", self.said[0])

    def test_owner_decision_needs_chuen(self):
        raw = {"goal": "g", "done_when": "d",
               "decisions": [{"question": "Which colour?", "answer": "red", "owner": True,
                              "source": "", "quote": ""}]}
        self.assertEqual(self.run_apply(lambda prompt, cfg: raw), [])
        self.assertEqual(self.p.read_text(encoding="utf-8"), self.before)
        self.assertIn("Which colour?", self.said[0])

    def test_ineligible_draft_never_asks(self):
        calls = []
        d = RS.Draft(self.p, "", False, "")
        self.assertEqual(self.run_apply(lambda *a: calls.append(a), drafts=[d]), [])
        self.assertEqual(calls, [])

    def test_ask_returns_no_one_rewritten(self):
        # ask answering "no" (an empty object) must never rewrite the draft
        self.assertEqual(self.run_apply(lambda prompt, cfg: {}), [])
        self.assertEqual(self.p.read_text(encoding="utf-8"), self.before)


class MainTest(TmpQueue):
    def run_main(self, argv):
        out = io.StringIO()
        with mock.patch.object(RS.R, "load_config", return_value=CFG), \
                mock.patch.object(RS.R, "QUEUE", self.q), redirect_stdout(out):
            rc = RS.main(argv)
        return rc, out.getvalue()

    def test_empty_queue_print_only(self):
        rc, out = self.run_main([])
        self.assertEqual(rc, 0)
        self.assertIn("0 draft(s) with no spec", out)
        self.assertIn("print-only", out)

    def test_lists_without_changing(self):
        p = self.put("a.md", draft_text(ELIGIBLE))
        before = p.read_text(encoding="utf-8")
        rc, out = self.run_main([])
        self.assertEqual(rc, 0)
        self.assertIn("1 draft(s) with no spec; 1 re-plannable", out)
        self.assertIn("a.md", out)
        self.assertEqual(p.read_text(encoding="utf-8"), before)

    def test_apply_rewrites_via_apply(self):
        p = self.put("a.md", draft_text(ELIGIBLE))
        with mock.patch.object(RS, "apply", return_value=[p]) as ap:
            rc, out = self.run_main(["--apply"])
        self.assertEqual(rc, 0)
        self.assertEqual(ap.call_args.kwargs["vault"], None)
        self.assertIn("1 rewritten to Queue: auto", out)

    def test_apply_empty_queue(self):
        rc, out = self.run_main(["--apply"])
        self.assertEqual(rc, 0)
        self.assertIn("0 rewritten", out)


if __name__ == "__main__":
    unittest.main()
