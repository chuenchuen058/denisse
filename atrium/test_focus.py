"""python -m unittest atrium.test_focus -v

The study focus view (atrium/ROADMAP.md "Add a study focus view", Codex review 2, 23 Nov 2026):
inside one of his study slots (suggest.study_slots unless "live" -> "board" -> "focus" -> "slots";
none on a day off) the page shows only the configured cards, and in them the study task picked,
its deadline and urgent failures; folds are shut and nothing moves. The header's Focus button (or
its key) switches it by hand until the next edge of a slot, kept across reloads; ending it puts
the page back as it was, and it never sends a request to the server. Slot logic under node (vm),
the page itself in the installed Edge through Playwright (skipped without it). Temp .review, temp
vault, a fixed clock (Monday 15 Jun 2026 12:00); no real loop, no network."""
import datetime as dt
import html
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import board
from atrium.test_board import BOARD, SHIPPED, BoardBase, fixture
from atrium.test_compact import BrowserBase, tearDownModule as _close_browser

HERE = Path(__file__).resolve().parent
PAGE = HERE / SHIPPED["live"]["page_dir"]
DEFAULTS = json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8"))["live"]["board"]["focus"]
FOCUS = BOARD["focus"]
W = FOCUS["words"]
KEYS = BOARD["interactive"]["keys"]
NODE = shutil.which("node")
WIDE = 1400


def tearDownModule():
    _close_browser()


class ConfigTest(unittest.TestCase):
    def test_the_defaults_file_has_the_same_keys_and_values(self):
        self.assertEqual({k: v for k, v in FOCUS.items() if not k.startswith("_")}, DEFAULTS)

    def test_the_cards_rows_and_key_are_the_boards(self):
        ids = {c["id"] for c in BOARD["cards"]}
        self.assertTrue(set(FOCUS["cards"]) <= ids)
        self.assertTrue(set(FOCUS["rows"]) <= ids)
        self.assertIn(FOCUS["pick_card"], ids)
        self.assertIn(FOCUS["due_card"], ids)
        self.assertIn(FOCUS["override"], ("boundary", "day"))
        self.assertIn("focus", KEYS)
        self.assertEqual(len(set(KEYS.values())), len(KEYS))  # no key does two things
        self.assertTrue(any(r.get("key") == "focus" for r in BOARD["interactive"]["keyboard"]["help"]))

    def test_the_words_carry_no_symbol_and_the_page_names_none(self):
        js = (PAGE / "app.js").read_text(encoding="utf-8")
        for k, text in W.items():
            self.assertRegex(text, r"^[\w\s.,:;'&()/{}\-]*$", k)
            if len(text.split()) > 1:  # a phrase, not a word or joiner a comment may use too
                self.assertNotIn(text, js, k)
        for needle in ("data-today", "data-need-alert", "do_next", "li.sg", '"f"'):
            self.assertNotIn(needle, js, needle)  # every selector and card key is the config's


class BoardTest(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def test_the_board_sends_the_slots_in_hours_and_the_day(self):
        f = self.live.collect()["board"]["focus"]
        slots = SHIPPED["suggest"]["study_slots"]
        self.assertEqual([(s["from"], s["to"]) for s in f["slots"]], [(s["from"], s["to"]) for s in slots])
        h = lambda t: int(t[:2]) + int(t[3:]) / 60  # noqa: E731
        self.assertEqual([(s["from_h"], s["to_h"]) for s in f["slots"]], [(h(s["from"]), h(s["to"])) for s in slots])
        self.assertFalse(f["day_off"])  # a Monday
        for k in board.FOCUS_PAGE_KEYS:
            self.assertEqual(f[k], FOCUS[k], k)

    def test_its_own_slots_and_days_off_win_and_a_bad_slot_is_left_out(self):
        self.edit(lambda live: live["board"]["focus"].update(
            slots=[{"from": "09:30", "to": "10:00"}, {"from": "25:00", "to": "26:00"}, {"from": "11:00", "to": "10:00"},
                   {"from": "x"}, "nonsense", {"from": "23:00", "to": "24:00"}], days_off=["Monday"]))
        f = self.live.collect()["board"]["focus"]
        self.assertEqual([(s["from_h"], s["to_h"]) for s in f["slots"]], [(9.5, 10.0), (23.0, 24.0)])
        self.assertTrue(f["day_off"])

    def test_the_header_has_the_focus_button_and_off_means_none(self):
        b = self.live.collect()["board"]
        self.assertIn(f'<button class="theme" id="focus" type="button" aria-pressed="false" '
                      f'title="{html.escape(W["title_off"])}" aria-keyshortcuts="{KEYS["focus"]}">{W["label_off"]}</button>',
                      b["header"])
        self.edit(lambda live: live["board"]["focus"].update(on=False))
        b = self.live.collect()["board"]
        self.assertEqual(b["focus"], {})
        self.assertNotIn('id="focus"', b["header"])

    def test_a_broken_block_costs_only_the_focus_view(self):
        with mock.patch.object(board, "focus_cfg", side_effect=KeyError("rows")):
            b = self.live.collect()["board"]
        self.assertEqual(b["focus"], {})
        self.assertNotIn('id="focus"', b["header"])
        self.assertTrue(b["cards"])

    def test_a_due_row_names_its_suggestion(self):
        c = board.today_cfg()
        x = {"now": self.now, "do_next": {"items": [{"id": "s1", "title": "Revise", "due": self.now.date()},
                                                   {"id": "s2", "title": "Undated", "due": None}]}}
        rows = board._due_today(x, c)
        self.assertEqual([r["sg"] for r in rows], ["s1"])
        with mock.patch.object(board, "today_rows", return_value=(rows, [], True)):
            out = board._today(dict(x, words=BOARD["words"]))
        self.assertIn('data-today="due" data-sg="s1"', out)


# app.js under node with no page: the slot rules alone (inSlot, edge, focusState, hhmm).
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const document = {hidden: true, documentElement: {style: {setProperty() {}, removeProperty() {}}, dataset: {}, toggleAttribute() {}},
  addEventListener() {}, getElementById() { return null; }, querySelectorAll() { return []; }};
const ctx = vm.createContext({document, location: {search: ""}, URLSearchParams, console, setTimeout, clearTimeout,
  matchMedia: () => ({matches: false, addEventListener() {}}), addEventListener() {}, confirm: () => true,
  localStorage: {getItem() { return null; }, setItem() {}, removeItem() {}}, Date, JSON, Promise, String, Object, Math, Set,
  fetch() { return Promise.resolve({ok: false, text: () => Promise.resolve("no data in this test")}); }});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
const [inSlot, edge, focusState, hhmm] = ["inSlot", "edge", "focusState", "hhmm"].map(n => vm.runInContext(n, ctx));
const f = JSON.parse(process.argv[3]), w = {midnight: "midnight"}, sec = 1 / 3600;
const out = {
  at: [13 - sec, 13, 14, 15 - sec, 15, 17, 19 - sec, 19, 0, 23.99].map(h => inSlot(h, f)),
  dayOff: inSlot(14, Object.assign({}, f, {day_off: true})),
  edges: [8, 13, 14, 15, 16, 18, 19, 23].map(h => edge(h, f)),
  edgeDay: edge(8, Object.assign({}, f, {override: "day"})),
  edgeOff: edge(8, Object.assign({}, f, {day_off: true})),
  times: [13, 13.5, 9.25, 23 + 59 / 60, 24].map(h => hhmm(h, w)),
  auto: focusState(14, f, null, 1000, "d1"),
  handOn: focusState(12, f, {on: true, until: 2000, to_h: 13, day: "d1"}, 1000, "d1"),
  handGone: focusState(12, f, {on: true, until: 1000, to_h: 13, day: "d1"}, 1000, "d1"),
  handOtherDay: focusState(14, f, {on: false, until: 9e15, to_h: 15, day: "d0"}, 1000, "d1"),
  handOff: focusState(14, f, {on: false, until: 2000, to_h: 15, day: "d1"}, 1000, "d1"),
};
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not on PATH")
class SlotRulesTest(unittest.TestCase):
    def run_js(self):
        f = {"override": "boundary", "day_off": False,
             "slots": [{"from": "13:00", "to": "15:00", "from_h": 13, "to_h": 15},
                       {"from": "17:00", "to": "19:00", "from_h": 17, "to_h": 19}]}
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "harness.js"
            script.write_text(HARNESS, encoding="utf-8")
            run = subprocess.run([NODE, str(script), str(PAGE / "app.js"), json.dumps(f)],
                                 capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout.strip().splitlines()[-1])

    def test_slot_boundaries_overrides_and_their_end(self):
        out = self.run_js()
        # a slot holds its first second, not the second it ends
        self.assertEqual(out["at"], [False, True, True, True, False, True, True, False, False, False])
        self.assertFalse(out["dayOff"])
        self.assertEqual(out["edges"], [13, 15, 15, 17, 17, 19, 24, 24])  # a choice lasts to the next edge
        self.assertEqual(out["edgeDay"], 24)
        self.assertEqual(out["edgeOff"], 24)  # a day off: no slot edges, until midnight
        self.assertEqual(out["times"], ["13:00", "13:30", "09:15", "23:59", "midnight"])
        self.assertEqual(out["auto"], {"auto": True, "on": True, "hand": None, "to": 15})
        self.assertEqual((out["handOn"]["auto"], out["handOn"]["on"]), (False, True))  # on by hand outside a slot
        self.assertEqual((out["handGone"]["on"], out["handGone"]["hand"]), (False, None))  # ran out: the slots again
        self.assertEqual((out["handOtherDay"]["on"], out["handOtherDay"]["hand"]), (True, None))  # yesterday's choice
        self.assertEqual((out["handOff"]["auto"], out["handOff"]["on"]), (True, False))  # off by hand inside one


# One injected board: a study task picked among the Do next items, the Today card's deadlines,
# failures and routine rows, the Needs card's alert and plain rows; slots around the fixed clock.
INJECT = """([slots, dayOff]) => {
  const set = (key, html) => { const c = D.board.cards.find(c => c.key === key); c.html = html; };
  set("do_next", '<h3>Do next</h3><span class="sg-mode">rules</span><ul class="do-next">'
    + '<li class="sg admin" data-id="a1"><b class="t">Pay rent</b></li>'
    + '<li class="sg study" data-id="s1"><b class="t">Revise graphs</b><span class="acts"><button type="button" data-suggest="done" data-id="s1" data-url="/suggest">Done</button></span></li>'
    + '<li class="sg study" data-id="s2"><b class="t">Revise trees</b></li></ul>'
    + '<details class="why-these"><summary>Why these</summary><ul><li>fact</li></ul></details>');
  set("today", '<h3>Today</h3><div class="why">counts</div><ul>'
    + '<li data-today="done"><b>09:00</b><span class="t">Routine run</span></li>'
    + '<li data-today="due" data-sg="x9"><b>16 Jun</b><span class="t">Other deadline</span></li>'
    + '<li data-today="due" data-sg="s1"><b>17 Jun</b><span class="t">Graphs deadline</span></li>'
    + '<li data-today="failed"><b>10:00</b><span class="t">Broken run</span></li>'
    + '<li class="more"><span class="why">and 3 more</span></li></ul>');
  set("needs_look", '<h3>Needs you</h3><div class="big">2</div><ul class="needs">'
    + '<li data-task="t-x" data-status="Stuck" data-need-alert=""><span class="t">Stuck run</span></li>'
    + '<li data-task="t-d" data-status="Draft"><span class="t">A draft</span></li></ul>');
  if (slots) D.board.focus.slots = slots;
  D.board.focus.day_off = !!dayOff;
  D.version += 1000;  // what take() would see: a new board
  draw();
}"""
# What the page shows: which cards are visible and in what order, which rows of the focus cards,
# the folds, the button, motion.
LOOK = """() => {
  const shown = el => el.checkVisibility();  // a shut fold's rows have boxes but are not seen
  const cards = [...document.querySelectorAll('#grid > [data-key]')].filter(shown)
    .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top || a.getBoundingClientRect().left - b.getBoundingClientRect().left)
    .map(el => el.dataset.key);
  const rows = key => [...document.querySelectorAll(`#grid > [data-key="${key}"] li`)].filter(shown).map(li => (li.querySelector('.t, .why') || li).textContent);
  const b = document.getElementById('focus'), bar = document.querySelector('.bar i, .prog i');
  return {on: document.documentElement.hasAttribute('data-focus'), cards,
          do_next: rows('do_next'), today: rows('today'), needs: rows('needs_look'),
          folds: Object.fromEntries([...document.querySelectorAll('details[data-fold], details.why-these')].map(d => [d.dataset.fold || 'why', d.open])),
          button: b && {text: b.textContent, pressed: b.getAttribute('aria-pressed'), title: b.title, hidden: b.hidden},
          motion: bar ? getComputedStyle(bar).transitionDuration : null,
          stored: localStorage.getItem(D.board.focus.storage_key)};
}"""
AT = "(h) => { D.now_h = h; got = Date.now(); focus(false); }"  # the clock moves (the tick's step)


class FocusBrowserTest(BrowserBase):
    def open(self, width, **kw):
        page = super().open(width, **kw)
        self.posts = []  # every request the page makes but a GET
        page.on("request", lambda r: self.posts.append(f"{r.method} {r.url}") if r.method != "GET" else None)
        said = []  # a step guard() caught says so on the console: none may fail
        page.on("console", lambda m: said.append(m.text) if m.type == "error" else None)
        self.addCleanup(lambda: self.assertEqual(said, []))
        return page

    def go(self, slots=None, day_off=False, page=None):
        page = page or self.open(WIDE)
        page.evaluate(INJECT, [slots, day_off])
        return page

    def around_now(self, page, before=0.5, after=0.5):
        h = page.evaluate("D.now_h")
        hm = lambda x: f"{int(x):02d}:{round(x % 1 * 60):02d}"  # noqa: E731
        return h, [{"from": hm(h - before), "to": hm(h + after), "from_h": h - before, "to_h": h + after}]

    def test_outside_a_slot_the_page_is_as_it_was(self):
        page = self.go()
        s = page.evaluate(LOOK)
        self.assertFalse(s["on"])
        self.assertEqual(s["button"]["text"], W["label_off"])
        self.assertEqual(s["button"]["pressed"], "false")
        self.assertIn("13:00 to 15:00", s["button"]["title"])
        self.assertGreater(len(s["cards"]), len(FOCUS["cards"]))
        self.assertIn("Pay rent", s["do_next"])
        self.assertIn("Routine run", s["today"])
        self.assertEqual(self.posts, [])

    def test_a_slot_turns_it_on_keeps_the_task_its_deadline_and_failures_and_its_end_restores_the_page(self):
        page = self.open(WIDE)
        page.evaluate(INJECT, [None, False])
        before = page.evaluate(LOOK)
        h, slots = self.around_now(page)
        self.go(slots, page=page)
        s = page.evaluate(LOOK)
        self.assertTrue(s["on"])
        self.assertEqual(s["cards"], FOCUS["cards"])  # only these, in this order
        self.assertEqual(s["do_next"], ["Revise graphs"])  # the first study item, not the admin one before it
        self.assertEqual(s["today"], ["Graphs deadline", "Broken run"])  # its own deadline, the failure
        self.assertEqual(s["needs"], ["Stuck run"])  # an alert row, not the draft
        self.assertTrue(s["folds"] and not any(s["folds"].values()), s["folds"])
        self.assertEqual(s["motion"], "0s")
        self.assertEqual(s["button"]["pressed"], "true")
        self.assertEqual(s["button"]["text"], W["label_on"].format(to=slots[0]["to"]))
        self.assertEqual(s["button"]["title"], W["title_slot"].format(to=slots[0]["to"]))
        self.assertIsNone(s["stored"])  # the slots decided, nobody chose
        page.evaluate(AT, h + 0.5)  # the slot's end: off, the page as it was
        after = page.evaluate(LOOK)
        self.assertFalse(after["on"])
        for k in ("cards", "do_next", "today", "needs", "folds", "motion"):
            self.assertEqual(after[k], before[k], k)
        page.evaluate(AT, h - 0.5 - 1 / 3600)  # a second before it starts: off
        self.assertFalse(page.evaluate(LOOK)["on"])
        page.evaluate(AT, h - 0.5)  # its first second: on
        self.assertTrue(page.evaluate(LOOK)["on"])
        self.assertEqual(self.posts, [])

    def test_without_a_study_item_the_first_suggestion_and_the_soonest_deadline_stay(self):
        page = self.go()
        page.evaluate("""() => { const c = D.board.cards.find(c => c.key === 'do_next');
                          c.html = c.html.replaceAll('sg study', 'sg reply'); draw(); }""")
        page.click("#focus")
        s = page.evaluate(LOOK)
        self.assertEqual(s["do_next"], ["Pay rent"])
        self.assertEqual(s["today"], ["Other deadline", "Broken run"])  # a1 has none: the first due_fallback

    def test_a_day_off_has_no_slot(self):
        page = self.open(WIDE)
        _, slots = self.around_now(page)
        self.go(slots, day_off=True, page=page)
        s = page.evaluate(LOOK)
        self.assertFalse(s["on"])
        self.assertIn(W["day_off"], s["button"]["title"])

    def test_by_hand_it_lasts_through_reloads_until_the_next_edge_then_the_slots_decide(self):
        page = self.go()
        h = page.evaluate("D.now_h")
        page.click("#focus")  # outside a slot: on by hand
        s = page.evaluate(LOOK)
        self.assertTrue(s["on"])
        self.assertEqual(s["cards"], FOCUS["cards"])
        stored = json.loads(s["stored"])
        self.assertEqual((stored["on"], stored["to_h"]), (True, 13))  # until the next slot starts
        self.assertEqual(s["button"]["text"], W["label_on"].format(to="13:00"))
        self.assertEqual(s["button"]["title"], W["title_hand_on"].format(to="13:00"))
        page.reload()  # the Loop card is hidden now: wait for it to be there, not seen
        page.wait_for_selector("#grid > [data-key=loop] details[data-fold]", state="attached", timeout=20000)
        page.evaluate(INJECT, [None, False])
        s = page.evaluate(LOOK)
        self.assertTrue(s["on"])  # the choice outlived the reload
        self.assertEqual(s["do_next"], ["Revise graphs"])
        page.keyboard.press(KEYS["focus"])  # the key does what the button does: back to the slots
        s = page.evaluate(LOOK)
        self.assertFalse(s["on"])
        self.assertIsNone(s["stored"])
        page.keyboard.press(KEYS["focus"])
        # the edge passes (its time, as the browser counts it): the slots decide again, and say on
        page.evaluate("""(h) => { const k = D.board.focus.storage_key, v = JSON.parse(localStorage.getItem(k));
                          v.until = Date.now() - 1; localStorage.setItem(k, JSON.stringify(v)); hand = undefined;
                          D.board.focus.slots = [{from: '11:00', to: '13:00', from_h: h - 1, to_h: h + 1}]; focus(false); }""", h)
        s = page.evaluate(LOOK)
        self.assertTrue(s["on"])
        self.assertIsNone(s["stored"])
        self.assertEqual(s["button"]["title"], W["title_slot"].format(to="13:00"))
        self.assertEqual(self.posts, [])

    def test_off_by_hand_inside_a_slot_and_back(self):
        page = self.open(WIDE)
        _, slots = self.around_now(page)
        self.go(slots, page=page)
        page.click("#focus")
        s = page.evaluate(LOOK)
        self.assertFalse(s["on"])
        self.assertEqual(s["button"]["title"], W["title_hand_off"].format(to=slots[0]["to"]))
        self.assertEqual(json.loads(s["stored"])["on"], False)
        page.click("#focus")
        s = page.evaluate(LOOK)
        self.assertTrue(s["on"])
        self.assertIsNone(s["stored"])

    def test_redraws_keep_it_and_what_was_opened_comes_back(self):
        page = self.go()
        page.click(".why-these > summary")  # the reader opened Why these
        page.click("#focus")
        self.assertFalse(page.evaluate(LOOK)["folds"]["why"])
        page.click(".why-these > summary")  # shut while focus is on
        self.assertFalse(page.evaluate(LOOK)["folds"]["why"])
        page.evaluate("() => { for (const c of D.board.cards) if (c.key === 'today') c.html += ' '; draw(); }")  # an update
        s = page.evaluate(LOOK)
        self.assertTrue(s["on"])
        self.assertEqual(s["today"], ["Graphs deadline", "Broken run"])
        page.set_viewport_size({"width": WIDE - 10, "height": 800})  # a resize lays the page out again
        self.assertEqual(page.evaluate(LOOK)["cards"], FOCUS["cards"])
        page.click("#focus")
        s = page.evaluate(LOOK)
        self.assertFalse(s["on"])
        self.assertTrue(s["folds"]["why"])
        self.assertTrue(all(v for k, v in s["folds"].items()))  # a wide window: every fold open again

    def test_a_fold_whose_own_card_is_redrawn_while_on_comes_back(self):
        # Codex review 3 (25 Nov): the fold was remembered as an element, and an update to its own
        # card replaces it, so leaving focus could not open the new one.
        page = self.go()
        page.click(".why-these > summary")  # the reader opened Why these
        page.evaluate("() => { window.oldWhy = document.querySelector('.why-these'); }")
        page.click("#focus")
        self.assertFalse(page.evaluate(LOOK)["folds"]["why"])
        page.evaluate("""() => { const c = D.board.cards.find(c => c.key === 'do_next');
                          c.html = c.html.replace('<li>fact</li>', '<li>fact</li><li>another</li>'); D.version += 1; draw(); }""")
        self.assertFalse(page.evaluate("() => window.oldWhy.isConnected"))  # the same card, its fold replaced
        self.assertTrue(page.evaluate(LOOK)["on"])
        page.click("#focus")
        s = page.evaluate(LOOK)
        self.assertFalse(s["on"])
        self.assertTrue(s["folds"]["why"])  # the new Why these, opened again
        self.assertEqual(self.posts, [])

    def test_a_fold_shut_when_focus_came_on_stays_shut_after_its_card_is_redrawn(self):
        page = self.go()
        page.click("#focus")  # Why these was shut
        page.evaluate("""() => { const c = D.board.cards.find(c => c.key === 'do_next');
                          c.html += ' '; D.version += 1; draw(); }""")
        page.click("#focus")
        self.assertFalse(page.evaluate(LOOK)["folds"]["why"])

    def test_it_sends_nothing_however_it_is_used(self):
        page = self.go()
        for _ in range(3):
            page.click("#focus")
            page.keyboard.press(KEYS["focus"])
        page.evaluate(AT, 14.0)
        page.evaluate(AT, 15.0)
        page.reload()
        page.wait_for_selector("#grid > [data-key=loop] details[data-fold]", state="attached", timeout=20000)
        self.assertEqual(self.posts, [])  # no loop, KEATS, game mode, suggestion or task runner request


if __name__ == "__main__":
    unittest.main()
