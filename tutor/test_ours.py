"""Whose note is it? The tutor's own notes are not taken for ones he edited.

Chuen, 26 Nov 2026: Don kept writing "(tutor update)" copies beside notes he
had never touched. What is pinned here: a change only a tool makes (line
endings, a BOM, the front matter's dates and layout) is no edit; a run that
did not save, or an older run saving over a newer one, makes no copy; a real
edit still does; and a copy is folded back only when neither side has an
edit of his.

Never touches the real vault: temp folders and the fixture vault only.

    .venv\\Scripts\\python.exe -m unittest tutor.test_ours -v
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import testing_git  # noqa: E402
from tutor import conf, don, ingest, notes  # noqa: E402
from tutor.test_don import DonFixture, setUpModule, tearDownModule  # noqa: E402,F401
from tutor.test_progress import ProgressFixture  # noqa: E402

CFG = conf.CONFIG
N = CFG["note"]
OURS = N["ours"]

NOTE = ("---\nname: don-signals-progress\ndescription: \"Signals: what Don has read.\"\nupdated: 2026-11-09\n"
        "type: reference\ntags: [academic, tutor, progress]\ngenerated_by: denisse-tutor\n---\n\n"
        "# Signals: progress with Don\n\n## Material read\n\n- 29 file(s) read.\n")
NEWER = NOTE.replace("2026-11-09", "2026-11-26").replace("29 file(s)", "40 file(s)")


def raw(path):
    with open(path, "rb") as f:
        return f.read()


def put(path, text, newline="\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline=newline) as f:
        f.write(text)


class NormaliseTests(unittest.TestCase):
    def same(self, changed):
        self.assertEqual(notes.fingerprint(changed), notes.fingerprint(NOTE))
        self.assertTrue(notes.matches(changed, notes.fingerprint(NOTE)))

    def test_line_endings_bom_and_trailing_blanks_are_not_an_edit(self):
        self.same(NOTE.replace("\n", "\r\n"))
        self.same("﻿" + NOTE)
        self.same(NOTE.replace("# Signals: progress with Don\n", "# Signals: progress with Don  \n"))
        self.same(NOTE + "\n\n")
        self.same(NOTE.rstrip("\n"))

    def test_a_tool_relaying_the_front_matter_is_not_an_edit(self):
        # A linter stamps the date; Obsidian's properties editor turns the list into a block,
        # changes the quotes and (here) the order of the keys.
        relaid = ("---\nname: don-signals-progress\ndescription: 'Signals: what Don has read.'\n"
                  "tags:\n  - academic\n  - tutor\n  - progress\ntype: reference\n"
                  "generated_by: denisse-tutor\nupdated: 2026-11-30\n---\n\n" + NOTE.split("---\n\n", 1)[1])
        self.same(relaid)
        self.same(relaid.replace("\n", "\r\n"))
        for key in OURS["front_ignore_keys"]:
            self.same(NOTE.replace("type: reference\n", f"type: reference\n{key}: 2026-11-30T10:00\n"))

    def test_a_real_edit_is_an_edit(self):
        for changed in (NOTE.replace("29 file(s)", "30 file(s)"),
                        NOTE + "\n## My own notes\n\nKeep this.\n",
                        NOTE.replace("type: reference", "type: mine"),
                        NOTE.replace("tags: [academic, tutor, progress]", "tags: [academic, tutor, progress, exam]"),
                        NOTE.replace("generated_by: denisse-tutor\n", "generated_by: denisse-tutor\naliases: [SS]\n")):
            self.assertNotEqual(notes.fingerprint(changed), notes.fingerprint(NOTE), changed)
            self.assertFalse(notes.matches(changed, notes.fingerprint(NOTE)))

    def test_a_fingerprint_from_before_is_still_known(self):
        old = hashlib.sha256(NOTE.encode("utf-8")).hexdigest()  # what the state held before 26 Nov
        self.assertFalse(old.startswith(OURS["scheme"]))
        self.assertTrue(notes.matches(NOTE, old))
        self.assertTrue(notes.matches(NOTE.replace("\n", "\r\n"), old))
        self.assertFalse(notes.matches(NOTE + "his line\n", old))
        self.assertFalse(notes.matches(NOTE, None))


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="denisse-ours-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "Don - Signals progress.md")
        self.copy = notes.copy_path(self.path)
        self.written = {}

    def test_a_tool_touching_the_file_does_not_make_a_copy(self):
        notes.write(self.path, NOTE, self.written)
        self.assertTrue(self.written[self.path].startswith(OURS["scheme"]))
        relaid = NOTE.replace("updated: 2026-11-09", "updated: 2026-11-20") \
                     .replace("tags: [academic, tutor, progress]", "tags:\n  - academic\n  - tutor\n  - progress")
        put(self.path, "﻿" + relaid, newline="\r\n")
        self.assertIn(b"\r\n", raw(self.path))
        path, kept = notes.write(self.path, NEWER, self.written)
        self.assertEqual((path, kept), (self.path, False))
        self.assertFalse(os.path.exists(self.copy))
        self.assertEqual(raw(self.path).decode("utf-8"), NEWER)

    def test_his_edit_still_gets_a_copy_and_stays(self):
        notes.write(self.path, NOTE, self.written)
        his = NOTE + "\n## My own notes\n\nKeep this.\n"
        put(self.path, his)
        path, kept = notes.write(self.path, NEWER, self.written)
        self.assertEqual((path, kept), (self.copy, True))
        self.assertEqual(raw(self.path).decode("utf-8"), his)
        self.assertIn("name: don-signals-progress" + N["copy_name_suffix"] + "\n", raw(self.copy).decode("utf-8"))
        # And the copy is hers: the next version goes over it, not beside it a second time.
        self.assertEqual(notes.write(self.path, NEWER + "more\n", self.written), (self.copy, True))
        put(self.copy, "his too\n")
        with self.assertRaises(FileExistsError):
            notes.write(self.path, NEWER, self.written)

    def test_an_old_fingerprint_is_accepted_and_replaced(self):
        put(self.path, NOTE)
        self.written[self.path] = hashlib.sha256(NOTE.encode("utf-8")).hexdigest()
        self.assertEqual(notes.write(self.path, NEWER, self.written), (self.path, False))
        self.assertEqual(self.written[self.path], notes.fingerprint(NEWER))

    def test_a_file_she_never_wrote_is_his(self):
        put(self.path, NOTE)
        self.assertEqual(notes.write(self.path, NEWER, self.written), (self.copy, True))


class ProgressSavesTests(ProgressFixture):
    """The 26 Nov cause: `python -m tutor progress` rewrote Don's notes and never saved their fingerprints."""

    def copies(self):
        return [f for f in os.listdir(self.paths.don_dir) if N["copy_suffix"] in f]

    def test_progress_twice_then_anything_else_makes_no_copy(self):
        out = self.progress()
        self.assertIn(self.paths.state_file(), out["touched"])
        note = don.progress_path(self.paths, self.ss_module)
        saved = ingest.load_state(self.paths)["written"]
        self.assertTrue(notes.matches(self.read(note), saved[note]))
        from tutor import progress
        progress.run(self.paths, None, today=dt.date(2026, 11, 26), say=self.out)  # another day: other text
        self.assertIn("updated: 2026-11-26", self.read(note))
        state = ingest.load_state(self.paths)  # a later run of something else
        don.refresh(self.paths, state, today=dt.date(2026, 11, 27), say=self.out)
        self.assertEqual(self.copies(), [])
        self.assertIn("updated: 2026-11-27", self.read(note))
        self.assertNotIn("isn't", self.say.getvalue())


class StaleStateTests(DonFixture):
    """A run that loaded its state long ago neither mistakes a newer run's note nor saves over its fingerprint."""

    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.paths.don_dir, "Don - consults.md")
        first = ingest.load_state(self.paths)
        self.assertEqual(don.write_note(self.path, NOTE, first, self.out), self.path)
        ingest.save_state(self.paths, first)

    def test_a_note_written_by_a_newer_run_is_not_his(self):
        long_run = ingest.load_state(self.paths)   # an ingest: loads, then works for an hour
        short_run = ingest.load_state(self.paths)  # a consult meanwhile
        don.write_note(self.path, NEWER, short_run, self.out)
        ingest.save_state(self.paths, short_run)
        self.assertEqual(don.write_note(self.path, NEWER + "later\n", long_run, self.out), self.path)
        self.assertFalse(os.path.exists(notes.copy_path(self.path)))

    def test_an_older_run_does_not_save_over_a_newer_fingerprint(self):
        long_run = ingest.load_state(self.paths)
        short_run = ingest.load_state(self.paths)
        don.write_note(self.path, NEWER, short_run, self.out)
        ingest.save_state(self.paths, short_run)
        other = os.path.join(self.paths.don_dir, "Don - other.md")
        don.write_note(other, NOTE, long_run, self.out)
        ingest.save_state(self.paths, long_run)  # must not put the old fingerprint of consults back
        saved = ingest.load_state(self.paths)["written"]
        self.assertEqual(saved[self.path], notes.fingerprint(NEWER))
        self.assertEqual(saved[other], notes.fingerprint(NOTE))
        self.assertEqual(don.write_note(self.path, NEWER + "next\n", ingest.load_state(self.paths), self.out), self.path)
        self.assertFalse(os.path.exists(notes.copy_path(self.path)))

    def test_his_edit_between_two_runs_is_still_his(self):
        put(self.path, NOTE + "\nMy line.\n")
        state = ingest.load_state(self.paths)
        self.assertEqual(don.write_note(self.path, NEWER, state, self.out), notes.copy_path(self.path))
        self.assertIn("My line.", self.read(self.path))


class FoldTests(DonFixture):
    """A copy left by the old bug goes back into its note; a note with his edits is never touched."""

    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        super().setUp()
        if not shutil.which("git"):
            self.skipTest("git not installed")
        self.path = os.path.join(self.paths.don_dir, "Don - Signals progress.md")
        self.copy = notes.copy_path(self.path)
        self.said = []
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.git("config", "core.autocrlf", "false")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "fixture")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.vault, capture_output=True, text=True, check=True).stdout

    def stale_pair(self):
        """What 26 Nov left: the note as Don wrote and committed it, its fingerprint lost, and so a copy beside it."""
        state = ingest.load_state(self.paths)
        don.write_note(self.path, NOTE, state, self.said.append)
        self.assertTrue(don.commit(self.paths, [self.path], "progress", say=self.said.append))
        state["written"][self.path] = "lost"
        self.assertEqual(don.write_note(self.path, NEWER, state, self.said.append), self.copy)
        self.assertTrue(don.commit(self.paths, [self.copy], "progress", say=self.said.append))
        state["written"][self.copy] = "lost too"  # the run that wrote it never saved either
        ingest.save_state(self.paths, state)
        return ingest.load_state(self.paths)

    def test_an_untouched_pair_is_folded_back_and_the_removal_committed(self):
        state = self.stale_pair()
        self.assertFalse(notes.is_ours(self.path, state["written"]))
        self.assertTrue(don.committed_as_written(self.paths, self.path))
        changed = don.fold_copies(self.paths, state, self.said.append)
        self.assertEqual(changed, [self.path, self.copy])
        self.assertFalse(os.path.exists(self.copy))
        self.assertEqual(self.read(self.path), NEWER)  # the newer text, under the note's own name
        self.assertNotIn(N["copy_name_suffix"] + "\n", self.read(self.path))
        self.assertEqual(state["written"][self.path], notes.fingerprint(NEWER))
        self.assertNotIn(self.copy, state["written"])
        self.assertTrue(any(s.startswith(CFG["say"]["folded"].split("{")[0]) for s in self.said))
        ingest.save_state(self.paths, state)
        self.assertTrue(don.commit(self.paths, changed + [self.paths.state_file()], "progress", say=self.said.append))
        self.assertEqual(self.git("status", "--porcelain", "--", "/".join(CFG["don"]["folder"])).strip(), "")
        # The note is the tutor's again: the next version goes over it.
        self.assertEqual(don.write_note(self.path, NEWER + "next\n", ingest.load_state(self.paths)), self.path)
        self.assertFalse(os.path.exists(self.copy))

    def test_refresh_folds_by_itself(self):
        state = self.stale_pair()
        touched = don.refresh(self.paths, state, modules=[], say=self.said.append)
        self.assertIn(self.copy, touched)
        self.assertFalse(os.path.exists(self.copy))
        self.assertEqual(self.read(self.path), NEWER)

    def test_a_note_with_his_edits_keeps_both_and_says_so_once(self):
        state = self.stale_pair()
        his = NOTE + "\n## My own notes\n\nKeep this.\n"
        put(self.path, his)
        for _ in range(3):
            self.assertEqual(don.fold_copies(self.paths, state, self.said.append), [])
        self.assertEqual(self.read(self.path), his)
        self.assertEqual(self.read(self.copy).replace(N["copy_name_suffix"] + "\n", "\n", 1), NEWER)
        line = CFG["say"]["kept_both"].format(path=self.path, copy=self.copy, which=CFG["say"]["kept_both_note"])
        self.assertEqual(self.said.count(line), 1)

    def test_a_copy_with_his_edits_keeps_both(self):
        state = self.stale_pair()
        put(self.copy, self.read(self.copy) + "\nMy line in the copy.\n")
        self.assertEqual(don.fold_copies(self.paths, state, self.said.append), [])
        self.assertEqual(self.read(self.path), NOTE)
        self.assertIn("My line in the copy.", self.read(self.copy))
        self.assertTrue(any(CFG["say"]["kept_both_copy"] in s for s in self.said))

    def test_without_proof_nothing_is_folded(self):
        state = self.stale_pair()
        with unittest.mock.patch.dict(OURS["git_proof"], {"enabled": False}):
            self.assertEqual(don.fold_copies(self.paths, state, self.said.append), [])
        self.assertTrue(os.path.exists(self.copy))
        self.assertEqual(self.read(self.path), NOTE)
        with unittest.mock.patch.dict(OURS["fold"], {"enabled": False}):
            self.assertEqual(don.fold_copies(self.paths, state, self.said.append), [])
        self.assertTrue(os.path.exists(self.copy))

    def test_a_commit_that_is_not_the_tutors_is_no_proof(self):
        state = ingest.load_state(self.paths)
        put(self.path, NOTE)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "vault backup")  # his own commit: the text may well be his
        self.assertFalse(don.committed_as_written(self.paths, self.path))
        self.assertEqual(don.write_note(self.path, NEWER, state, self.said.append), self.copy)


if __name__ == "__main__":
    unittest.main(verbosity=2)
