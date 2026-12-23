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
        kw.setdefault("summariser", lambda t, title: {
            "description": "Planning the launch.", "summary": "Agreed Friday.",
            "decisions": ["Launch on Friday"],
            "actions": [{"task": "send the slides", "owner": "Sam", "due": "Thursday"},
                        {"task": "book the room", "owner": "", "due": ""}]})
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
        self.assertEqual(path.name, "2026-12-16 Project sync.md")
        self.assertEqual(path.parent, Path(self.tmp.name, "Calendar", "Meetings"))
        self.assertIn("- [ ] send the slides (owner: Sam; due: Thursday)", text)
        self.assertIn("- [ ] book the room (owner: unassigned; due: no date set)", text)
        self.assertIn("- Launch on Friday", text)
        self.assertIn("Agreed Friday.", text)
        self.assertNotIn("We agreed Friday.", text)  # the transcript is its own note
        self.assertIn("[[2026-12-16 Project sync transcript]]", text)
        tpath = Path(self.tmp.name, "Calendar", "Meetings", "Transcripts",
                     "2026-12-16 Project sync transcript.md")
        ttext = tpath.read_text(encoding="utf-8")
        self.assertIn("We agreed Friday.", ttext)
        self.assertIn("consent_given:", ttext)
        self.assertIn("[[2026-12-16 Project sync]]", ttext)
        self.assertFalse(os.path.exists(self.audio))
        with self.assertRaises(meeting_mode.ConsentError):
            m.stop()  # not twice

    def test_the_limit_timer_and_a_manual_stop_save_once(self):
        """Both can call stop(). The check and the state change used to be
        apart, with the timer cancelled in between: a second stop arriving
        there recorded, transcribed and wrote the note again."""
        m = self.meeting()
        m.request("Race")
        m.confirm(True)
        m.start()
        m._timer.cancel()
        second = []

        class OtherStopArrives:
            def cancel(_self):
                try:
                    m.stop()
                except meeting_mode.ConsentError as e:
                    second.append(e)

        m._timer = OtherStopArrives()
        m.stop()
        self.assertEqual(self.rec.events, ["start", "stop"])
        self.assertEqual(len(second), 1)
        self.assertEqual(len(list(Path(self.tmp.name, "Calendar", "Meetings").glob("*.md"))), 1)

    def test_auto_stop_after_a_manual_stop_is_quiet(self):
        m = self.meeting()
        m.request("Done")
        m.confirm(True)
        m.start()
        m.stop()
        m._auto_stop()  # the timer firing late: nothing raised into its thread
        self.assertEqual(self.rec.events, ["start", "stop"])

    def test_failed_transcription_keeps_the_audio(self):
        def broken(path):
            raise RuntimeError("whisper is not loaded")
        m = self.meeting(transcriber=broken)
        m.request("Lost")
        m.confirm(True)
        m.start()
        with self.assertRaises(RuntimeError):
            m.stop()
        self.assertTrue(os.path.exists(self.audio))  # the only copy of the meeting

    def test_failed_summary_still_saves_the_transcript(self):
        def broken(transcript, title):
            raise TimeoutError("the model did not answer")
        m = self.meeting(summariser=broken)
        m.request("Kept")
        m.confirm(True)
        m.start()
        with self.assertLogs("denisse.meeting_mode", level="ERROR"):
            path = m.stop()
        text = path.read_text(encoding="utf-8")
        self.assertIn("Nothing was said that could be summarised.", text)
        self.assertIn("[[2026-12-16 Kept transcript]]", text)
        tpath = Path(self.tmp.name, "Calendar", "Meetings", "Transcripts", "2026-12-16 Kept transcript.md")
        self.assertIn("We agreed Friday.", tpath.read_text(encoding="utf-8"))
        self.assertFalse(os.path.exists(self.audio))  # transcribed, so no longer needed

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
        path = m.stop()
        text = path.read_text(encoding="utf-8")
        self.assertIn("None noted.", text)
        self.assertIn("Nothing was transcribed.", text)
        self.assertFalse(path.parent.joinpath("Transcripts").exists())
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
        path = m.stop()
        self.assertEqual(path.parent.name, "Meetings")
        self.assertEqual(path.name, "2026-12-16 abc.md")

    def test_frontmatter_has_the_decided_fields(self):
        m = self.meeting(summariser=lambda t, title: {"summary": "S"})
        m.request("Sync", ["Sam", "Ana"])
        m.confirm(True)
        m.start()
        text = m.stop().read_text(encoding="utf-8")
        head = text.split("---")[1]
        fields = dict(line.split(": ", 1) for line in head.strip().splitlines())
        self.assertEqual(set(fields), {"name", "description", "date", "updated", "people", "tags"})
        self.assertEqual(json.loads(fields["name"]), "2026-12-16 Sync")
        self.assertEqual(json.loads(fields["date"]), "2026-12-16")
        self.assertEqual(json.loads(fields["people"]), ["Sam", "Ana"])
        self.assertEqual(json.loads(fields["tags"]), ["meeting"])
        self.assertIn("Sync", json.loads(fields["description"]))  # the fallback: the model gave none
        order = [text.index(f"## {h}") for h in ("Summary", "Decisions", "Actions", "Transcript")]
        self.assertEqual(order, sorted(order))

    def test_format_comes_from_config(self):
        cfg = meeting_mode.load_config()
        cfg["notes"]["folder"] = "Elsewhere"
        cfg["notes"]["heading_decisions"] = "Agreed"
        m = self.meeting(cfg=cfg)
        m.request("c")
        m.confirm(True)
        m.start()
        path = m.stop()
        self.assertEqual(path.parent.name, "Elsewhere")
        self.assertIn("## Agreed", path.read_text(encoding="utf-8"))

    def test_parse_summary_tolerates_prose_and_junk(self):
        p = meeting_mode._parse_summary(
            'Sure!\n{"summary": "S", "decisions": ["d", ""], '
            '"actions": ["a", "", {"task": "t", "owner": "Sam"}, {"owner": "x"}]}')
        self.assertEqual(p, {"description": "", "summary": "S", "decisions": ["d"],
                             "actions": [{"task": "a", "owner": "", "due": ""},
                                         {"task": "t", "owner": "Sam", "due": ""}]})
        junk = meeting_mode._parse_summary("not json")
        self.assertEqual((junk["summary"], junk["actions"], junk["decisions"]), ("not json", [], []))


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
