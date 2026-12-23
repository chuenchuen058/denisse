"""reply_preferences: add / remove / list, the cap, the prompt block, and a
damaged store that is kept aside instead of being written over.

    .venv\\Scripts\\python.exe scripts\\test_reply_preferences.py
A temp store and a temp config.json; the real memory/ is never touched.
"""
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DENISSE_VAULT", tempfile.mkdtemp(prefix="reply_prefs_vault_"))
os.environ.setdefault("DENISSE_REPLY_PREFERENCES",
                      os.path.join(tempfile.mkdtemp(prefix="reply_prefs_"), "reply_preferences.json"))

import reply_preferences as rp  # noqa: E402
import runtime_config  # noqa: E402
import safe_json  # noqa: E402

logging.getLogger("denisse.safe_json").setLevel(logging.ERROR)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="reply_prefs_case_"))
        self.file = self.dir / "prefs.json"
        self.cfg = self.dir / "config.json"
        self.cfg.write_text("{}", encoding="utf-8")
        for p in (patch.object(rp, "FILE", str(self.file)),
                  patch.dict(os.environ, {"DENISSE_CONFIG": str(self.cfg)})):
            p.start()
            self.addCleanup(p.stop)
        runtime_config.reload()
        self.addCleanup(runtime_config.reload)

    def configure(self, **values):
        self.cfg.write_text(json.dumps({"settings": {"runtime": {"reply_preferences": values}}}), encoding="utf-8")
        runtime_config.reload()

    def texts(self):
        return [p["text"] for p in rp.load()]


class Store(Base):
    def test_add_list_and_prompt_block(self):
        self.assertEqual(rp.prompt_block(), "")
        self.assertEqual(rp.listing(), "No reply preferences saved.")
        self.assertIn("keep it short", rp.add("  keep it   short. "))
        rp.add("say me instead of Chuen")
        self.assertEqual(self.texts(), ["keep it short", "say me instead of Chuen"])
        self.assertTrue(rp.prompt_block().endswith("\n- keep it short\n- say me instead of Chuen"))
        self.assertEqual(rp.listing(), "Reply preferences, oldest first:\n- keep it short\n- say me instead of Chuen")

    def test_empty_and_repeated_are_not_saved(self):
        self.assertIn("empty", rp.add(" . "))
        rp.add("keep it short")
        self.assertTrue(rp.add("Short, keep it!").startswith("Already noted"))
        self.assertEqual(self.texts(), ["keep it short"])

    def test_remove_matches_by_his_words(self):
        rp.add("keep it short")
        rp.add("never read out the file path")
        self.assertIn("No saved preference matches", rp.remove("forget that one about the weather"))
        self.assertEqual(rp.remove("forget the rule about the file path"), "Forgot: never read out the file path")
        self.assertEqual(self.texts(), ["keep it short"])
        rp.remove("short")
        self.assertIn("no saved", rp.remove("short").lower())

    def test_tool_actions(self):
        rp.tool(text="keep it short")
        self.assertIn("keep it short", rp.tool("list"))
        self.assertEqual(rp.tool("Forget", "short"), "Forgot: keep it short")
        rp.tool("anything else", "say me")  # an unknown action adds, as the default does
        self.assertEqual(self.texts(), ["say me"])

    def test_limits_and_words_come_from_config(self):
        self.configure(max_items=2, max_chars=5, actions={"remove": ["bin"], "list": ["recite"]},
                       wording={"removed": "Gone: {text}"})
        for text in ("alpha one", "bravo two", "charlie three"):
            rp.add(text)
        self.assertEqual(self.texts(), ["bravo", "charl"])  # cut to 5 chars, oldest dropped past 2
        self.assertIn("bravo", rp.tool("recite"))
        self.assertEqual(rp.tool("bin", "bravo"), "Gone: bravo")
        rp.tool("remove", "delta")  # no longer a remove word, so it adds
        self.assertEqual(self.texts(), ["charl", "delta"])


class Damage(Base):
    def test_torn_file_is_kept_aside_not_written_over(self):
        rp.add("keep it short")
        rp.add("say me instead of Chuen")
        torn = self.file.read_bytes()[:40]
        self.file.write_bytes(torn)
        self.assertEqual(rp.prompt_block(), "")
        self.assertIn("no file paths", rp.add("no file paths"))
        self.assertEqual(self.texts(), ["no file paths"])
        copies = safe_json.corrupt_copies(str(self.file))
        self.assertEqual(len(copies), 1)
        self.assertEqual(Path(copies[0]).read_bytes(), torn)

    def test_a_store_that_cannot_be_opened_is_not_replaced(self):
        rp.add("keep it short")
        before = self.file.read_bytes()
        with patch.object(safe_json, "read_json", side_effect=PermissionError("locked")):
            self.assertEqual(rp.load(), [])
            self.assertTrue(rp.add("say me").startswith("Error"))
            self.assertTrue(rp.remove("short").startswith("Error"))
        self.assertEqual(self.file.read_bytes(), before)

    def test_failed_save_says_so(self):
        with patch.object(safe_json, "write_json_atomic", side_effect=OSError("disk full")):
            said = rp.add("keep it short")
        self.assertIn("disk full", said)
        self.assertTrue(said.startswith("Error"))
        self.assertEqual(self.texts(), [])

    def test_no_stray_temp_file_after_saves(self):
        rp.add("keep it short")
        rp.remove("short")
        left = sorted(p.name for p in self.dir.iterdir() if p.name.startswith("prefs"))
        self.assertEqual(left, sorted(["prefs.json", os.path.basename(safe_json.lock_path(str(self.file)))]))


if __name__ == "__main__":
    unittest.main()
