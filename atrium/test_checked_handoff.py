"""atrium/checked_handoff.py: refuses incomplete drafts, checks files and git, saves and logs."""
import datetime as dt
import subprocess
import tempfile
import unittest
from pathlib import Path

from atrium import checked_handoff as ch
from atrium import handoff

NOW = dt.datetime(2026, 11, 30, 14, 5)


def draft(files="- `app.py`\n", next_step="Run the tests again."):
    c = ch.cfg()
    body = {s: "something" for s in c["required_sections"]}
    body[c["files_section"]] = files
    body[c["next_section"]] = next_step
    return "\n".join(f"## {k}\n{v}\n" for k, v in body.items())


class CheckedHandoff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.vault, self.repo = root / "vault", root / "repo"
        self.vault.mkdir()
        self.repo.mkdir()
        (self.repo / "app.py").write_text("x = 1\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_refuses_missing_section(self):
        code, msg = ch.save("demo", "## Goal\nfix it\n", self.repo, vault=self.vault, now=NOW)
        self.assertEqual(code, 2)
        self.assertFalse((self.vault / ch.cfg()["dir"]).exists())

    def test_saves_checked_note_and_logs(self):
        code, msg = ch.save("demo", draft(), self.repo, vault=self.vault, now=NOW)
        self.assertEqual(code, 0, msg)
        c = ch.cfg()
        note = self.vault / c["dir"] / c["file"].format(date="2026-11-30", project="demo")
        text = note.read_text(encoding="utf-8")
        self.assertIn(c["labels"]["file_ok"].format(path="app.py"), text)
        self.assertIn(c["resume_heading"], text)
        log = handoff.path("2026-11-30", self.vault).read_text(encoding="utf-8")
        self.assertIn(note.stem, log)

    def test_missing_file_fails_check_but_saves(self):
        code, msg = ch.save("demo", draft(files="- `gone.py`\n"), self.repo, vault=self.vault, now=NOW)
        self.assertEqual(code, 1)
        self.assertIn("gone.py", msg)

    def test_second_save_same_day_does_not_overwrite(self):
        ch.save("demo", draft(), self.repo, vault=self.vault, now=NOW)
        ch.save("demo", draft(), self.repo, vault=self.vault, now=NOW)
        self.assertEqual(len(list((self.vault / ch.cfg()["dir"]).glob("*.md"))), 2)

    def test_git_state_recorded(self):
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        code, msg = ch.save("demo", draft(), self.repo, vault=self.vault, now=NOW)
        note = next((self.vault / ch.cfg()["dir"]).glob("*.md")).read_text(encoding="utf-8")
        self.assertIn("app.py", note)
        self.assertNotIn(ch.cfg()["labels"]["no_git"], note)

    def test_failing_test_command_reported(self):
        code, _ = ch.save("demo", draft(), self.repo, test="exit 3", vault=self.vault, now=NOW)
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()


class OnlyLeadingPaths(unittest.TestCase):
    def test_inline_code_after_the_path_is_not_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "a.json").write_text("{}", encoding="utf-8")
            checks = ch.file_checks(draft(files="- `a.json` - new `some_block` block\n"), repo, ch.cfg())
            self.assertEqual([ok for ok, _ in checks], [True])
