"""Offline checks for scripts/qualify_attachments.py. The script runs at import,
so each case builds a throwaway vault (DENISSE_VAULT) and runs it as a
subprocess: dry run changes nothing, --write qualifies unique basenames, leaves
ambiguous ones, keeps aliases, and skips Vault Health.md.

    python tests/test_qualify_attachments.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "qualify_attachments.py"


class Qualify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name)

    def put(self, rel, text="x"):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        return p

    def run_script(self, *args):
        env = {**os.environ, "DENISSE_VAULT": str(self.vault), "PYTHONIOENCODING": "utf-8"}
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                           text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_unique_link_is_qualified_with_alias_kept(self):
        self.put("Files/Sub/Math Review.pdf")
        note = self.put("n.md", "see [[Math Review.pdf|Math review]]\n")
        out = self.run_script("--write")
        self.assertEqual(note.read_text(encoding="utf-8"),
                         "see [[Files/Sub/Math Review.pdf|Math review]]\n")
        self.assertIn("wrote 1 notes, 1 links, 0 skipped", out)

    def test_dry_run_does_not_write(self):
        self.put("Files/a.pdf")
        original = "[[a.pdf]]\n"
        note = self.put("n.md", original)
        out = self.run_script()
        self.assertEqual(note.read_text(encoding="utf-8"), original)
        self.assertIn("would fix", out)
        self.assertIn("dry run: 1 notes, 1 links, 0 skipped", out)
        self.assertIn("--write", out)

    def test_ambiguous_basename_is_skipped(self):
        self.put("A/dup.pdf")
        self.put("B/dup.pdf")
        original = "[[dup.pdf]]\n"
        note = self.put("n.md", original)
        out = self.run_script("--write")
        self.assertEqual(note.read_text(encoding="utf-8"), original)
        self.assertIn("SKIP", out)
        self.assertIn("2 matches", out)
        self.assertIn("1 skipped", out)

    def test_missing_target_is_skipped(self):
        original = "[[ghost.pdf]]\n"
        note = self.put("n.md", original)
        out = self.run_script("--write")
        self.assertEqual(note.read_text(encoding="utf-8"), original)
        self.assertIn("0 matches", out)

    def test_already_qualified_and_non_attachment_links_untouched(self):
        self.put("Files/a.pdf")
        original = "[[Files/a.pdf]] and [[Some Note]] and [[Some Note|alias]]\n"
        note = self.put("n.md", original)
        out = self.run_script("--write")
        self.assertEqual(note.read_text(encoding="utf-8"), original)
        self.assertIn("wrote 0 notes, 0 links, 0 skipped", out)

    def test_vault_health_note_and_hidden_dirs_ignored(self):
        self.put("Files/a.pdf")
        health = self.put("Vault Health.md", "[[a.pdf]]\n")
        hidden = self.put(".obsidian/x.md", "[[a.pdf]]\n")
        self.run_script("--write")
        self.assertEqual(health.read_text(encoding="utf-8"), "[[a.pdf]]\n")
        self.assertEqual(hidden.read_text(encoding="utf-8"), "[[a.pdf]]\n")

    def test_name_that_prefixes_another_is_replaced_correctly(self):
        self.put("F/a.pdf")
        self.put("G/a.pdf.png")  # basename that begins with another link's name
        note = self.put("n.md", "[[a.pdf|x]] [[a.pdf.png]]\n")
        self.run_script("--write")
        text = note.read_text(encoding="utf-8")
        self.assertIn("[[F/a.pdf|x]]", text)
        self.assertIn("[[G/a.pdf.png]]", text)


if __name__ == "__main__":
    unittest.main()
