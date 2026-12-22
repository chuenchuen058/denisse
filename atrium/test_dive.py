"""python -m unittest atrium.test_dive -v

The Dive card (atrium/dive.py; the dive itself is tutor/dive.py, tested in tutor/test_dive.py):
off unless config turns it on, the card's lines and button, the guarded POST with the page's
token, and, in the installed Edge through Playwright (skipped without it), a dive on the page:
the prompt and its countdown, typed text that outlives a redraw, a mark straight after the
answer, the next prompt, and a countdown that runs out. A temp vault (tutor.test_dive.make_vault)
and a fake model only: no real vault, no Ollama, no network.
"""
import datetime as dt
import html
import http.client
import json
import pathlib
import unittest
from unittest import mock

from atrium import conf, dive, run_claude
from atrium.test_board import BOARD, section
from atrium.test_compact import BrowserBase, Fixture, tearDownModule as _close_browser
from tutor import cards as tcards
from tutor import conf as tconf
from tutor import dive as tdive
from tutor import rules as trules
from tutor.test_dive import COVERED, MARKING, fake_model, make_vault

HERE = pathlib.Path(__file__).resolve().parent
DEFAULTS = conf.named(json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8")))["live"]["board"]["dive"]
W, PW = DEFAULTS["words"], DEFAULTS["page_words"]
TK = tconf.CONFIG["dive"]
FIRST = TK["tiers"][0]
STALL_MS = 60_000  # a stall the countdown test sits through without it counting as "nobody could see it"


def tearDownModule():
    _close_browser()


class Setup:
    """A temp vault for the tutor, a fake model, and the dive's clock on the board's fixed one."""

    def dive_setup(self):
        self.paths = make_vault(str(self.tmp / "tutor"))
        self.model_log = []
        self.at = self.now
        self.model_up = True  # whether the local model's server answers (tutor/dive.py reachable)
        store = pathlib.Path(self.paths.vault, "Dev", "learner", "model.json")
        note = pathlib.Path(self.paths.vault, "Atlas", "Concepts", "Learning", "Learner-Model.md")
        for p in (mock.patch.object(dive, "paths", side_effect=lambda: self.paths),
                  mock.patch.object(tdive, "_now", side_effect=lambda now=None: (now or self.at).replace(microsecond=0)),
                  mock.patch.object(tdive, "reachable", side_effect=lambda: self.model_up),
                  mock.patch.object(tcards.model, "ollama_call", fake_model(self.model_log)),
                  mock.patch.multiple("learner.core", STORE=store, NOTE=note)):
            p.start()
            self.addCleanup(p.stop)
        trules.reset()
        self.addCleanup(trules.reset)
        tdive._SOURCES.clear()

    def on(self, **more):
        self.edit(lambda live: live["board"].update(dive=dict({"on": True, "module": COVERED}, **more)))

    def off(self):
        """The card as it ships (config_defaults.json: off), whatever his own config.json says today."""
        self.edit(lambda live: live["board"].pop("dive", None))

    def press(self, action, **body):
        return dive.act(dict({"token": run_claude.TOKEN, "action": action}, **body))

    def card(self) -> str:
        return section(self.page(), "dive")


class DiveBase(Setup, Fixture):
    def setUp(self):
        super().setUp()
        self.dive_setup()


class OffTest(DiveBase):
    def setUp(self):
        super().setUp()
        self.off()  # his config.json may turn it on: these are about the defaults

    def test_the_card_ships_off(self):
        self.assertIs(DEFAULTS["on"], False)  # off unless config.json's live.board.dive says on
        self.assertIn("dive", [c["id"] for c in BOARD["cards"]])  # its place in the grid is there for when it is
        self.assertFalse(dive.on())
        self.assertIsNone(dive.page_cfg())
        self.assertEqual(dive.watch_files(), [])
        page = self.page()
        self.assertEqual(section(page, "dive"), "")
        self.assertNotIn("data-dive", page)
        self.assertIsNone(json.loads(self.live.payload(self.live.collect(), 1))["dive"])
        with self.assertRaisesRegex(ValueError, "off"):
            self.press("start")
        self.assertEqual(tdive.load(self.paths)["days"], {})

    def test_the_post_path_is_not_there_while_off(self):
        srv = self.serve()
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("POST", DEFAULTS["http_path"], json.dumps({"token": run_claude.TOKEN, "action": "start"}),
                  {"Content-Type": "application/json"})
        self.assertEqual(c.getresponse().status, 405)
        c.close()


class CardTest(DiveBase):
    def setUp(self):
        super().setUp()
        self.on()

    def test_the_card_before_a_dive(self):
        card = self.card()
        self.assertIn(f'<h3>{html.escape(BOARD["headings"]["dive"])}</h3>', card)
        f = {"count": TK["count"], "seconds": TK["seconds"]}
        self.assertIn(html.escape(W["state"]["none"].format(**f)), card)
        self.assertIn(html.escape(W["no_best"]), card)
        self.assertIn(f'<button type="button" data-dive-act="start" data-confirm="', card)
        self.assertIn(f'>{W["start"]}</button>', card)
        self.assertIn('<div class="dv-stage" data-dive-stage></div>', card)
        self.assertIn('data-dive-said role="status"', card)
        self.assertNotIn('class="bar"', card)
        self.assertEqual(self.model_log, [])  # drawing the card asks no model and draws no set
        self.assertEqual(tdive.load(self.paths)["days"], {})

    def test_the_page_gets_the_path_the_token_and_the_words(self):
        k = json.loads(self.live.payload(self.live.collect(), 1))["dive"]
        self.assertEqual((k["http_path"], k["token"]), (DEFAULTS["http_path"], run_claude.TOKEN))
        self.assertEqual(k["words"], PW)
        self.assertEqual((k["tick_ms"], k["low_s"], k["submit_key"], k["away"]),
                         (DEFAULTS["tick_ms"], DEFAULTS["low_s"], DEFAULTS["submit_key"], DEFAULTS["away"]))
        self.assertEqual(dive.watch_files(), [pathlib.Path(tdive.sidecar(self.paths))])

    def test_a_dive_through_the_presses(self):
        with self.assertRaises(PermissionError):
            self.press("start", token="nope")
        with self.assertRaises(ValueError):
            self.press("restart")
        out = self.press("start")
        cur = out["dive"]["current"]
        self.assertEqual((out["ok"], cur["n"], cur["of"], cur["left_s"]), (True, 1, TK["count"], TK["seconds"]))
        self.assertEqual(cur["module"], "Electromagnetism")  # config's module keeps the card's dives to one
        card = self.card()
        self.assertIn(html.escape(W["state"]["running"].format(n=1, count=TK["count"], depth=0)), card)
        self.assertIn(f'>{W["resume"]}</button>', card)
        self.assertNotIn(html.escape(cur["prompt"]), self.page())  # the board carries no prompt
        self.at += dt.timedelta(seconds=4)
        bad = self.press("answer", n=5, answer="x")  # not the open prompt: said, the day as it stands
        self.assertEqual((bad["ok"], bad["dive"]["current"]["n"]), (False, 1))
        self.assertEqual(bad["dive"]["current"]["left_s"], TK["seconds"] - 4)
        out = self.press("answer", n=1, answer="it obeys superposition")
        r = out["dive"]["results"][0]
        self.assertEqual((out["ok"], out["dive"]["last"], r["tier"], r["points"]), (True, 1, FIRST["name"], FIRST["points"]))
        card = self.card()
        depth = FIRST["points"] * TK["metres_per_point"]
        self.assertIn(html.escape(W["state"]["running"].format(n=2, count=TK["count"], depth=depth)), card)
        self.assertIn(f'<span class="why {DEFAULTS["result_class"]["marked"]}">{html.escape(r["outcome"])}</span>', card)
        self.assertIn("it obeys superposition", card)  # the explanation of the mark, in today's answers
        self.assertIn('<div class="bar"><i style="width:1%"></i></div>', card)
        while out["dive"]["left"] or out["dive"]["current"]:
            out = self.press("next")
            self.at += dt.timedelta(seconds=3)
            out = self.press("answer", n=out["dive"]["current"]["n"], answer="it adds simply",
                             expired=out["dive"]["current"]["n"] == 3)  # the page's countdown ran out on one
        v = out["dive"]
        self.assertEqual((v["status"], v["answered"]), ("done", TK["count"]))
        self.assertEqual(v["results"][2]["state"], tdive.EXPIRED)
        card = self.card()
        self.assertIn(html.escape(W["state"]["done"].format(depth=v["depth_m"], max=v["max_m"])), card)
        self.assertIn(html.escape(W["best"].format(best=v["depth_m"], date=self.now.date().isoformat())), card)
        self.assertNotIn("data-dive-act", card)  # one scored dive a day: nothing left to press
        again = self.press("start")
        self.assertEqual((again["ok"], again["dive"]["status"], again["dive"]["current"]), (True, "done", None))
        self.assertIn("One scored dive a day", again["said"])

    def test_an_unmarked_answer_gets_a_mark_again_button(self):
        with mock.patch.dict(TK, count=1):
            self.press("start")
            with mock.patch.object(tcards.model, "ollama_call", fake_model(self.model_log, fail=True)):
                out = self.press("answer", n=1, answer="it obeys superposition")
            self.assertEqual(out["dive"]["results"][0]["state"], tdive.UNMARKED)
            card = self.card()
            self.assertIn(html.escape(W["state"]["unmarked"].format(unmarked=1, depth=0)), card)
            self.assertIn(f'data-dive-act="mark">{W["mark"]}</button>', card)
            out = self.press("mark")
            self.assertEqual((out["dive"]["results"][0]["state"], out["dive"]["status"]), (tdive.MARKED, "done"))

    def day(self):
        return tdive.load(self.paths)["days"].get(self.now.date().isoformat())

    def test_without_the_model_nothing_starts_and_the_line_says_what_to_open(self):
        said = TK["say"]["no_model"].format(tutor=tconf.tutor_name())
        self.assertEqual(said, f"Open the Ollama app so {tconf.tutor_name()} can write and mark your prompts.")
        self.model_up = False
        out = self.press("start")
        self.assertEqual((out["ok"], out["said"]), (False, said))
        self.assertEqual((out["dive"]["status"], out["dive"]["current"]), ("none", None))
        self.assertIsNone(self.day())  # no set was drawn: today's dive is not used up
        self.assertEqual(self.model_log, [])
        self.assertIn(f'>{W["start"]}</button>', self.card())
        self.model_up = True
        first = self.press("start")["dive"]["current"]
        self.assertEqual((first["n"], first["left_s"]), (1, TK["seconds"]))
        self.assertNotIn(TK["prompt"]["fallback"].split("{")[0], first["prompt"])
        # the model goes away mid-dive and the open prompt's time passes: nothing runs out, nothing is shown
        self.model_up = False
        self.at += dt.timedelta(seconds=TK["seconds"] * 4)
        before = self.day()
        for action in ("start", "next"):
            out = self.press(action)
            self.assertEqual((out["ok"], out["said"], out["dive"]["answered"]), (False, said, 0), action)
        self.assertEqual(self.day(), before)
        self.model_up = True
        again = self.press("start")["dive"]["current"]  # the same prompt, all its seconds, not scored
        self.assertEqual((again["n"], again["prompt"], again["left_s"]), (1, first["prompt"], TK["seconds"]))
        self.assertEqual(self.day()["prompts"][0]["by"], TK["prompt"]["engine"])

    def test_reading_the_card_or_the_dive_never_starts_or_moves_it(self):
        self.page()
        dive.page_data(self.at)
        self.assertIsNone(self.day())
        self.press("start")
        self.at += dt.timedelta(seconds=TK["seconds"] * 4)  # the open prompt's time is long gone
        before = self.day()
        self.page()
        v = dive.page_data(self.at)["dive"]
        self.assertEqual((v["answered"], v["current"]["n"], v["current"]["left_s"]), (0, 1, 0))
        self.assertEqual(self.day(), before)  # read only: not settled, not put back

    def test_a_prompt_that_ran_out_unseen_is_put_back_not_scored(self):
        self.assertIs(DEFAULTS["away"]["again"], True)
        self.assertGreater(DEFAULTS["away"]["gap_ms"], 4 * max(DEFAULTS["tick_ms"], DEFAULTS["page"]["timing"]["tick_ms"]))
        first = self.press("start")["dive"]["current"]
        self.at += dt.timedelta(seconds=TK["seconds"] + 1)
        bad = self.press("again", n=2)
        self.assertEqual((bad["ok"], bad["dive"]["current"]["n"]), (False, 1))
        out = self.press("again", n=1)  # the page: its countdown ran out while the tab was hidden
        self.assertEqual((out["ok"], out["said"]), (True, TK["say"]["again"].format(n=1, tutor=tconf.tutor_name())))
        v = out["dive"]
        self.assertEqual((v["current"], v["answered"], v["results"], v["left"]), (None, 0, [], TK["count"]))
        self.assertIn(f'>{W["resume"]}</button>', self.card())
        self.at += dt.timedelta(minutes=30)
        again = self.press("next")["dive"]["current"]
        self.assertEqual((again["n"], again["prompt"], again["left_s"]), (1, first["prompt"], TK["seconds"]))

    def test_the_old_rule_is_a_setting(self):
        self.on(away={"again": False})
        self.press("start")
        self.at += dt.timedelta(seconds=TK["seconds"] + TK["grace_s"] + 1)
        out = self.press("start")
        self.assertEqual((out["dive"]["last"], out["dive"]["results"][0]["state"]), (1, tdive.EXPIRED))

    def test_a_failing_card_is_its_own_line(self):
        with mock.patch.object(tdive, "status", side_effect=KeyError("days")):
            page = self.page()
        self.assertIn(html.escape(BOARD["words"]["cant_build"].format(why="KeyError")), section(page, "dive"))
        self.assertIn(f'<h3>{html.escape(BOARD["headings"]["loop"])}</h3>', page)  # the other cards are there

    def test_the_post_route_guards_the_dive_like_the_pages_other_writes(self):
        srv = self.serve()

        def post(body, headers=None):
            c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
            c.request("POST", DEFAULTS["http_path"], json.dumps(body),
                      headers=dict({"Content-Type": "application/json"}, **(headers or {})))
            r = c.getresponse()
            out = r.status, r.read()
            c.close()
            return out
        self.assertEqual(post({"action": "start"})[0], 403)  # no token
        self.assertEqual(post({"action": "start", "token": run_claude.TOKEN}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(post({"action": "start", "token": run_claude.TOKEN}, {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(tdive.load(self.paths)["days"], {})
        self.assertEqual(post({"action": "sink", "token": run_claude.TOKEN})[0], 400)
        status, body = post({"action": "start", "token": run_claude.TOKEN})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["dive"]["current"]["n"], 1)
        fp = self.live.fingerprint()  # the day's file is watched: the card follows the dive
        self.assertIn(str(pathlib.Path(tdive.sidecar(self.paths))), [f[0] for f in fp])


STAGE = """() => {
  const s = document.querySelector('[data-dive-stage]'), box = s && s.querySelector('input[data-dive-answer]');
  const t = sel => { const el = s && s.querySelector(sel); return el ? el.textContent : null; };
  const root = document.documentElement, card = document.querySelector('#grid > [data-key=dive]').getBoundingClientRect();
  return {q: t('.dv-q'), meta: t('.mh'), out: t('.dv-out'), why: t('.dv-why'), left: t('[data-dive-left]'),
          value: box ? box.value : null, focused: !!box && document.activeElement === box,
          buttons: [...(s ? s.querySelectorAll('button') : [])].map(b => b.dataset.diveAct),
          go: !!document.querySelector('.dv-go') && getComputedStyle(document.querySelector('.dv-go')).display !== 'none',
          said: document.querySelector('[data-dive-said]').textContent,
          state: document.querySelector('.dive .lstate').textContent,
          rows: document.querySelectorAll('.dive > .lg').length,
          scroll: root.scrollWidth, inner: innerWidth, right: card.right};
}"""


# the tab hidden (or back in view), as document.hidden tells the page's countdown
HIDE = "h => Object.defineProperty(document, 'hidden', {configurable: true, get: () => h})"
# the page's countdown clock (app.js and dive.js read only Date.now for it) held still, then let go
HOLD_CLOCK = "() => { const t = Date.now(); window.realNow = Date.now; Date.now = () => t; }"
FREE_CLOCK = "() => { Date.now = window.realNow; }"


class BrowserTest(Setup, BrowserBase):
    def setUp(self):
        super().setUp()
        self.dive_setup()
        self.on(tick_ms=50)

    def go(self, width=1280):
        page = self.open(width)
        page.on("dialog", lambda d: d.accept())
        page.wait_for_selector("#grid > [data-key=dive] button[data-dive-act=start]")
        return page

    def test_a_prompt_its_answer_its_mark_and_the_next_prompt(self):
        page = self.go()
        page.click("button[data-dive-act=start]")
        page.wait_for_selector("input[data-dive-answer]")
        s = page.evaluate(STAGE)
        self.assertIn("Name one property of", s["q"])
        self.assertTrue(s["meta"].startswith(PW["meta"].format(n=1, of=TK["count"], module="Electromagnetism", topic="")))
        self.assertEqual((s["value"], s["focused"], s["buttons"], s["go"]), ("", True, ["answer"], False))
        self.assertRegex(s["left"], r"^\d+ s$")
        self.assertTrue(page.evaluate("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', isComposing:true, bubbles:true, cancelable:true}))"))
        page.keyboard.type("it obeys superposition")
        # a live update that redraws the card: the prompt, what he typed and the focus are still there
        page.evaluate("() => { document.querySelector('#grid > [data-key=dive]').shownHtml = null; draw(); }")
        s2 = page.evaluate(STAGE)
        self.assertEqual((s2["q"], s2["value"], s2["focused"]), (s["q"], "it obeys superposition", True))
        asked = len(self.model_log)
        page.keyboard.press(DEFAULTS["submit_key"])
        page.wait_for_selector(".dv-out.marked")
        s = page.evaluate(STAGE)
        self.assertIn(FIRST["name"], s["out"])
        self.assertIn("it obeys superposition", s["why"])  # the mark and its reason, before any other prompt
        self.assertEqual(s["buttons"], ["next"])
        self.assertEqual(len(self.model_log), asked + 1)  # marked; prompt 2 not written yet
        page.wait_for_selector(".dive > .lg")  # the card's own line for it came with the update
        self.assertIn(W["state"]["running"].format(n=2, count=TK["count"],
                                                   depth=FIRST["points"] * TK["metres_per_point"]),
                      page.evaluate(STAGE)["state"])
        page.click("button[data-dive-act=next]")
        page.wait_for_function("() => { const b = document.querySelector('input[data-dive-answer]'); return b && b.dataset.diveAnswer === '2'; }")
        s = page.evaluate(STAGE)
        self.assertEqual((s["value"], s["out"]), ("", None))
        self.assertLessEqual(s["scroll"], s["inner"])
        self.assertLessEqual(s["right"], s["inner"])

    def test_a_countdown_that_runs_out_scores_nothing(self):
        # A browser starved by the parallel gate can miss ticks for over away.gap_ms; app.js then takes
        # the run-out prompt for one nobody saw and sends "again" (tested on its own below), and the
        # expired mark never comes (gate, 18 Dec 2026; as test_dive_page.test_a_whole_dive).
        self.on(tick_ms=50, away={"gap_ms": STALL_MS})
        with mock.patch.dict(TK, seconds=1, grace_s=0):
            page = self.go(390)  # and on a phone-wide page
            # Keys typed before the box is enabled and focused go to the page ("f" is focus mode, which hid
            # the card), and a starved browser had run the one second out before the box was ever enabled
            # (gate, 21 Dec 2026): the clock is held until the answer is typed in, then let go.
            page.evaluate(HOLD_CLOCK)
            page.click("button[data-dive-act=start]")
            page.wait_for_selector("input[data-dive-answer]:enabled:focus")
            page.keyboard.type("half an ans")
            page.evaluate(FREE_CLOCK)
            page.wait_for_selector(".dv-out.expired", timeout=10000)
            s = page.evaluate(STAGE)
        self.assertEqual(s["out"], TK["say"]["outcome"]["expired"])
        self.assertEqual(s["why"], TK["say"]["expired"].format(seconds=1))
        self.assertEqual([u for u in self.model_log if MARKING in u], [])  # no model marked it
        day = tdive.load(self.paths)["days"][self.now.date().isoformat()]
        self.assertEqual(day["prompts"][0]["result"]["state"], tdive.EXPIRED)
        self.assertLessEqual(s["scroll"], s["inner"])

    def test_a_countdown_that_runs_out_in_a_hidden_tab_is_not_scored(self):
        with mock.patch.dict(TK, seconds=1, grace_s=0):
            page = self.go()
            page.evaluate(HIDE, True)
            page.click("button[data-dive-act=start]")
            page.wait_for_function("t => document.querySelector('[data-dive-said]').textContent === t",
                                   arg=TK["say"]["again"].format(n=1, tutor=tconf.tutor_name()), timeout=10000)
            s = page.evaluate(STAGE)
            self.assertEqual((s["q"], s["out"], s["buttons"], s["go"]), (None, None, [], True))  # Carry on is back
            p = tdive.load(self.paths)["days"][self.now.date().isoformat()]["prompts"][0]
            self.assertEqual((p["result"], p["shown_at"], p["again"]), (None, None, 1))
            page.wait_for_timeout(1500)  # and nothing more happens by itself
            self.assertEqual(tdive.load(self.paths)["days"][self.now.date().isoformat()]["prompts"][0]["again"], 1)
        page.evaluate(HIDE, False)
        # The page counts down in real time from the answer's arrival, and draws after one more fetch: a
        # starved browser had already ticked two seconds off by the look (gate, 18 Dec 2026). Held still.
        page.evaluate(HOLD_CLOCK)
        page.click("button[data-dive-act=start]")  # he is back: the same prompt, all its seconds
        page.wait_for_selector("input[data-dive-answer='1']")
        self.assertEqual(page.evaluate(STAGE)["left"], PW["left"].format(s=TK["seconds"]))
        page.evaluate(FREE_CLOCK)
        page.keyboard.type("it obeys superposition")
        page.keyboard.press(DEFAULTS["submit_key"])
        page.wait_for_selector(".dv-out.marked")

    def test_without_the_model_the_card_says_what_to_open_and_shows_no_prompt(self):
        said = TK["say"]["no_model"].format(tutor=tconf.tutor_name())
        self.press("start")  # a prompt is open from earlier
        self.model_up = False
        page = self.go()
        page.click("button[data-dive-act=start]")
        page.wait_for_function("t => document.querySelector('[data-dive-said]').textContent === t", arg=said)
        s = page.evaluate(STAGE)
        self.assertEqual((s["q"], s["buttons"], s["go"]), (None, [], True))


if __name__ == "__main__":
    unittest.main()
