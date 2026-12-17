"""scripts/vault_link_audit.py against a throwaway fixture vault, never the real one."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vault_link_audit as vla  # noqa: E402

NOTES = {
    "A.md": "See [[B]] and [[Ghost Note]] and [md](sub/C.md) and [web](https://x.org/y.md).",
    "B.md": "Back to nothing.",
    "sub/C.md": "Example: `[[InCodeSpan]]`\n```\n[[InFence]]\n```\n",
    "Lonely.md": "No links at all.",
    ".obsidian/skip.md": "[[Ignored]]",
}


class LinkAudit(unittest.TestCase):
    def test_strip_code(self):
        out = vla.strip_code("a `[[x]]` b\n```\n[[y]]\n```\nc [[z]]")
        self.assertNotIn("[[x]]", out)
        self.assertNotIn("[[y]]", out)
        self.assertIn("[[z]]", out)

    def test_audit_reports_phantoms_orphans_and_sinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel, body in NOTES.items():
                p = Path(tmp) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body, encoding="utf-8")
            r = subprocess.run([sys.executable, str(HERE / "vault_link_audit.py")],
                               env={**os.environ, "DENISSE_VAULT": tmp},
                               capture_output=True, text=True, encoding="utf-8")
        rc, text = r.returncode, r.stdout
        self.assertEqual(rc, 0)
        self.assertIn("4 notes", text)
        self.assertIn("[[Ghost Note]]", text)
        self.assertNotIn("InCodeSpan", text)
        self.assertNotIn("InFence", text)
        self.assertNotIn("Ignored", text)
        self.assertIn("ORPHANS (1)", text)
        self.assertIn("Lonely.md", text)
        self.assertIn("PHANTOM LINKS (1)", text)


if __name__ == "__main__":
    unittest.main()
