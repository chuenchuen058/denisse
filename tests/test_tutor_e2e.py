"""`python -m tutor ingest` and `cards` end to end on a copy of the fixture vault
(tests/fixtures/tutor_vault, with its old private state in tests/fixtures/tutor_vault_state).

Only the model engines, AnkiConnect and the vault's git commit are faked; the
migration, the ingest, the card generation and check, the Anki sync, the Don notes
and the sidecars are the real code. The fixtures are copied into a temp folder first,
so the checked-in tree is never written and no real-vault path is touched.

    python tests/test_tutor_e2e.py
"""
import contextlib
import io
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import vault_git  # noqa: E402,F401  (patched below)
from tutor import __main__ as cli, anki, conf, don  # noqa: E402
from tutor.test_don import (FakeAnki, Server, fake_cards, fake_check, passing_checks,  # noqa: E402
                            refuse_real_engines)
from tutor.test_tutor import fake_model  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
MODULE_WORD = "signals"
STAMPED = "data/ingest.json"  # carries a "seen" timestamp, rewritten on every run


class EndToEnd(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="denisse-tutor-e2e-")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.vault, self.state = os.path.join(tmp, "vault"), os.path.join(tmp, "state")
        shutil.copytree(FIXTURES / "tutor_vault", self.vault)
        shutil.copytree(FIXTURES / "tutor_vault_state", self.state)
        os.makedirs(os.path.join(self.vault, ".git"))  # the repo marker; the commit itself is faked below
        self.paths = conf.Paths(vault=self.vault, state=self.state)
        self.commits, self.committed = [], {}
        self.fake_anki = FakeAnki()
        server = Server(self.fake_anki)
        self.addCleanup(server.close)
        self.client = anki.Connect(url=server.url, timeout=5)
        self.ingest_log, self.card_log = [], []
        refuse_real_engines(self)
        switch = conf.CONFIG["cards"]["anki_kinds"]
        self.addCleanup(switch.__setitem__, "formula_only", switch["formula_only"])
        switch["formula_only"] = False
        for patcher in (
                mock.patch.object(conf, "paths", side_effect=AssertionError("real paths forbidden")),
                mock.patch("tutor.anki.Connect", side_effect=AssertionError("real Anki forbidden")),
                mock.patch.object(don, "_git", return_value=None),
                mock.patch("vault_git.commit_owned", side_effect=self.fake_commit),
                mock.patch.multiple("learner.core", STORE=pathlib.Path(self.vault, "Dev", "learner", "model.json"),
                                    NOTE=pathlib.Path(self.vault, "Atlas", "Concepts", "Learning", "Learner-Model.md"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_commit(self, vault, rels, message):
        """vault_git.commit_owned without git: a commit only when a file's bytes differ from the
        last one committed (what git does with an unchanged file), otherwise None."""
        now = {r: (pathlib.Path(vault, r).read_bytes() if pathlib.Path(vault, r).exists() else None) for r in rels}
        changed = sorted(r for r in rels if self.committed.get(r, "unset") != now[r])
        self.committed.update(now)
        if not changed:
            return None
        self.commits.append((message, changed))
        return "f" * 40

    def tree(self):
        return {p.relative_to(self.vault).as_posix(): p.read_bytes()  # "/" keys, so STAMPED matches on Windows
                for p in pathlib.Path(self.vault).rglob("*") if p.is_file() and ".git" not in p.parts}

    def run_cmd(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main([*argv, "--vault", self.vault, "--state", self.state],
                          anki_client=self.client, learner_core=None,
                          calls={engine: self.calls(*argv) for engine in conf.CONFIG["cards"]["engines"]},
                          checks=passing_checks())
        return rc, out.getvalue()

    def calls(self, cmd, *_):
        return fake_model(self.ingest_log) if cmd == "ingest" else fake_cards(self.card_log)

    def ingest(self):
        return self.run_cmd("ingest")

    def cards(self):
        return self.run_cmd("cards", MODULE_WORD)

    def test_ingest_migrates_writes_the_notes_and_commits_once_per_job(self):
        rc, said = self.ingest()
        self.assertEqual(rc, 0, said)
        sidecar = self.paths.data("legacy_probe.json")  # migrated from the old state folder
        self.assertTrue(os.path.isfile(sidecar))
        self.assertTrue(os.path.isfile(os.path.join(self.state, "legacy_probe.json")))  # the old copy stays
        note = pathlib.Path(self.vault, "Atlas", "Academic", "SEM 1 Modules", "5CCYB020 Signals and Systems",
                            "Week 4", "Signals and Systems Week 4 tutor.md")
        self.assertTrue(note.is_file(), said)
        self.assertIn("## Learning outcomes", note.read_text(encoding="utf-8"))
        self.assertEqual(len(self.ingest_log), 1)  # one lecture, one model call
        self.assertTrue(os.path.isfile(self.paths.topics_file("signals-and-systems")))
        messages = [m for m, _ in self.commits]
        self.assertEqual(len(messages), 2, messages)  # the migration, then the ingest: one commit each
        self.assertIn(os.path.relpath(sidecar, self.vault).replace(os.sep, "/"), self.commits[0][1])
        self.assertTrue(all(not r.startswith(("..", "/")) and not os.path.isabs(r)
                            for _, rels in self.commits for r in rels))  # every commit names vault paths only

    def test_ingest_twice_changes_nothing_the_second_time(self):
        self.ingest()
        before, commits = self.tree(), len(self.commits)
        calls = len(self.ingest_log)
        rc, said = self.ingest()
        self.assertEqual(rc, 0, said)
        self.assertEqual(len(self.ingest_log), calls)  # nothing read by the model again
        # nothing to commit, but the clock: ingest.json's per-file "seen" stamp (whole seconds) is rewritten
        # every run, so a run that crosses a second boundary may commit that one sidecar -- and only that
        self.assertEqual([f for _, fs in self.commits[commits:] for f in fs if not f.endswith(STAMPED)], [])
        self.assertEqual(self.tree().keys(), before.keys())
        after = self.tree()
        changed = [k for k in before if after[k] != before[k]]
        self.assertEqual([k for k in changed if "Handoff" not in k and not k.endswith(STAMPED)], [])

    def test_cards_make_checked_cards_sync_them_and_commit_exactly_once(self):
        self.ingest()
        before = len(self.commits)
        rc, said = self.cards()
        self.assertEqual(rc, 0, said)
        module = next(m for m in conf.modules(self.paths) if m.code == "5CCYB020")
        cards_note = pathlib.Path(don.cards_path(self.paths, module))
        self.assertTrue(cards_note.is_file(), said)
        self.assertTrue(self.card_log, "the writer was asked")
        self.assertGreater(len(self.fake_anki.notes), 0, "checked cards reached the (fake) Anki")
        self.assertIn(f"{len(self.fake_anki.notes)} checked card(s)", said)  # the count the job reports
        self.assertEqual(len(self.commits), before + 1, [m for m, _ in self.commits])  # one job, one commit
        rels = self.commits[-1][1]
        self.assertIn(os.path.relpath(cards_note, self.vault).replace(os.sep, "/"), rels)
        self.assertTrue(all(not r.startswith(("..", "/")) for r in rels))

    def test_cards_twice_changes_nothing_the_second_time(self):
        self.ingest()
        self.cards()
        before, commits, notes = self.tree(), len(self.commits), len(self.fake_anki.notes)
        written = len(self.card_log)
        rc, said = self.cards()
        self.assertEqual(rc, 0, said)
        self.assertEqual(len(self.card_log), written)  # the unchanged note is not asked again
        self.assertEqual(len(self.fake_anki.notes), notes)  # no duplicates in Anki
        after = self.tree()
        self.assertEqual(sorted(after), sorted(before))
        self.assertEqual([k for k in before if after[k] != before[k] and "Handoff" not in k], [])
        self.assertEqual(len(self.commits), commits)  # nothing new to commit

    def test_nothing_outside_the_temp_copy_is_written(self):
        before = {str(p): p.read_bytes() for p in FIXTURES.rglob("*") if p.is_file()}
        self.ingest()
        self.cards()
        after = {str(p): p.read_bytes() for p in FIXTURES.rglob("*") if p.is_file()}
        self.assertEqual(after, before)

    def test_the_old_state_folder_is_only_read_never_written(self):
        def snap():
            return {str(p.relative_to(self.state)): p.read_bytes()
                    for p in pathlib.Path(self.state).rglob("*") if p.is_file()}
        before = snap()
        self.ingest()
        self.cards()
        self.assertEqual(snap(), before)


if __name__ == "__main__":
    unittest.main()
