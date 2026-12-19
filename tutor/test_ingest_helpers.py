"""tutor/ingest.py: the steps run() was split into, tested one by one on the
fixture vault (temp vault, temp state; no real vault, Ollama or Anki).

    python -m unittest discover -s tutor -p "test_*.py" -v
"""
from __future__ import annotations

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import conf, extract, ingest, ocr  # noqa: E402
from tutor.test_tutor import Fixture  # noqa: E402


class Helpers(Fixture):
    def setUp(self):
        super().setUp()
        self.modules = conf.modules(self.paths)
        self.state = ingest.load_state(self.paths)
        self.said = []
        self.ocr = ocr.Session(self.paths.data(conf.CONFIG["extract"]["ocr"]["cache_dir"]),
                               say=self.said.append, write=False)
        self.digests = {}
        self.texts = {}

    def read(self, path):
        if path not in self.texts:
            self.texts[path] = extract.read(path, ocr_session=self.ocr, digest=self.digests.get(path))
        return self.texts[path]

    def place(self):
        files_, _boxes, _own = ingest.files(self.paths, self.modules)
        return ingest._place_files(files_, self.state, self.modules, self.ocr, self.read,
                                   self.digests, "now", self.said.append)

    def test_place_files_groups_by_module_and_week(self):
        groups, unmatched = self.place()
        self.assertTrue(groups)
        for (slug, week), g in groups.items():
            self.assertEqual(g["module"].slug, slug)
            self.assertIsInstance(week, int)
            self.assertTrue(g["files"])
        # The txt with no week in it is recorded as unmatched, with a reason.
        self.assertTrue(any(r["path"] == self.txt and r["why"] for r in unmatched))
        # Every file seen is in the state by its hash.
        self.assertEqual(len(self.state["files"]), len(self.digests))

    def test_place_files_reads_a_duplicate_once(self):
        files_, _b, _o = ingest.files(self.paths, self.modules)
        dup = files_ + [files_[0]]
        groups, _un = ingest._place_files(dup, self.state, self.modules, self.ocr, self.read,
                                          self.digests, "now", self.said.append)
        again, _ = self.place()
        self.assertEqual({k: len(g["files"]) for k, g in groups.items()},
                         {k: len(g["files"]) for k, g in again.items()})

    def test_is_unchanged_needs_signature_written_note_and_nothing_incomplete(self):
        note = os.path.join(self.tmp, "n.md")
        rec = {"signature": "s", "written": note}
        self.assertFalse(ingest._is_unchanged(rec, "s"))        # note missing
        open(note, "w").close()
        self.assertTrue(ingest._is_unchanged(rec, "s"))
        self.assertFalse(ingest._is_unchanged(rec, "other"))     # files changed
        self.assertFalse(ingest._is_unchanged({**rec, "incomplete": [2]}, "s"))
        self.assertFalse(ingest._is_unchanged({}, "s"))

    def test_week_signature_follows_the_files(self):
        groups, _ = self.place()
        g = next(iter(groups.values()))
        first = ingest._week_signature(self.state, g)
        self.assertEqual(first, ingest._week_signature(self.state, g))
        digest = g["files"][0][1]
        self.state["files"][digest]["extraction"] = {"signature": "changed"}
        self.assertNotEqual(first, ingest._week_signature(self.state, g))

    def test_write_weeks_dry_run_writes_nothing(self):
        groups, _ = self.place()
        out = ingest._write_weeks(self.paths, self.state, groups, lambda p: self.read(p)[0],
                                  None, False, self.today, "now", self.said.append, None)
        self.assertEqual(out["written"], [])
        self.assertEqual(out["failed"], [])
        self.assertEqual(out["modules"], {})


if __name__ == "__main__":
    unittest.main()
