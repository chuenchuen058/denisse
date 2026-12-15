"""The Loop card's KEATS pull row and Pull KEATS button (atrium/keats_pull.py). Temp files and a
mocked Popen only: no pull runs, no keats profile or vault is read."""
import copy
import datetime as dt
from html import escape
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from atrium import conf, keats_pull, live, run_claude

NOW = dt.datetime(2026, 11, 24, 18, 30)


class KeatsPullTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = {"profile": self.root, "log": self.root / "pull.log",
                      "state": self.root / "pull-state.json", "lock": self.root / "pull.lock"}
        base = keats_pull.cfg()  # the defaults file under this checkout's config
        # off as shipped is the defaults file's word; this checkout's config.json may turn it on
        # (Chuen's did on 26 Nov 2026, and every test here then failed in setUp)
        self.assertFalse(conf.defaults()["live"]["board"]["keats"]["on"], "the button ships off")
        self.c = copy.deepcopy(base)
        self.c["on"] = True
        for target, value in [("cfg", lambda: self.c), ("paths", lambda: self.files)]:
            p = patch.object(keats_pull, target, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        keats_pull._PENDING.clear()
        self.addCleanup(keats_pull._PENDING.clear)

    def state(self, **fields):
        self.files["state"].write_text(json.dumps(fields), encoding="utf-8")

    def press(self, popen=None, **body):
        return keats_pull.act(dict({"token": run_claude.TOKEN, "action": "pull"}, **body),
                              popen=popen or Mock(), now=NOW)

    def proc(self, code=None):
        proc = Mock()
        proc.poll.return_value = code
        if code is None:
            proc.wait.side_effect = subprocess.TimeoutExpired("keats", 1)
        else:
            proc.wait.return_value = code
        return proc

    def test_off_means_no_row_no_button_no_watch(self):
        self.c["on"] = False
        self.assertIsNone(keats_pull.page_cfg())
        self.assertEqual(keats_pull.card_row({"now": NOW, "words": {}}), "")
        self.assertEqual(keats_pull.watch_files(), [])
        with self.assertRaisesRegex(ValueError, "off"):
            self.press()

    def test_page_gets_path_token_and_words(self):
        page = keats_pull.page_cfg()
        self.assertEqual(page["token"], run_claude.TOKEN)
        self.assertEqual(page["http_path"], self.c["http_path"])
        with patch.object(live, "_fresh", return_value={"page": []}):
            self.assertEqual(json.loads(live.payload({}, 1))["keats"]["http_path"], self.c["http_path"])

    def test_bad_token_and_unknown_action_refused(self):
        with self.assertRaises(PermissionError):
            self.press(token="nope")
        with self.assertRaises(ValueError):
            self.press(action="delete")

    def test_press_runs_the_command_without_a_window_once(self):
        popen = Mock(return_value=self.proc())
        out = self.press(popen)
        self.assertTrue(out["ok"])
        self.assertEqual(out["said"], self.c["words"]["started"])
        argv = popen.call_args.args[0]
        self.assertEqual(argv[1:5], ["-u", "-m", "keats", "pull"])
        self.assertEqual(popen.call_args.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertNotIn("shell", popen.call_args.kwargs)
        again = Mock()
        self.assertEqual(self.press(again)["said"], self.c["words"]["running"])
        again.assert_not_called()
        self.assertIn("starting", keats_pull.row(self.c, NOW))
        self.assertNotIn("data-keats-act", keats_pull.row(self.c, NOW))

    def test_a_pull_already_holding_the_lock_is_not_doubled(self):
        from keats import conf as kconf, pull
        self.state(state="running", pid=1, started="2026-11-24T18:20:00")
        config = kconf.load()
        config["paths"]["lock"] = self.files["lock"].name
        with pull.exclusive(self.root, config):
            popen = Mock()
            self.assertEqual(self.press(popen)["said"], self.c["words"]["running"])
            popen.assert_not_called()
            self.assertEqual(keats_pull.status()["state"], "running")
        self.assertEqual(keats_pull.status()["state"], "ended")  # the file says running; nothing holds it

    def test_quick_exit_is_said_not_taken_for_started(self):
        out = self.press(Mock(return_value=self.proc(1)))
        self.assertFalse(out["ok"])
        self.assertIn("exit 1", out["said"])
        self.assertTrue(self.press(Mock(return_value=self.proc(0)))["ok"])

    def test_row_states_said_and_log(self):
        self.assertIn(self.c["words"]["state"]["never"], keats_pull.row(self.c, NOW))
        self.assertIn("No log yet", keats_pull.row(self.c, NOW))
        self.state(state="done", started="2026-11-24T18:00:00", finished="2026-11-24T18:00:40", count=2,
                   said="KEATS: 2 new files; 40.00s", contract="vault contract: 0 errors")
        self.files["log"].write_text("18:00:01 pull started\n18:00:20 filed A/Week 9/Lecture - Notes.pdf\n",
                                     encoding="utf-8")
        html = keats_pull.row(self.c, NOW)
        self.assertIn("last pull 18:00", html)
        self.assertIn("KEATS: 2 new files", html)
        self.assertIn("vault contract: 0 errors", html)
        self.assertIn("Week 9/Lecture - Notes.pdf", html)
        self.assertIn('data-keats-act="pull"', html)
        self.state(state="login", finished="2026-11-24T18:01:00", said="run `python -m keats login`")
        html = keats_pull.row(self.c, NOW)
        self.assertIn("sign-in needed", html)
        self.assertIn("python -m keats login", html)
        self.files["state"].write_text("{broken", encoding="utf-8")
        self.assertIn(escape(self.c["words"]["state"]["unknown"]), keats_pull.row(self.c, NOW))

    def test_a_broken_setup_costs_the_row_not_the_card(self):
        with patch.object(keats_pull, "row", side_effect=KeyError("paths")):
            html = keats_pull.card_row({"now": NOW, "words": {"cant_build": "can't build: {why}"}})
        self.assertIn(escape("can't build: KeyError"), html)

    def test_watch_files_follow_the_run(self):
        self.assertEqual(keats_pull.watch_files(), [self.files["log"], self.files["state"]])


if __name__ == "__main__":
    unittest.main()
