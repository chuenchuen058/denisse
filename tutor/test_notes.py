"""tutor/notes.py: render, write and render_index against a temp vault.

Every path is under a TemporaryDirectory; expected lines are built from
tutor.json's own templates (notes._N) so a wording change there is not a
test failure here.

    .venv\\Scripts\\python.exe -m unittest tutor.test_notes -v
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import conf, notes  # noqa: E402

_N = notes._N
_P = notes._P
TODAY = dt.date(2026, 12, 21)

RESULT = {
    "outcomes": ["State the sampling theorem"],
    "methods": [{"name": "Fourier transform", "equation": "X(f) = int x(t) e^{-j2pi ft} dt", "use": "spectra"},
                {"name": "Convolution", "equation": "", "use": ""}],
    "examples": [{"problem": "Sample a 3 kHz tone", "steps": ["Pick fs > 6 kHz", "Check aliasing"]}],
    "check": ["Can you state Nyquist?"],
    "topics": [{"name": "Sampling", "prerequisites": ["Fourier transform"]}, {"name": "Aliasing"}],
}
EMPTY = {"outcomes": [], "methods": [], "examples": [], "check": [], "topics": []}


class TempVault(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.vault = os.path.realpath(self._tmp.name)
        self.mod = conf.Module(os.path.join(self.vault, "Modules", "5CCYB020 Signals and Systems"),
                               "5CCYB020", "Signals and Systems")
        os.makedirs(self.mod.folder)

    def touch(self, path, text="x\n"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return path

    def assertInVault(self, path):
        self.assertTrue(notes._inside(self.vault, path), path)

    def hub(self):
        return self.touch(os.path.join(self.mod.folder, _P["hub_note"].format(module=self.mod.title)))

    def week_note(self, week):
        return self.touch(os.path.join(self.mod.week_dir(week),
                                       _P["week_note"].format(module=self.mod.title, week=week)))


class RenderTest(TempVault):
    def render(self, result=RESULT, **kw):
        kw.setdefault("sources", [])
        return notes.render(self.vault, self.mod, 3, result, today=TODAY, **kw)

    def test_front_matter_from_template(self):
        text = self.render()
        self.assertTrue(text.startswith("---\n"))
        name = _N["name"].format(slug=self.mod.slug, week=3)
        self.assertIn(f"name: {name}\n", text)
        self.assertIn(TODAY.isoformat(), text)
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))

    def test_custom_name_wins(self):
        self.assertIn("name: my-slug\n", self.render(name="my-slug"))

    def test_lists_laid_out_by_templates(self):
        text = self.render()
        self.assertIn(_N["outcome"].format(text="State the sampling theorem"), text)
        m = RESULT["methods"][0]
        self.assertIn(_N["method"].format(name=m["name"],
                                          equation=_N["method_equation"].format(equation=m["equation"]),
                                          use=_N["method_use"].format(use=m["use"])), text)
        self.assertIn(_N["method"].format(name="Convolution", equation="", use=""), text)
        self.assertIn(_N["example"].format(n=1, problem="Sample a 3 kHz tone"), text)
        self.assertIn(_N["example_step"].format(n=2, text="Check aliasing"), text)
        self.assertIn(_N["check"].format(text="Can you state Nyquist?"), text)
        self.assertIn(_N["topic"].format(name="Sampling", prerequisites=_N["topic_prerequisites"].format(
            list="Fourier transform")), text)
        self.assertIn(_N["topic"].format(name="Aliasing", prerequisites=""), text)
        self.assertNotIn(_N["empty"], text)

    def test_sections_in_order(self):
        text = self.render()
        heads = [_N[k] for k in ("sources_heading", "outcomes_heading", "methods_heading",
                                 "examples_heading", "check_heading", "topics_heading")]
        self.assertEqual([text.index(h) for h in heads], sorted(text.index(h) for h in heads))

    def test_empty_result_says_nothing_found_per_section(self):
        self.assertEqual(self.render(EMPTY).count(_N["empty"]), 5)

    def test_links_only_to_notes_that_exist(self):
        week_link = _N["week_link"].format(module=self.mod.title, week=3)
        hub_link = _N["hub_link"].format(module=self.mod.title)
        index_link = _N["index_link"].format(module=self.mod.title)
        text = self.render()
        self.assertNotIn(week_link, text)
        self.assertNotIn(hub_link, text)
        self.assertIn(index_link, text)
        self.hub()
        self.week_note(3)
        self.assertIn(_N["link_sep"].join([week_link, hub_link, index_link]), self.render())

    def test_sources_inside_vault_linked_outside_plain(self):
        inside = self.touch(os.path.join(self.mod.week_dir(3), "Lecture 3.pdf"))
        with tempfile.TemporaryDirectory() as other:
            outside = os.path.join(other, "Handout.pdf")
            text = self.render(sources=[inside, outside])
        self.assertIn(_N["source_link"].format(path=os.path.relpath(inside, self.vault).replace(os.sep, "/"),
                                               name="Lecture 3.pdf"), text)
        self.assertIn(_N["source_plain"].format(name="Handout.pdf"), text)

    def test_incomplete_callout_names_missing_chunks(self):
        text = self.render(missing=[2, 4], chunks=5)
        first = _N["incomplete_callout"][0].format(failed=2, chunks=5, list="2, 4")
        self.assertIn(first, text)
        self.assertNotIn(_N["incomplete_callout"][0].split("{")[0].strip(), self.render())

    def test_provenance_ocr_and_pending_pages_warned(self):
        src = self.touch(os.path.join(self.mod.week_dir(3), "Scan.pdf"))
        prov = {src: {"ocr_pages": [3, 1], "pending_pages": [7], "capped_pages": [5]}}
        text = self.render(sources=[src], provenance=prov)
        ocr = notes.CONFIG["extract"]["ocr"]
        sep = _N["list_sep"]
        self.assertIn(ocr["note_warning"].format(name="Scan.pdf", pages=sep.join(["1", "3"])), text)
        self.assertIn(ocr["incomplete_warning"].format(name="Scan.pdf", pages=sep.join(["5", "7"])), text)

    def test_render_writes_nothing(self):
        before = sorted(os.walk(self.vault))
        self.render()
        self.assertEqual(sorted(os.walk(self.vault)), before)


class WriteTest(TempVault):
    def setUp(self):
        super().setUp()
        self.path = notes.note_path(self.mod, 3)
        self.text = notes.render(self.vault, self.mod, 3, RESULT, [], TODAY)

    def test_new_note_written_and_fingerprinted(self):
        written = {}
        path, kept = notes.write(self.path, self.text, written)
        self.assertEqual((path, kept), (self.path, False))
        self.assertInVault(path)
        self.assertEqual(notes.read(path), self.text)
        self.assertEqual(written[path], notes.fingerprint(self.text))

    def test_written_with_lf_line_endings(self):
        notes.write(self.path, self.text, {})
        with open(self.path, "rb") as f:
            self.assertNotIn(b"\r\n", f.read())

    def test_own_note_overwritten_in_place(self):
        written = {}
        notes.write(self.path, self.text, written)
        newer = self.text.replace("State the sampling theorem", "State it again")
        path, kept = notes.write(self.path, newer, written)
        self.assertEqual((path, kept), (self.path, False))
        self.assertEqual(notes.read(self.path), newer)
        self.assertFalse(os.path.exists(notes.copy_path(self.path)))

    def test_edited_note_kept_and_copy_written_beside_it(self):
        written = {}
        notes.write(self.path, self.text, written)
        his = self.text + "\nMy own line.\n"
        self.touch(self.path, his)
        path, kept = notes.write(self.path, self.text, written)
        self.assertTrue(kept)
        self.assertEqual(path, notes.copy_path(self.path))
        self.assertInVault(path)
        self.assertEqual(notes.read(self.path), his)
        copy = notes.read(path)
        name = _N["name"].format(slug=self.mod.slug, week=3)
        self.assertIn(f"name: {name}{_N['copy_name_suffix']}\n", copy)
        self.assertEqual(notes.unrename(copy), self.text)
        self.assertEqual(written[path], notes.fingerprint(copy))

    def test_unknown_file_is_his(self):
        self.touch(self.path, "his note\n")
        path, kept = notes.write(self.path, self.text, {})
        self.assertTrue(kept)
        self.assertEqual(notes.read(self.path), "his note\n")

    def test_own_copy_overwritten_on_next_run(self):
        written = {}
        self.touch(self.path, "his note\n")
        first, _ = notes.write(self.path, self.text, written)
        newer = self.text.replace("Convolution", "Correlation")
        second, kept = notes.write(self.path, newer, written)
        self.assertEqual((second, kept), (first, True))
        self.assertIn("Correlation", notes.read(second))

    def test_copy_that_is_his_too_refused(self):
        self.touch(self.path, "his note\n")
        self.touch(notes.copy_path(self.path), "his copy\n")
        with self.assertRaises(FileExistsError):
            notes.write(self.path, self.text, {})
        self.assertEqual(notes.read(notes.copy_path(self.path)), "his copy\n")

    def test_crlf_rewrite_by_a_tool_is_not_an_edit(self):
        written = {}
        notes.write(self.path, self.text, written)
        self.touch(self.path, self.text.replace("\n", "\r\n"))
        path, kept = notes.write(self.path, self.text, written)
        self.assertEqual((path, kept), (self.path, False))

    def test_every_file_stays_in_temp_vault(self):
        written = {}
        self.touch(self.path, "his\n")
        notes.write(self.path, self.text, written)
        for p in written:
            self.assertInVault(p)
        for root, _dirs, files in os.walk(self.vault):
            for f in files:
                self.assertInVault(os.path.join(root, f))


class RenderIndexTest(TempVault):
    TOPICS = {"topics": [{"name": "Sampling", "lectures": [2, 3], "prerequisites": ["Fourier"],
                          "coursework": ["CW1"]},
                         {"name": "Aliasing", "lectures": [3]}]}

    def index(self, lectures, topic_map=None, **kw):
        return notes.render_index(self.vault, self.mod, lectures, topic_map or {}, TODAY, **kw)

    def test_weeks_with_a_note_listed_in_number_order(self):
        lectures = {"10": {"note": "n10"}, "2": {"note": "n2"}, "5": {}}
        text = self.index(lectures)
        w2 = _N["index_week"].format(module=self.mod.title, week=2, copy="")
        w10 = _N["index_week"].format(module=self.mod.title, week=10, copy="")
        self.assertIn(w2, text)
        self.assertIn(w10, text)
        self.assertLess(text.index(w2), text.index(w10))
        self.assertNotIn(_N["index_week"].format(module=self.mod.title, week=5, copy=""), text)
        self.assertNotIn(_N["index_none"], text)

    def test_no_notes_says_so(self):
        text = self.index({})
        self.assertIn(_N["index_none"], text)
        self.assertIn(_N["empty"], text)

    def test_kept_copy_linked_by_stem(self):
        copy = notes.copy_path(notes.note_path(self.mod, 4))
        text = self.index({"4": {"note": "n", "copy": copy}})
        stem = os.path.splitext(os.path.basename(copy))[0]
        self.assertIn(_N["index_week"].format(
            module=self.mod.title, week=4,
            copy=_N["index_week_copy"].format(copy=stem, tutor=conf.tutor_name())), text)

    def test_topic_map_lines(self):
        text = self.index({"2": {"note": "n"}}, self.TOPICS)
        sep = _N["list_sep"]
        self.assertIn(_N["index_topic"].format(
            name="Sampling", weeks=sep.join(["2", "3"]),
            prerequisites=_N["index_topic_prerequisites"].format(list="Fourier"),
            coursework=_N["index_topic_coursework"].format(list="CW1")), text)
        self.assertIn(_N["index_topic"].format(name="Aliasing", weeks="3", prerequisites="", coursework=""),
                      text)

    def test_hub_and_extra_links(self):
        hub_link = _N["hub_link"].format(module=self.mod.title)
        self.assertNotIn(hub_link, self.index({}))
        self.hub()
        text = self.index({}, extra_links=["[[Extra]]"])
        self.assertIn(_N["link_sep"].join([hub_link, "[[Extra]]"]), text)

    def test_front_matter_name(self):
        text = self.index({})
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("name: " + _N["index_name"].format(slug=self.mod.slug) + "\n", text)

    def test_index_written_through_write_stays_in_vault(self):
        written = {}
        path, kept = notes.write(notes.index_path(self.mod), self.index({"2": {"note": "n"}}, self.TOPICS),
                                 written)
        self.assertFalse(kept)
        self.assertInVault(path)
        self.assertEqual(os.path.dirname(path), self.mod.folder)


if __name__ == "__main__":
    unittest.main()
