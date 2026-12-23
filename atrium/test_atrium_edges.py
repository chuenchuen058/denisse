"""Offline regression cases for Atrium's file and process boundaries."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from atrium import conf, import_chats, install_live, interact, keats_pull, live, live_probe


class Edges(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_hook_migration_keeps_siblings_and_accepts_windows_bom(self):
        cfg = conf.section("hook")
        path = self.root / cfg["settings_file"]
        path.parent.mkdir(parents=True)
        pending = path.with_name(path.name + ".tmp")
        pending.write_text("other writer", encoding="utf-8")
        other = {"type": "command", "command": "echo other"}
        old = {"type": "command", "command": cfg["legacy_marker"]}
        event = next(iter(cfg["events"]))
        for encoding in ("utf-8", "utf-8-sig"):
            with self.subTest(encoding=encoding):
                group = {"matcher": "custom", "hooks": [old, other]}
                path.write_text(json.dumps({"hooks": {event: [group]}}), encoding=encoding)
                subprocess.run([sys.executable, str(Path(__file__).with_name("install_capture.py"))],
                               env=dict(os.environ, DENISSE_HOME=str(self.root)), capture_output=True, check=True)
                groups = json.loads(path.read_text(encoding="utf-8-sig"))["hooks"][event]
                self.assertIn(dict(group, hooks=[other]), groups)
                self.assertEqual(pending.read_text(encoding="utf-8"), "other writer")

    def test_browser_override_creates_shell_links(self):
        script = install_live.script(browser="browser.exe")
        self.assertNotIn(".url'", script)
        self.assertIn("Atrium.lnk", script)
        self.assertEqual(script.count("WindowStyle"), 1)

    def test_dry_run_cannot_write(self):
        with patch.object(import_chats, "import_chats", return_value=[]) as run:
            with patch("sys.stderr"), self.assertRaises(SystemExit):
                import_chats.main(["--apply", "--dry-run", "--source", "codex", "--vault", str(self.root)])
            run.assert_not_called()

    def test_codex_bad_fields_do_not_lose_the_next_turn(self):
        path = self.root / "session.jsonl"
        events = [{"type": "response_item", "payload": {"type": "message", "role": [], "content": "skip"}},
                  {"type": "event_msg", "payload": {"type": [], "message": "skip"}},
                  {"type": "event_msg", "payload": {"type": "user_message", "message": "keep"}}]
        path.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        self.assertEqual(import_chats.jsonl_chat("codex", path).asks, ["keep"])

    def test_status_negation_and_word_boundaries(self):
        note = self.root / "week.md"
        for value, expected in [("not done", False), ("incomplete", False), ("not ready", False),
                                ("already", None), ("completed", True), ("checked", True)]:
            note.write_text(f"---\nstatus: {value}\n---", encoding="utf-8")
            self.assertIs(live._note_status(note), expected, value)

    def test_bad_history_does_not_hide_valid_runs(self):
        now = dt.datetime.now()
        good = {"end": now.isoformat(), "seconds": 60}
        state = {"tasks": {"t": {"history": [None, dict(good, seconds="bad"), good]}}}
        self.assertEqual(len(live._timeline(state, [], now, {})), 1)

    def test_invalid_duration_does_not_break_drawer(self):
        self.assertEqual(interact._run_values({"seconds": "inf"}, {}, None, interact._i()["drawer"])["took"], "")

    def test_invalid_pull_state_is_unknown(self):
        path = self.root / "state.json"
        path.write_text('{"state":[]}', encoding="utf-8")
        with patch.object(keats_pull, "paths", return_value={"state": path, "log": self.root / "log"}):
            self.assertEqual(keats_pull.status()["state"], "unknown")

    def test_logon_pins_port_and_reports_permission_failure(self):
        from atrium import live_task
        with patch.object(live_task, "_log"), patch.object(live, "serve", side_effect=PermissionError()) as serve:
            self.assertEqual(live_task.main(), 1)
            serve.assert_called_once_with(port=conf.section("live")["port"])

    def test_probe_accepts_absolute_path(self):
        with patch.object(live_probe, "cfg", return_value={"path": "/data", "timeout_s": 1}), \
                patch.object(live_probe.urllib.request, "urlopen") as get:
            live_probe.answering()
            self.assertEqual(get.call_args.args[0], live_probe.url() + "data")


if __name__ == "__main__":
    unittest.main()
