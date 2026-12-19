"""docs/unverified-manual-steps.md has no stale or orphaned rows.

Every table row cites a report slug. A row is stale if that report is missing
from the Orchestra archive, is no longer a PARTIAL report, or has no dated
status (`open, checked YYYY-MM-DD` / `done YYYY-MM-DD`).

The archive lives in the main checkout's untracked `.review/archive/`, so a
worktree or CI checkout may not have it: the real-doc check then skips with a
reason. Set UNVERIFIED_STEPS_ARCHIVE to point at one. The checker itself is
exercised against temp fixtures either way.

    python tests/test_unverified_manual_steps.py
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "unverified-manual-steps.md"
ARCHIVE_ENV = "UNVERIFIED_STEPS_ARCHIVE"
ROW = re.compile(r"^\|\s*(?:~~)?`([^`]+)`(?:~~)?\s*\|\s*([^|]*?)\s*\|")
DATED = re.compile(r"^(open, checked|done) \d{4}-\d{2}-\d{2}\b")


def find_archive():
    env = os.environ.get(ARCHIVE_ENV)
    candidates = [Path(env)] if env else []
    candidates.append(ROOT / ".review" / "archive")
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=ROOT, capture_output=True, text=True, timeout=30).stdout.strip()
        if common:
            candidates.append(Path(common).parent / ".review" / "archive")
    except (OSError, subprocess.SubprocessError):
        pass
    return next((c for c in candidates if c.is_dir()), None)


def rows(text):
    return [m.groups() for m in map(ROW.match, text.splitlines()) if m]


def problems(text, archive):
    """Every way a row is stale; empty list = none."""
    found = []
    entries = rows(text)
    if not entries:
        found.append("no rows found in the table")
    for slug, status in entries:
        if not DATED.match(status):
            found.append(f"{slug}: status {status!r} is not a dated open/done status")
        reports = list(archive.rglob(f"{slug}.report.md"))
        if not reports:
            found.append(f"{slug}: no report in the archive")
        elif not reports[0].read_text(encoding="utf-8", errors="replace").startswith("RESULT: PARTIAL"):
            found.append(f"{slug}: report is not PARTIAL, so it has no unverified step")
    return found


class FixtureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name)
        (self.archive / "closed").mkdir()

    def report(self, slug, first="RESULT: PARTIAL"):
        (self.archive / "closed" / f"{slug}.report.md").write_text(first + "\n", encoding="utf-8")

    def doc(self, slug, status="open, checked 2026-12-19"):
        return f"| Report slug | Status |\n|---|---|\n| `{slug}` | {status} | do it |\n"

    def test_good_row_passes(self):
        self.report("a")
        self.assertEqual(problems(self.doc("a"), self.archive), [])

    def test_struck_done_row_passes(self):
        self.report("a")
        self.assertEqual(problems(self.doc("a", "done 2026-12-19").replace("`a`", "~~`a`~~"), self.archive), [])

    def test_missing_report_fails(self):
        self.assertTrue(any("no report" in p for p in problems(self.doc("gone"), self.archive)))

    def test_report_no_longer_partial_fails(self):
        self.report("a", "RESULT: PASS")
        self.assertTrue(any("not PARTIAL" in p for p in problems(self.doc("a"), self.archive)))

    def test_undated_status_fails(self):
        self.report("a")
        self.assertTrue(problems(self.doc("a", "open"), self.archive))

    def test_empty_table_fails(self):
        self.assertTrue(problems("nothing here\n", self.archive))


class RealDocTests(unittest.TestCase):
    def test_no_stale_entries(self):
        archive = find_archive()
        if archive is None:
            self.skipTest(f"no Orchestra archive here (set {ARCHIVE_ENV})")
        self.assertEqual(problems(DOC.read_text(encoding="utf-8"), archive), [])

    def test_readme_links_the_doc(self):
        self.assertTrue(DOC.is_file())
        self.assertIn("docs/unverified-manual-steps.md", (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
