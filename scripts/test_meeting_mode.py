"""Meeting mode: consent gate, notes, config. Nothing is recorded, no model is called.

    .venv\\Scripts\\python.exe scripts\\test_meeting_mode.py
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import meeting_mode  # noqa: E402


class FakeRecorder:
    def __init__(self, audio):
        self.audio, self.events = audio, []

    def start(self):
        self.events.append("start")

    def stop(self):
        self.events.append("stop")
        return self.audio


class MeetingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.audio = os.path.join(self.tmp.name, "a.wav")
        Path(self.audio).write_bytes(b"x")
        self.shown = []
        self.rec = FakeRecorder(self.audio)
        self.clock = lambda: datetime(2026, 12, 16, 14, 30)

    def meeting(self, **kw):
        kw.setdefault("transcriber", lambda p: "Sam will send the slides. We agreed Friday.")
        kw.setdefault("summariser", lambda t, title: {"summary": "Agreed Friday.",
                                                      "action_points": ["Sam: send the slides"]})
        return meeting_mode.Meeting(self.rec, self.shown.append, vault_dir=self.tmp.name,
                                    clock=self.clock, **kw)

    def test_start_without_request_refuses_and_records_nothing(self):
        m = self.meeting()
        with self.assertRaises(meeting_mode.ConsentError):
            m.start()
        self.assertEqual(self.rec.events, [])
        self.assertTrue(self.shown)  # the refusal is visible

    def test_asking_is_not_consent(self):
        m = self.meeting()
        m.request("Standup", ["Sam"])
        with self.assertRaises(meeting_mode.ConsentError):
            m.start()
        self.assertEqual(self.rec.events, [])
        self.assertIn("Sam", self.shown[0])

    def test_decline_and_non_true_answers_record_nothing(self):
        for answer in (False, None, "yes"):
            m = self.meeting()
            m.request("x")
            self.assertFalse(m.confirm(answer))
            with self.assertRaises(meeting_mode.ConsentError):
                m.start()
        self.assertEqual(self.rec.events, [])

    def test_confirm_without_request_refuses(self):
        with self.assertRaises(meeting_mode.ConsentError):
            self.meeting().confirm(True)

    def test_full_flow_writes_note_and_deletes_audio(self):
        m = self.meeting()
        m.request("Project sync", ["Sam", "Ana"])
        self.assertTrue(m.confirm(True))
        banner = m.start()
        self.assertIn("Project sync", banner)
        self.assertEqual(self.shown[-1], banner)
        path = m.stop()
        self.assertEqual(self.rec.events, ["start", "stop"])
        text = path.read_text(encoding="utf-8")
        self.assertIn("- [ ] Sam: send the slides", text)
        self.assertIn("Agreed Friday.", text)
        self.assertIn("We agreed Friday.", text)
        self.assertIn("consent_given:", text)
        self.assertEqual(path.parent.name, "Meetings")
        self.assertFalse(os.path.exists(self.audio))
        with self.assertRaises(meeting_mode.ConsentError):
            m.stop()  # not twice

    def test_consent_does_not_carry_to_a_second_recording(self):
        m = self.meeting()
        m.request("a")
        m.confirm(True)
        m.start()
        m.stop()
        with self.assertRaises(meeting_mode.ConsentError):
            m.start()

    def test_second_note_never_overwrites(self):
        paths = set()
        for _ in range(2):
            Path(self.audio).write_bytes(b"x")
            m = self.meeting()
            m.request("Same")
            m.confirm(True)
            m.start()
            paths.add(m.stop())
        self.assertEqual(len(paths), 2)

    def test_empty_transcript_skips_the_model(self):
        called = []
        m = self.meeting(transcriber=lambda p: "  ",
                         summariser=lambda t, title: called.append(1))
        m.request("Silent")
        m.confirm(True)
        m.start()
        self.assertIn("None noted.", m.stop().read_text(encoding="utf-8"))
        self.assertEqual(called, [])

    def test_keep_audio_config(self):
        cfg = meeting_mode.load_config()
        cfg["recording"]["keep_audio"] = True
        m = self.meeting(cfg=cfg)
        m.request("k")
        m.confirm(True)
        m.start()
        m.stop()
        self.assertTrue(os.path.exists(self.audio))

    def test_title_is_made_filename_safe(self):
        m = self.meeting()
        m.request('a/b:c?"')
        m.confirm(True)
        m.start()
        self.assertEqual(m.stop().parent.name, "Meetings")

    def test_parse_summary_tolerates_prose_and_junk(self):
        p = meeting_mode._parse_summary('Sure!\n{"summary": "S", "action_points": ["a", ""]}')
        self.assertEqual(p, {"summary": "S", "action_points": ["a"]})
        self.assertEqual(meeting_mode._parse_summary("not json")["action_points"], [])


class ConfigTests(unittest.TestCase):
    def test_json_equals_defaults(self):
        def strip(d):
            return {k: strip(v) for k, v in d.items() if not k.startswith("_")} if isinstance(d, dict) else d
        with open(meeting_mode.CONFIG_FILE, encoding="utf-8") as f, \
                open(meeting_mode.DEFAULTS_FILE, encoding="utf-8") as g:
            self.assertEqual(strip(json.load(f)), strip(json.load(g)))

    def test_bad_value_falls_back_with_warning(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.json")
            with open(meeting_mode.DEFAULTS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            data["recording"]["max_minutes"] = "soon"
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f)
            self.assertEqual(meeting_mode.load_config(p)["recording"]["max_minutes"], 120)


if __name__ == "__main__":
    unittest.main()
