"""tutor/study.py: study mode -- a fixture vault (tutor.test_dive.make_vault), PDFs made here, a fake model.

Never touches the real vault, memory/, Ollama, Claude or the network: every engine is a
function in `calls`, the learner model is a fake core, window titles are strings.

    .venv\\Scripts\\python.exe -m unittest tutor.test_study -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import conf, dive, rules, session, study  # noqa: E402
from tutor import __main__ as cli  # noqa: E402
from tutor.test_dive import MODULES, SECRET, SS, make_vault  # noqa: E402

C, SAY = study.C, study.C["say"]
V = session._V
QUOTE = "Convolution is commutative and associative; convolution with a Dirac delta returns the signal."
COVERED_PAGE = ["Lecture 3: Convolution",
                "Convolution of two signals slides one over the other",
                "and integrates the product.",
                "Convolution is commutative and associative.",
                "Convolution with a Dirac delta returns the signal."]
UNCOVERED_PAGE = ["Quantum chromodynamics: gluon colour confinement,",
                  "asymptotic freedom, quarks bound into hadrons by strong",
                  "interaction lattice renormalisation beta function."]


def make_pdf(path: str, pages: list) -> str:
    import fitz
    os.makedirs(os.path.dirname(path), exist_ok=True)
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page()
        if lines:
            page.insert_text((50, 72), "\n".join(lines), fontsize=10)
    doc.save(path)
    doc.close()
    return path


def reply(covered=True, about=3, questions=3, quote=QUOTE):
    """What a model gives for a page: more lines and questions than study.json keeps."""
    if not covered:
        return {"covered": False}
    return {"covered": True,
            "about": [f"About line {i}." for i in range(1, about + 1)],
            "methods": [{"name": "Convolution integral",
                         "steps": ["Flip one signal.", "Slide it by t.", "Multiply the two.", "Integrate the product."]}],
            "example": {"problem": "Convolve a signal with a Dirac delta.", "steps": ["Write the integral.", "Use the sifting property."],
                        "answer": "The signal itself."},
            "questions": [{"question": f"Question {i}: what does convolution with a delta give?",
                           "parts": [{"part": "It returns the signal.", "quote": quote},
                                     {"part": "Something not in the notes.", "quote": "gluons bind quarks into hadrons tightly"}]}
                          for i in range(1, questions + 1)]}


class FakeModel:
    """One engine: explains (the study prompt), explains a step again, or marks (session's prompt)."""

    def __init__(self, explain=None, verdicts=(V["right"],), fail=False):
        self.log, self.explain, self.verdicts, self.fail = [], explain or reply(), verdicts, fail

    def __call__(self, system, user):
        self.log.append(system + "\n" + user)
        if self.fail:
            raise study.model.ModelError("busy")
        if "REFERENCE parts" in user:
            return json.dumps({"parts": [{"n": n, "verdict": v, "mistake_type": "other", "comment": "c", "fix": "f"}
                                         for n, v in enumerate(self.verdicts, 1)]})
        if "explanation" in study._P["again_schema"] and study._P["again_schema"] in user:
            return json.dumps({"explanation": "Slower: the delta picks out one value."})
        return json.dumps(self.explain)


def refuse(system, user):
    raise AssertionError("no model may be asked here")


class FakeCore:
    def __init__(self):
        self.data = {"beliefs": []}
        self.saved = 0

    def load(self):
        return self.data

    def save(self, data):
        self.saved += 1

    def write_note(self, data):
        pass

    def add_belief(self, data, claim, area, source, evidence=""):
        data["beliefs"].append({"id": f"b{len(data['beliefs'])}", "claim": claim, "area": area, "status": "current"})

    def supersede(self, data, bid, claim, source="stated", evidence=""):
        for b in data["beliefs"]:
            if b["id"] == bid:
                b["status"] = "superseded"
        self.add_belief(data, claim, "", source, evidence)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.paths = make_vault(self.tmp)
        rules.reset()
        self.addCleanup(rules.reset)
        dive._SOURCES.clear()
        self.addCleanup(dive._SOURCES.clear)
        code, title = conf.split_folder(SS)
        self.module = conf.Module(os.path.join(self.paths.vault, MODULES, SS), code, title)
        self.pdf = make_pdf(os.path.join(self.module.week_dir(3), "Lecture 3 slides.pdf"),
                            [COVERED_PAGE, UNCOVERED_PAGE, []])


class PageTextTest(Base):
    def test_the_text_layer_first_and_pages_counted(self):
        text, pages = study.page_text(self.pdf, 1)
        self.assertIn("commutative and associative", text)
        self.assertEqual(pages, 3)

    def test_no_such_page(self):
        with self.assertRaises(study.StudyError):
            study.page_text(self.pdf, 9)

    def test_a_page_without_text_goes_to_ocr_only_then(self):
        seen = []
        text, _ = study.page_text(self.pdf, 3, ocr_page=lambda p: (seen.append(p) or "OCR words here", ""))
        self.assertEqual((text, len(seen)), ("OCR words here", 1))
        study.page_text(self.pdf, 1, ocr_page=refuse)  # a page with text never reaches OCR

    def test_no_text_and_no_ocr_is_said(self):
        with self.assertRaisesRegex(study.StudyError, "no text layer"):
            study.page_text(self.pdf, 3, ocr_page=lambda p: ("", "OCR is off"))


class ExplainTest(Base):
    def test_page_text_to_an_explanation_of_the_right_shape(self):
        local = FakeModel()
        v = study.explain(self.paths, self.pdf, 1, calls={"local": local, "claude": refuse})
        cur = v["current"]
        self.assertEqual(cur["refused"], "")
        self.assertEqual(len(cur["about"]), C["counts"]["about_lines"])  # the model gave 3: two kept
        self.assertEqual(cur["methods"][0]["steps"][0], "Flip one signal.")
        self.assertEqual(cur["example"]["answer"], "The signal itself.")
        self.assertEqual(len(cur["questions"]), C["counts"]["questions"])
        self.assertNotIn("parts", cur["questions"][0])  # the expected answer is not shown before he answers
        self.assertEqual((cur["engine"], cur["module"]), ("local", self.module.title))
        self.assertTrue(cur["sources"])
        self.assertIn("commutative and associative", local.log[0])  # the page went to the model
        self.assertNotIn(SECRET, "\n".join(local.log))  # coursework is never read for grounding
        text = study.render(v)
        self.assertIn("1. Flip one signal.", text)
        self.assertEqual(study.status(self.paths), v)  # kept as the current page

    def test_a_page_the_notes_do_not_cover_is_refused_without_a_model(self):
        v = study.explain(self.paths, self.pdf, 2, calls={"local": refuse, "claude": refuse})
        self.assertIn("will not make an explanation up", v["current"]["refused"])
        self.assertEqual((v["current"]["about"], v["current"]["questions"]), ([], []))

    def test_don_declines_then_claude_is_asked_and_its_decline_stands(self):
        local, claude = FakeModel(reply(covered=False)), FakeModel(reply(covered=False))
        v = study.explain(self.paths, self.pdf, 1, calls={"local": local, "claude": claude})
        self.assertEqual((len(local.log), len(claude.log)), (1, 1))
        self.assertIn("do not cover", v["current"]["refused"])
        self.assertEqual(v["current"]["methods"], [])

    def test_don_declines_and_claude_explains(self):
        local, claude = FakeModel(reply(covered=False)), FakeModel()
        v = study.explain(self.paths, self.pdf, 1, calls={"local": local, "claude": claude})
        self.assertEqual(v["current"]["engine"], "claude")

    def test_a_page_marked_hard_goes_to_claude_first(self):
        hard = [{"file": "(?i)lecture 3", "pages": [1]}]
        with unittest.mock.patch.dict(C, hard=hard):
            v = study.explain(self.paths, self.pdf, 1, calls={"local": refuse, "claude": FakeModel()})
        self.assertEqual(v["current"]["engine"], "claude")
        self.assertFalse(study.hard(self.pdf, 1))  # the shipped config marks nothing hard

    def test_coursework_is_refused_before_any_model(self):
        cw = make_pdf(os.path.join(self.module.week_dir(3), "Coursework 1.pdf"), [COVERED_PAGE])
        with self.assertRaisesRegex(study.StudyError, "coursework"):
            study.explain(self.paths, cw, 1, calls={"local": refuse, "claude": refuse})
        note = os.path.join(self.paths.vault, MODULES, SS, "Coursework", "Coursework.md")
        with self.assertRaisesRegex(study.StudyError, "coursework"):
            study.explain(self.paths, note, 1, calls={"local": refuse, "claude": refuse})
        self.assertIsNone(study.load(self.paths)["current"])

    def test_next_page_and_explain_a_step_again(self):
        model = FakeModel()
        study.explain(self.paths, self.pdf, 1, calls={"local": model})
        v = study.again(self.paths, 1, 2, calls={"local": model})
        self.assertEqual(v["current"]["again"]["step"], 2)
        self.assertIn("Slower", v["current"]["again"]["text"])
        self.assertIn("Slide it by t.", model.log[-1])
        with self.assertRaises(study.StudyError):
            study.again(self.paths, 1, 9, calls={"local": model})
        v = study.next_page(self.paths, calls={"local": refuse})  # page 2: not in the notes, no model
        self.assertEqual(v["current"]["page"], 2)
        self.assertTrue(v["current"]["refused"])


class MarkTest(Base):
    def setUp(self):
        super().setUp()
        self.model = FakeModel(verdicts=(V["wrong"],))
        study.explain(self.paths, self.pdf, 1, calls={"local": self.model})

    def test_each_answer_marked_part_by_part_and_a_slip_feeds_the_learner(self):
        core = FakeCore()
        v = study.answer(self.paths, 1, "it gives zero", calls={"local": self.model}, core=core)
        q = v["current"]["questions"][0]
        self.assertEqual([r["state"] for r in q["result"]], [V["wrong"], session.UNCOVERED])  # the second: not in notes
        self.assertIsNone(v["current"]["questions"][1]["result"])  # only the question answered is marked
        claims = [b["claim"] for b in core.data["beliefs"] if b["status"] == "current"]
        self.assertEqual(len(claims), 1)
        self.assertIn("Question 1", claims[0])
        lines = study.render_marks(q)
        self.assertEqual(len(lines), 2)
        # right later: the slip is superseded
        self.model.verdicts = (V["right"],)
        study.answer(self.paths, 1, "the signal", calls={"local": self.model}, core=core)
        self.assertEqual(len([b for b in core.data["beliefs"] if b["status"] == "current"]), 1)
        self.assertNotEqual([b["claim"] for b in core.data["beliefs"] if b["status"] == "current"], claims)

    def test_marking_never_goes_to_claude(self):
        study.answer(self.paths, 1, "x", calls={"local": self.model, "claude": refuse}, core=FakeCore())

    def test_no_such_question(self):
        with self.assertRaises(study.StudyError):
            study.answer(self.paths, 7, "x", calls={"local": self.model}, core=FakeCore())

    def test_the_command_marks_straight_after_each_answer(self):
        said, asked = [], iter(["it gives zero", ""])
        model = FakeModel(verdicts=(V["partial"],))
        rc = study.run_cli(self.paths, file=self.pdf, page=1, calls={"local": model}, core=FakeCore(),
                           ask=lambda _p: next(asked), say=said.append)
        self.assertEqual(rc, 0)
        q1 = next(i for i, s in enumerate(said) if s.startswith(SAY["question"].split("{")[0]))
        self.assertIn(V["partial"], said[q1 + 1])  # the mark comes straight after question 1, before question 2
        self.assertTrue(said[q1 + 3].startswith(SAY["question"].split("{")[0]))


    def test_python_m_tutor_study(self):
        with unittest.mock.patch("builtins.input", side_effect=EOFError), unittest.mock.patch("sys.stdout"):
            rc = cli.main(["study", "--vault", self.paths.vault, "--state", self.paths.state, "--file", self.pdf,
                           "--page", "1"], calls={"local": FakeModel()}, learner_core=FakeCore())
        self.assertEqual(rc, 0)
        self.assertEqual(study.load(self.paths)["current"]["page"], 1)


class FollowTest(Base):
    def test_page_changes_from_window_titles(self):
        f = study.Follower()
        seen = [f.see(t) for t in ["Lecture 3 slides.pdf - page 1 - Viewer", "Lecture 3 slides.pdf - page 1 - Viewer",
                                   "Inbox - Mail", "Lecture 3 slides.pdf - page 2 - Viewer",
                                   "Lecture 3 slides.pdf - Viewer", "Notes.md - Editor"]]
        self.assertEqual(seen, [{"file": "Lecture 3 slides.pdf", "page": 1}, None, None,
                                {"file": "Lecture 3 slides.pdf", "page": 2}, None,
                                {"file": "Notes.md", "page": C["page"]["first"]}])

    def test_follow_explains_each_new_page_once(self):
        titles = iter(["Lecture 3 slides.pdf - page 1", "Lecture 3 slides.pdf - page 1", "Lecture 3 slides.pdf - page 2"])
        said, slept, model = [], [], FakeModel()
        study.follow(self.paths, calls={"local": model}, title=lambda: next(titles), sleep=slept.append,
                     say=said.append, polls=3)
        self.assertEqual(len(model.log), 1)  # page 1 once; page 2 is not in the notes: refused, no model
        self.assertEqual(study.load(self.paths)["current"]["page"], 2)
        self.assertEqual(slept, [C["follow"]["interval_s"]] * 2)

    def test_the_title_patterns_and_interval_are_config(self):
        self.assertTrue(C["follow"]["titles"])
        self.assertIsNone(study.parse_title("anything", patterns=[]))
        self.assertEqual(study.parse_title("X - p. 4", patterns=[r"^(?P<file>\w) - p\. (?P<page>\d+)"]),
                         {"file": "X", "page": 4})


if __name__ == "__main__":
    unittest.main()
