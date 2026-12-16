"""python -m unittest atrium.test_study -v

The Study card (atrium/study.py; study mode itself is tutor/study.py, tested in tutor/test_study.py):
off unless config turns it on, the current page's explanation on the card, the Next page and
Explain this step again presses through the guarded POST with the page's token, and the focus
view treating it as any other card. A temp vault and a fake model only: no real vault, no Ollama,
no network.
"""
import html
import http.client
import json
import os
import pathlib
import unittest
from unittest import mock

from atrium import run_claude, study
from atrium.test_board import BOARD, section
from atrium.test_compact import Fixture, tearDownModule as _close_browser
from tutor import conf as tconf
from tutor import dive as tdive
from tutor import rules as trules
from tutor import study as tstudy
from tutor.test_dive import MODULES, SS, make_vault
from tutor.test_study import COVERED_PAGE, UNCOVERED_PAGE, FakeModel, make_pdf

HERE = pathlib.Path(__file__).resolve().parent
ALL = json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8"))["live"]["board"]
DEFAULTS, W = ALL["study"], ALL["study"]["words"]


def tearDownModule():
    _close_browser()


class Base(Fixture):
    def setUp(self):
        super().setUp()
        self.paths = make_vault(str(self.tmp / "tutor"))
        p = mock.patch.object(study, "paths", side_effect=lambda: self.paths)
        p.start()
        self.addCleanup(p.stop)
        trules.reset()
        self.addCleanup(trules.reset)
        tdive._SOURCES.clear()
        code, title = tconf.split_folder(SS)
        module = tconf.Module(os.path.join(self.paths.vault, MODULES, SS), code, title)
        self.pdf = make_pdf(os.path.join(module.week_dir(3), "Lecture 3 slides.pdf"), [COVERED_PAGE, UNCOVERED_PAGE])
        self.model = FakeModel()

    def on(self, **more):
        def turn_on(live):
            live["board"].update(study=dict({"on": True}, **more))
            if not any(c["id"] == "study" for c in live["board"]["cards"]):
                live["board"]["cards"].append({"id": "study", "class": "span2"})
        self.edit(turn_on)

    def off(self):
        """The card as it ships (config_defaults.json: off), whatever his own config.json says."""
        self.edit(lambda live: live["board"].pop("study", None))

    def press(self, action, **body):
        return study.act(dict({"token": run_claude.TOKEN, "action": action}, **body), calls={"local": self.model})


class OffTest(Base):
    def setUp(self):
        super().setUp()
        self.off()

    def test_the_card_ships_off(self):
        self.assertIs(DEFAULTS["on"], False)
        self.assertNotIn("study", [c["id"] for c in BOARD["cards"]])  # on: true and a cards entry show it
        self.assertFalse(study.on())
        self.assertIsNone(study.page_cfg())
        self.assertEqual(study.watch_files(), [])
        page = self.page()
        self.assertEqual(section(page, "study"), "")
        self.assertNotIn("data-study", page)
        self.assertIsNone(json.loads(self.live.payload(self.live.collect(), 1))["study"])
        with self.assertRaisesRegex(ValueError, "off"):
            self.press("next")

    def test_the_post_path_is_not_there_while_off(self):
        srv = self.serve()
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("POST", DEFAULTS["http_path"], json.dumps({"token": run_claude.TOKEN, "action": "next"}),
                  {"Content-Type": "application/json"})
        self.assertEqual(c.getresponse().status, 405)
        c.close()


class CardTest(Base):
    def setUp(self):
        super().setUp()
        self.on()

    def test_before_any_page(self):
        self.assertIn(html.escape(W["none"]), section(self.page(), "study"))
        out = self.press("next")
        self.assertFalse(out["ok"])
        self.assertIn("python -m tutor study", out["said"])

    def test_the_page_its_steps_and_the_presses(self):
        tstudy.explain(self.paths, self.pdf, 1, calls={"local": self.model})
        card = section(self.page(), "study")
        self.assertIn("Flip one signal.", card)
        self.assertIn('data-study-act="again" data-method="1" data-step="2"', card)
        self.assertIn('data-study-act="next"', card)
        self.assertNotIn("It returns the signal.", card)  # the expected answer is not on the card
        out = self.press("again", method=1, step=2)
        self.assertTrue(out["ok"])
        self.assertIn("Slower", section(self.page(), "study"))
        out = self.press("next")
        self.assertEqual(out["study"]["current"]["page"], 2)
        self.assertIn("will not make an explanation up", section(self.page(), "study"))
        self.assertNotIn('data-study-act="next"', section(self.page(), "study"))  # the last page

    def test_the_post_route_guards_like_the_pages_other_writes(self):
        tstudy.explain(self.paths, self.pdf, 1, calls={"local": self.model})
        srv = self.serve()

        def post(body, headers=None):
            c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
            c.request("POST", DEFAULTS["http_path"], json.dumps(body),
                      headers=dict({"Content-Type": "application/json"}, **(headers or {})))
            r = c.getresponse()
            out = r.status, r.read()
            c.close()
            return out
        self.assertEqual(post({"action": "next"})[0], 403)  # no token
        self.assertEqual(post({"action": "next", "token": run_claude.TOKEN}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(post({"action": "next", "token": run_claude.TOKEN}, {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(post({"action": "explode", "token": run_claude.TOKEN})[0], 400)
        self.assertEqual(tstudy.load(self.paths)["current"]["page"], 1)
        self.assertIn(str(pathlib.Path(tstudy.sidecar(self.paths))), [f[0] for f in self.live.fingerprint()])

    def test_focus_mode_treats_it_as_any_other_card(self):
        self.assertNotIn("study", ALL["focus"]["cards"])  # hidden while focus is on, unless he lists it


if __name__ == "__main__":
    unittest.main()
