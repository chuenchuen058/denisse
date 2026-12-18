"""scripts/fix_hex_tags.py rewrites notes, so it is only ever run here against a throwaway
vault (DENISSE_VAULT -> temp dir), as a subprocess, because it works at import time.

    python tests/test_fix_hex_tags.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "fix_hex_tags.py"


class FixHexTagsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.vault = Path(self._tmp.name)

    def note(self, rel, text):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
        return p

    def run_script(self, *args):
        env = dict(os.environ, DENISSE_VAULT=str(self.vault), PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, cwd=self.vault,
                              capture_output=True, text=True, encoding="utf-8", timeout=60)

    def test_empty_vault_reports_nothing(self):
        r = self.run_script("--write")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("0 bare hex colours in 0 notes", r.stdout)

    def test_dry_run_does_not_modify(self):
        p = self.note("a.md", "colour #a855f7 here\n")
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would fix", r.stdout)
        self.assertIn("re-run with --write", r.stdout)
        self.assertEqual(p.read_text(encoding="utf-8"), "colour #a855f7 here\n")

    def test_write_wraps_bare_hex_in_backticks(self):
        p = self.note("sub/a.md", "a #a855f7 and #4C1D95, end\n")
        r = self.run_script("--write")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(p.read_text(encoding="utf-8"), "a `#a855f7` and `#4C1D95`, end\n")
        self.assertIn("2 bare hex colours in 1 notes", r.stdout)

    def test_already_code_spans_and_fences_are_left_alone(self):
        text = "inline `#a855f7` ok\n```\n#ff6b70\n```\n~~~\n#7fb3ff\n~~~\n"
        p = self.note("a.md", text)
        self.run_script("--write")
        self.assertEqual(p.read_text(encoding="utf-8"), text)

    def test_non_hex_lookalikes_are_not_touched(self):
        text = "#tag #12345 #1234567 word#a855f7 ##a855f7 #gggggg\n"
        p = self.note("a.md", text)
        r = self.run_script("--write")
        self.assertEqual(p.read_text(encoding="utf-8"), text)
        self.assertIn("0 bare hex colours", r.stdout)

    def test_only_markdown_and_skipped_dirs_are_visited(self):
        txt = self.note("a.txt", "#a855f7\n")
        obs = self.note(".obsidian/b.md", "#a855f7\n")
        git = self.note(".git/c.md", "#a855f7\n")
        self.run_script("--write")
        for p in (txt, obs, git):
            self.assertEqual(p.read_text(encoding="utf-8"), "#a855f7\n")

    def test_mixed_note_fixes_only_bare_ones_and_strips_bom(self):
        p = self.note("a.md", "﻿`#a855f7` then #ff6b70\n")
        self.run_script("--write")
        self.assertEqual(p.read_text(encoding="utf-8"), "`#a855f7` then `#ff6b70`\n")

    def test_non_utf8_note_fails_without_rewriting_it(self):
        p = self.vault / "bad.md"
        p.write_bytes(b"#a855f7 \xff\xfe\n")
        before = p.read_bytes()
        r = self.run_script("--write")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(p.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
