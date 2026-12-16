"""python -m unittest atrium.test_refresh -v

The header's Refresh button and key (atrium/refresh.py): the guarded POST, one refresh for two
presses, a failing source named while the others update, the version bump, the key in the
config and ignored inside inputs, the button in both themes. Temp folders and fakes only."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from atrium import board, conf, live, refresh, run_claude, snapshot

PAGE = Path(__file__).resolve().parent / "live_page"
IX = conf.load()["live"]["board"]["interactive"]
OK = {"ok": True, "took_s": 1.0, "failed": {}, "throttled": False, "said": ""}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        refresh._RUN = refresh._LAST = None
        self.addCleanup(lambda: (setattr(refresh, "_RUN", None), setattr(refresh, "_LAST", None)))
        self.hub = mock.Mock()

    def press(self, **kw):
        return refresh.act({"token": run_claude.TOKEN}, self.hub, out=self.out, **kw)


class RouteTest(Base):
    def test_a_missing_or_wrong_token_is_refused_and_nothing_runs(self):
        work = mock.Mock()
        for body in ({}, {"token": "nope"}):
            with self.assertRaises(PermissionError):
                refresh.act(body, self.hub, out=self.out, work=work)
        work.assert_not_called()

    def test_the_server_route_answers_403_without_the_token(self):
        seen = []
        h = live.Handler.__new__(live.Handler)
        h.headers = {"Host": "127.0.0.1:8765", "Content-Type": "application/json", "Content-Length": "2"}
        h.path = refresh.cfg()["http_path"]
        h.rfile = mock.Mock(read=lambda n: b"{}")
        h.server = mock.Mock(counting=threading.Lock(), draining=False, inflight=0)
        h.hub = self.hub
        h._send = lambda code, body, ctype: seen.append(code)
        h.do_POST()
        self.assertEqual(seen, [403])

    def test_off_means_no_button_and_no_page_settings(self):
        with mock.patch.object(refresh, "cfg", return_value=dict(refresh.cfg(), on=False)):
            self.assertEqual(refresh.button(), "")
            self.assertIsNone(refresh.page_cfg())
            with self.assertRaisesRegex(ValueError, "off"):
                self.press()


class SingleFlightTest(Base):
    def test_two_concurrent_presses_run_the_work_once_and_share_the_answer(self):
        gate, started, calls = threading.Event(), threading.Event(), []

        def work(hub, out):
            calls.append(1)
            started.set()
            gate.wait(5)
            return dict(OK)
        got = []
        t1 = threading.Thread(target=lambda: got.append(self.press(work=work)))
        t1.start()
        self.assertTrue(started.wait(5))
        t2 = threading.Thread(target=lambda: got.append(self.press(work=work)))
        t2.start()
        time.sleep(0.1)
        gate.set()
        t1.join(5), t2.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0], got[1])

    def test_a_press_inside_the_minimum_gap_gets_the_last_answer_again(self):
        work = mock.Mock(return_value=dict(OK))
        first = self.press(work=work)
        second = self.press(work=work)
        self.assertEqual(work.call_count, 1)
        self.assertFalse(first["throttled"])
        self.assertTrue(second["throttled"])

    def test_after_the_gap_it_runs_again(self):
        work = mock.Mock(return_value=dict(OK))
        self.press(work=work)
        refresh._LAST["t"] -= float(refresh.cfg()["min_gap_s"]) + 1
        self.press(work=work)
        self.assertEqual(work.call_count, 2)

    def test_a_work_that_raises_answers_instead_of_hanging(self):
        out = self.press(work=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertFalse(out["ok"])
        self.assertIn("boom", out["said"])


class WorkTest(Base):
    def run_work(self, tables_fn, ledger=None):
        with mock.patch.object(snapshot, "tables", side_effect=tables_fn), \
             mock.patch("atrium.usage_ledger.save", side_effect=ledger or (lambda: None)):
            return refresh._work(self.hub, self.out)

    def test_a_failing_source_is_named_and_the_others_still_update(self):
        (self.out / "log.json").write_text('["old"]', encoding="utf-8")

        def tables(failed=None):
            failed["log"] = "OSError"
            return {"agents": [{"a": 1}], "log": []}
        res = self.run_work(tables)
        self.assertFalse(res["ok"])
        self.assertEqual(res["failed"], {"log": "OSError"})
        self.assertEqual(json.loads((self.out / "agents.json").read_text(encoding="utf-8")), [{"a": 1}])
        self.assertEqual((self.out / "log.json").read_text(encoding="utf-8"), '["old"]')  # not blanked
        self.hub.refresh.assert_called_once()  # the board was rebuilt anyway

    def test_all_good_reports_ok_and_how_long(self):
        res = self.run_work(lambda failed=None: {"agents": []})
        self.assertTrue(res["ok"])
        self.assertEqual(res["failed"], {})
        self.assertIsInstance(res["took_s"], float)

    def test_a_ledger_or_board_failure_is_named_too(self):
        self.hub.refresh.side_effect = ValueError("x")
        res = self.run_work(lambda failed=None: {}, ledger=mock.Mock(side_effect=OSError))
        w = refresh.cfg()["words"]
        self.assertEqual(set(res["failed"]), {w["ledger"], w["board"]})


class HubVersionTest(unittest.TestCase):
    def test_refresh_bumps_the_version_even_when_the_board_is_the_same(self):
        hub = live.Hub()
        with mock.patch.object(live, "collect", return_value={"board": {}}), \
             mock.patch.object(live, "gamemode_view", return_value={}), \
             mock.patch.object(live, "dress", side_effect=lambda d, g: d), \
             mock.patch.object(live, "fingerprint", return_value=()):
            v0, _ = hub.get()
            self.assertEqual(hub.get()[0], v0)
            v1 = hub.refresh()
            self.assertGreater(v1, v0)
            self.assertEqual(hub.get()[0], v1)


class KeyAndButtonTest(unittest.TestCase):
    def test_the_key_is_in_the_config_and_the_help(self):
        self.assertEqual(IX["keys"]["refresh"], "r")
        self.assertIn("refresh", [r.get("key") for r in IX["keyboard"]["help"]])
        self.assertNotIn("r", [v for k, v in IX["keys"].items() if k != "refresh"])

    def test_the_page_ignores_the_key_inside_inputs_and_binds_it_to_the_config(self):
        js = (PAGE / "app.js").read_text(encoding="utf-8")
        keydown = js[js.index('document.addEventListener("keydown", e => {\n  if (!D) return;'):]
        keydown = keydown.split("\n});")[0]
        self.assertLess(keydown.index("if (editable(t)) return;"), keydown.index("k.refresh && e.key === k.refresh"))
        self.assertNotIn('"r"', keydown)  # the key is the config's, not a literal

    def test_the_button_is_in_the_header_with_its_words(self):
        html = refresh.button()
        self.assertIn('id="refresh"', html)
        self.assertIn(board.e(refresh.cfg()["words"]["label"]), html)

    def test_the_button_is_styled_for_light_and_dark(self):
        css = (PAGE / "style.css").read_text(encoding="utf-8")
        rule = [l for l in css.splitlines() if "#refresh" in l or l.startswith(".toast")]
        self.assertTrue(rule)
        for line in rule:  # colours only through the theme's variables
            self.assertNotRegex(line, r"#[0-9a-fA-F]{3,6}\b")
        themes = conf.load()["live"]["board"]["theme"]
        self.assertGreaterEqual(len(themes), 2)
        for name, t in themes.items():
            for var in ("card", "text", "line"):
                self.assertIn(var, t, name)


if __name__ == "__main__":
    unittest.main()
