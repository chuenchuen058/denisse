"""obsidian_sync.py: the vault mirror is best-effort and never fails a turn.

Everything is pointed at a temp folder before any call; the real vault is
never read or written.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DENISSE_VAULT", tempfile.mkdtemp(prefix="denisse-sync-vault-"))

import obsidian_sync  # noqa: E402


class Mirror(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        vault = self.tmp.name
        self.brain = os.path.join(vault, "Denisse", "Brain")
        self.memory = os.path.join(vault, "Dev", "Memory")
        for name, value in (("VAULT_DIR", vault), ("BRAIN_DIR", self.brain), ("CLAUDE_MEMORY_DIR", self.memory)):
            patcher = patch.object(obsidian_sync, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self, name):
        with open(os.path.join(self.brain, name), encoding="utf-8") as f:
            return f.read()

    def test_conversation_and_facts_are_mirrored(self):
        obsidian_sync.sync_conversation([{"role": "user", "content": "hi"}, {"role": "tool", "content": ""},
                                         {"role": "assistant", "content": "hello"}])
        self.assertEqual(len(json.loads(self.read("conversation.json"))), 3)
        self.assertEqual(self.read("conversation.md"),
                         "# Denisse Conversation\n\n**user:** hi\n\n**assistant:** hello\n")
        obsidian_sync.sync_facts({"city": "London"})
        self.assertIn("- **city:** London", self.read("facts.md"))

    def test_what_cannot_be_mirrored_does_not_raise(self):
        obsidian_sync.sync_conversation([{"role": "user", "content": {1, 2}}])   # not JSON
        obsidian_sync.sync_facts({"when": object()})
        obsidian_sync.sync_conversation(["stray", {"role": "user", "content": "kept"}])
        self.assertIn("**user:** kept", self.read("conversation.md"))

    def test_a_missing_vault_is_a_no_op(self):
        with patch.object(obsidian_sync, "VAULT_DIR", os.path.join(self.tmp.name, "nope")):
            obsidian_sync.sync_conversation([{"role": "user", "content": "hi"}])
            obsidian_sync.sync_facts({"a": 1})
            self.assertEqual(obsidian_sync.read_claude_memory(), "")
        self.assertFalse(os.path.exists(self.brain))

    def test_read_back_strips_frontmatter_whatever_the_line_ends(self):
        os.makedirs(self.memory)
        notes = {"a.md": b"---\nname: a\n---\nunix body\n",
                 "b.md": b"---\r\nname: b\r\n---\r\nwindows body\r\n",
                 "c.md": b"\xef\xbb\xbf---\r\nname: c\r\n---\r\nbom body\r\n",
                 "d.md": b"not utf-8 \xff body\n",
                 "e.txt": b"---\nname: e\n---\nnot a note\n"}
        for name, raw in notes.items():
            with open(os.path.join(self.memory, name), "wb") as f:
                f.write(raw)
        with patch.object(obsidian_sync, "MAX_CLAUDE_CONTEXT_CHARS", 10_000):
            text = obsidian_sync.read_claude_memory()
        for body in ("unix body", "windows body", "bom body", "not utf-8"):
            self.assertIn(body, text)
        self.assertNotIn("name:", text)
        self.assertNotIn("not a note", text)
        with patch.object(obsidian_sync, "MAX_CLAUDE_CONTEXT_CHARS", 12):
            self.assertEqual(len(obsidian_sync.read_claude_memory()), 13)   # 12 + the ellipsis


if __name__ == "__main__":
    unittest.main()
