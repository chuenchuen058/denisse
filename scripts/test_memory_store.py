"""memory_store.py: the stored history's size cap and clearing. A temp folder
stands in for memory/, and nothing is synced to a vault.

    .venv\\Scripts\\python.exe scripts\\test_memory_store.py
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import memory_store  # noqa: E402
import runtime_config  # noqa: E402


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("MEMORY_DIR", self.tmp.name),
                            ("MEMORY_FILE", os.path.join(self.tmp.name, "conversation.json"))):
            p = mock.patch.object(memory_store, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(memory_store.obsidian_sync, "sync_conversation")
        self.synced = p.start()
        self.addCleanup(p.stop)

    def cap(self, n):
        section = {**runtime_config.get("conversation"), "max_stored_messages": n}
        p = mock.patch.object(runtime_config, "get", lambda name: section)
        p.start()
        self.addCleanup(p.stop)

    def test_the_cap_is_the_configured_value(self):
        self.assertEqual(memory_store.max_stored_messages(),
                         runtime_config.defaults()["conversation"]["max_stored_messages"])
        self.assertFalse(hasattr(memory_store, "MAX_STORED_MESSAGES"))  # one source: the config

    def test_save_keeps_the_newest_up_to_the_cap(self):
        self.cap(3)
        memory_store.save_history([{"role": "user", "content": str(i)} for i in range(5)])
        self.assertEqual([m["content"] for m in memory_store.load_history()], ["2", "3", "4"])
        self.synced.assert_called_once()

    def test_a_cut_never_starts_on_a_tool_result(self):
        self.cap(3)
        memory_store.save_history([{"role": "user", "content": "q"},
                                   {"role": "assistant", "content": "", "tool_calls": []},
                                   {"role": "tool", "content": "r1"}, {"role": "tool", "content": "r2"},
                                   {"role": "assistant", "content": "a"}])
        self.assertEqual(memory_store.load_history(), [{"role": "assistant", "content": "a"}])

    def test_clear_removes_the_file_and_is_fine_when_it_is_gone(self):
        memory_store.save_history([{"role": "user", "content": "x"}])
        memory_store.clear_history()
        self.assertFalse(os.path.exists(memory_store.MEMORY_FILE))
        memory_store.clear_history()
        # Another process removed it between a check and the remove.
        with mock.patch.object(os.path, "exists", return_value=True):
            memory_store.clear_history()
        self.assertEqual(memory_store.load_history(), [])


if __name__ == "__main__":
    unittest.main()
