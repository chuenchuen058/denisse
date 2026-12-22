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


class GitFacts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false"]
        subprocess.run([*git, "init", "-q"], cwd=self.repo, check=True)
        for name in ("alpha.py", "beta.py"):
            (self.repo / name).write_text("x = 1\n", encoding="utf-8")
        subprocess.run([*git, "add", "."], cwd=self.repo, check=True)
        subprocess.run([*git, "commit", "-q", "-m", "first"], cwd=self.repo, check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def dirty_line(self, c):
        return [t for _, t in ch.git_facts(self.repo, c)][-1]

    def test_the_first_changed_file_keeps_its_whole_name(self):
        # " M alpha.py" is the output's first line: stripping the output cut the name to "lpha.py"
        for name in ("alpha.py", "beta.py"):
            (self.repo / name).write_text("x = 2\n", encoding="utf-8")
        c = ch.cfg()
        self.assertEqual(self.dirty_line(c), c["labels"]["dirty"].format(n=2, files="alpha.py, beta.py", more=""))

    def test_a_status_that_cannot_be_read_is_a_failed_check_not_a_file_list(self):
        c = dict(ch.cfg(), git_status_args=["status", "--no-such-flag"])
        facts = ch.git_facts(self.repo, c)
        self.assertEqual([ok for ok, _ in facts], [True, False])
        self.assertNotIn("uncommitted file(s)", facts[-1][1])
        self.assertNotEqual(facts[-1][1], c["labels"]["clean"])


class Sections(unittest.TestCase):
    def test_a_comment_in_a_code_block_is_not_a_heading(self):
        got = ch.sections("## Next step\nRun:\n```bash\n# from the repo root\npytest\n```\nthen push\n## Goal\ng\n")
        self.assertEqual(sorted(got), ["goal", "next step"])
        self.assertIn("# from the repo root", got["next step"])
        self.assertTrue(got["next step"].endswith("then push"))

    def test_a_heading_given_twice_keeps_both_bodies(self):
        got = ch.sections("## Files\n- `a.py`\n## Goal\ng\n## Files\n- `b.py`\n")
        self.assertIn("a.py", got["files"])
        self.assertIn("b.py", got["files"])


class Main(unittest.TestCase):
    def test_a_draft_that_cannot_be_read_exits_2(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = ch.main(["--project", "demo", "--draft", str(Path(d) / "gone.md"), "--cwd", d])
        self.assertEqual(code, 2)  # 1 would say "saved, a check failed"
        self.assertIn("gone.md", out.getvalue())

    def test_a_message_outside_the_console_codepage_still_prints(self):
        import io
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            raw = io.BytesIO()
            console = io.TextIOWrapper(raw, encoding="cp1252")  # a Windows console's default
            with mock.patch.object(ch, "save", return_value=(1, "`gone→.py` NOT FOUND")), \
                    mock.patch("sys.stdout", console):
                draft_file = Path(d) / "draft.md"
                draft_file.write_text(draft(), encoding="utf-8")
                code = ch.main(["--project", "demo", "--draft", str(draft_file), "--cwd", d])
                console.flush()
        self.assertEqual(code, 1)
        self.assertIn("gone→.py", raw.getvalue().decode("utf-8"))
