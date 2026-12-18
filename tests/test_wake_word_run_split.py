"""wake_word.run() and its helpers, with a fake recogniser (an events queue), a fake TTS
engine and a recording stand-in for _process_command: no microphone, model or audio.

    python tests/test_wake_word_run_split.py
"""
import contextlib
import io
import queue
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import wake_word as ww  # noqa: E402


class FakeSTT:
    def __init__(self, events=(), **_):
        self.events = queue.Queue()
        for e in events:
            self.events.put(e)
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeTTS:
    def __init__(self):
        self.said = []

    def say(self, text):
        self.said.append(text)

    def runAndWait(self):
        pass


def _final(text):
    return ("final", text, [text])


class RunTests(unittest.TestCase):
    def run_with(self, events, match=None, **kwargs):
        """Run run() until the events are consumed. Returns (stt, tts, dispatched, spoken, out)."""
        stt = FakeSTT(events)
        tts = FakeTTS()
        stop = kwargs.pop("stop_event", threading.Event())
        dispatched, spoken = [], []

        class Inline:  # runs the target at start() so dispatches are recorded in order
            def __init__(self, target, args, daemon):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        original_get = stt.events.get

        def get(timeout=None):
            try:
                return original_get(timeout=0)
            except queue.Empty:
                stop.set()  # events used up: end the loop
                raise

        stt.events.get = get
        patches = [
            mock.patch.object(ww.conversation, "get_brain", return_value="brain"),
            mock.patch.object(ww.stt_vosk, "StreamingSTT", return_value=stt),
            mock.patch.object(ww.pyttsx3, "init", return_value=tts),
            mock.patch.object(ww.voice_mode, "_select_voice"),
            mock.patch.object(ww.voice_mode, "speak", side_effect=lambda e, t: spoken.append(t)),
            mock.patch.object(ww, "_process_command", side_effect=lambda *a: dispatched.append(a[:2])),
            mock.patch.object(ww, "_offer_answer", return_value=False),
            mock.patch.object(ww.threading, "Thread", Inline),
            mock.patch.object(ww, "interrupt"),
        ]
        if match:
            patches.append(mock.patch.object(ww, "_match_wake_word", side_effect=match))
        out = io.StringIO()
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
            for p in patches:
                stack.enter_context(p)
            ww.run(stop_event=stop, **kwargs)
        return stt, tts, dispatched, spoken, out.getvalue()

    def test_matched_command_reaches_the_trigger_path(self):
        heard = []
        stt, _, dispatched, _, out = self.run_with(
            [("partial", "hey", []), _final("denisse what time is it")],
            match=lambda alts, trust_fallback=False: "what time is it", on_heard=heard.append)
        self.assertEqual([d[0] for d in dispatched], ["what time is it"])
        self.assertEqual(heard, ["hey", "denisse what time is it"])  # partial and final both surfaced
        self.assertTrue(stt.started and stt.stopped)
        self.assertIn("(heard: 'denisse what time is it')", out)

    def test_unaddressed_speech_is_discarded(self):
        _, _, dispatched, _, _ = self.run_with([_final("just chatting")], match=lambda *a, **k: None)
        self.assertEqual(dispatched, [])

    def test_bare_name_acknowledges_then_takes_next_utterance(self):
        answers = iter([""])  # the first final is just her name; the second is never matched
        _, tts, dispatched, _, _ = self.run_with(
            [_final("denisse"), _final("open the pod bay doors")],
            match=lambda *a, **k: next(answers))
        self.assertEqual(tts.said, [ww.WAKE_ACK])
        self.assertEqual([d[0] for d in dispatched], ["open the pod bay doors"])
        self.assertIsInstance(dispatched[0][1], int)  # carries the generation

    def test_exit_speaks_sets_stop_and_ends(self):
        with mock.patch.object(ww, "route_command", return_value=("exit", None)):
            stop2 = threading.Event()
            _, _, dispatched, spoken, _ = self.run_with(
                [_final("x"), _final("y")], match=lambda *a, **k: "bye", stop_event=stop2)
        self.assertTrue(stop2.is_set())
        self.assertEqual(len(spoken), 1)
        self.assertEqual(dispatched, [])

    def test_mode_command_calls_back_and_does_not_dispatch(self):
        modes = []
        with mock.patch.object(ww, "route_command", return_value=("mode", "offline")):
            _, _, dispatched, spoken, _ = self.run_with(
                [_final("x")], match=lambda *a, **k: "offline mode", on_mode_command=modes.append)
        self.assertEqual(modes, ["offline"])
        self.assertEqual(len(spoken), 1)
        self.assertEqual(dispatched, [])

    def test_stop_request_interrupts_without_dispatch(self):
        with mock.patch("speech_control.is_stop_request", return_value=True):
            _, _, dispatched, _, _ = self.run_with([_final("shush")], match=lambda *a, **k: "never")
        self.assertEqual(dispatched, [])

    def test_brain_or_stt_unavailable_returns_quietly(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                mock.patch.object(ww.conversation, "get_brain", side_effect=RuntimeError("no brain")):
            ww.run()
        self.assertIn("brain unavailable", out.getvalue())
        with contextlib.redirect_stdout(out), \
                mock.patch.object(ww.conversation, "get_brain", return_value="b"), \
                mock.patch.object(ww.stt_vosk, "StreamingSTT", side_effect=ww.stt_vosk.ModelUnavailable("no model")):
            ww.run()
        self.assertIn("no model", out.getvalue())


class ListenStateTests(unittest.TestCase):
    def test_followup_expires_and_cancels(self):
        s = ww._ListenState()
        s.start_followup(7)
        self.assertTrue(s.awaiting_followup and s.pending_gen == 7)
        with mock.patch.object(ww.time, "time", return_value=s.followup_deadline + 1):
            self.assertTrue(s.followup_expired())
        s.cancel_followup()
        self.assertFalse(s.awaiting_followup or s.followup_expired())
        self.assertIsNone(s.pending_gen)

    def test_wake_spotter_trust_is_consumed_and_expires(self):
        s = ww._ListenState()
        self.assertFalse(s.trust_wake_spotter())
        s.wake_detected_at = 100.0
        with mock.patch.object(ww.time, "time", return_value=100.0):
            self.assertTrue(s.trust_wake_spotter())
        self.assertIsNone(s.wake_detected_at)
        s.wake_detected_at = 100.0
        with mock.patch.object(ww.time, "time", return_value=100.0 + ww._CFG["wake_detected_window_s"] + 1):
            self.assertFalse(s.trust_wake_spotter())


if __name__ == "__main__":
    unittest.main()
