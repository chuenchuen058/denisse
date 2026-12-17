"""Table-driven checks for wake_word.route_command, the pure routing of a
command heard after her name. No microphone, model, audio or thread: the
phrases come from voice.json (mode_phrases, exit_phrases, stop_request) and
study_mode's patterns, so the table below uses literal examples of them.

    python test_wake_word.py
"""
import inspect
import unittest

import wake_word as ww

# (command, is_offline, study_active) -> (action, arg)
ROUTES = [
    # empty
    ("", False, False, ("empty", None)),
    ("   ", False, False, ("empty", None)),
    (None, False, False, ("empty", None)),
    # modes: case, spacing and trailing punctuation do not matter
    ("offline mode", False, False, ("mode", "offline")),
    ("Online mode.", False, False, ("mode", "online")),
    ("  online   mode!", True, False, ("mode", "online")),
    ("study mode", False, False, ("mode", "study")),
    ("stop studying", False, True, ("mode", "stop_study")),
    # manually offline: only the mode phrases get through
    ("what time is it", True, False, ("ignore", None)),
    ("exit", True, False, ("ignore", None)),
    ("stop", True, False, ("ignore", None)),
    # exit
    ("exit", False, False, ("exit", None)),
    ("Quit", False, False, ("exit", None)),
    ("stop listening", False, False, ("exit", None)),
    # stop speaking
    ("stop", False, False, ("stop", None)),
    ("be quiet please", False, False, ("stop", None)),
    # unknown / ordinary requests go to the brain unchanged
    ("what is the weather", False, False, ("reply", "what is the weather")),
    ("play some jazz on spotify", False, False, ("reply", "play some jazz on spotify")),
    ("pause spotify", False, False, ("reply", "pause spotify")),
    ("stop the timer", False, False, ("reply", "stop the timer")),
    ("offline mode please now", False, False, ("reply", "offline mode please now")),
]


class RouteCommand(unittest.TestCase):
    def test_table(self):
        for command, offline, study, want in ROUTES:
            with self.subTest(command=command, offline=offline, study=study):
                self.assertEqual(ww.route_command(command, offline, study_active=study), want)

    def test_table_covers_every_action(self):
        self.assertGreaterEqual(len(ROUTES), 10)
        self.assertEqual({r[3][0] for r in ROUTES},
                         {"empty", "mode", "ignore", "exit", "stop", "reply"})

    def test_every_spoken_action_has_a_voice_line(self):
        for arg in ("offline", "online", "study", "stop_study", "exit"):
            self.assertTrue(ww._CFG[ww._ACTION_SAY[arg]], arg)

    def test_process_command_stays_small(self):
        lines = inspect.getsource(ww._process_command).count("\n")
        self.assertLessEqual(lines, 60)


if __name__ == "__main__":
    unittest.main()
