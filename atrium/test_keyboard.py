"""python -m unittest atrium.test_keyboard -v

Keyboard-only use of the live page (atrium/ROADMAP.md "Complete keyboard navigation", Codex
review 20 Nov 2026): task rows and hot.md bullets are reached by Tab and pressed by the
configured activate keys (a bullet still asks first), the Keys button and keys.help open the
keyboard help in the drawer, the open drawer is a dialog that keeps Tab inside it and gives focus
back on close, no shortcut fires while typing in an editable field, and a live update that
redraws a card or the header keeps the focused control focused. Every key, selector and word:
atrium/config.json "live" -> "board" -> "interactive" ("keys", "keyboard"). The browser checks
use the installed Edge through Playwright and skip without it. Temp .review and vault, no network."""
import unittest
from pathlib import Path

from atrium import interact
from atrium.test_board import BOARD
from atrium.test_compact import BrowserBase, Fixture, tearDownModule as _close_browser

IX = BOARD["interactive"]
KB = IX["keyboard"]
KEYS = IX["keys"]
WIDE = 1400


def tearDownModule():
    _close_browser()


class ConfigTest(unittest.TestCase):
    def test_the_keyboard_block_is_complete(self):
        for k in ("rows", "native", "editable", "activate", "cycle", "focusable", "scopes", "ids",
                  "button", "key_names", "words", "help"):
            self.assertIn(k, KB, k)
        self.assertIn("help", KEYS)
        for row in KB["help"]:
            self.assertTrue(row.get("keys") or row["key"] in KEYS or row["key"] in ("activate", "gamemode"), row)

    def test_the_page_names_no_key_or_word_of_its_own(self):
        js = (Path(__file__).resolve().parent / "live_page" / "app.js").read_text(encoding="utf-8")
        for k in ('"Tab"', '"Enter"', '"?"', "[data-task]"):
            self.assertNotIn(k, js, k)
        for text in [r["text"] for r in KB["help"]] + list(KB["words"].values()) + list(KB["button"].values()):
            if len(text) > 5:
                self.assertNotIn(text, js, text)
        for needle in ("kb.rows", "kb.activate", "kb.cycle", "kb.native", "kb.scopes", "kb.ids", "KB().focusable", "KB().editable"):
            self.assertIn(needle, js, needle)


class HtmlTest(Fixture):
    def test_the_header_has_the_keys_button_and_the_page_gets_the_block(self):
        top = self.live.collect()["board"]["header"]
        self.assertIn('id="keyhelp"', top)
        self.assertIn(f'aria-keyshortcuts="{KEYS["help"]}"', top)
        self.assertIn(f'>{KB["button"]["label"]}</button>', top)
        kb = self.live.collect()["board"]["ix"]["keyboard"]
        self.assertNotIn("button", kb)  # the header has it; the page does not need it
        self.assertEqual(kb["rows"], KB["rows"])
        self.assertEqual(kb["help"], KB["help"])

    def test_a_config_without_the_block_still_works(self):
        self.edit(lambda live: live["board"]["interactive"].pop("keyboard"))
        b = self.live.collect()["board"]
        self.assertEqual(b["ix"]["keyboard"], {})
        self.assertNotIn('id="keyhelp"', b["header"])
        self.assertEqual(interact.help_button(), "")


FOCUS = """() => { const a = document.activeElement;
  return {tag: a.tagName, id: a.id, task: a.dataset.task || null, open: a.dataset.open || null, key: a.dataset.key || null,
          inDrawer: !!a.closest('#drawer'), cls: a.className}; }"""


class KeyboardBrowserTest(BrowserBase):
    def go(self):
        page = self.open(WIDE)
        page.evaluate("() => document.activeElement && document.activeElement.blur()")
        return page

    def tab_to(self, page, test, limit=400, back=False):
        """Tab (Shift+Tab with back) until the focused element passes test (a JS predicate on a)."""
        for _ in range(limit):
            page.keyboard.press(("Shift+" if back else "") + KB["cycle"])
            if page.evaluate(f"() => {{ const a = document.activeElement; return !!({test}); }}"):
                return page.evaluate(FOCUS)
        self.fail(f"Tab never reached {test}")

    def drawer_on(self, page):
        return page.evaluate("document.getElementById('drawer').classList.contains('on')")

    def test_a_task_row_opens_from_the_keyboard_alone(self):
        page = self.go()
        f = self.tab_to(page, "a.matches('.tree li[data-task]')")
        self.assertIsNotNone(f["task"])
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('role')"), "button")
        page.keyboard.press(KB["activate"][0])
        self.assertTrue(self.drawer_on(page))
        d = page.evaluate("""() => { const d = document.getElementById('drawer');
          return [d.getAttribute('role'), d.getAttribute('aria-modal'), d.getAttribute('aria-label'), document.getElementById('grid').inert,
                  document.getElementById('scrim').inert]; }""")
        self.assertEqual(d, ["dialog", "true", KB["words"]["drawer"], True, False])
        self.assertTrue(page.evaluate(FOCUS)["inDrawer"])
        page.wait_for_selector("#drawer .body:not(.none)")
        page.keyboard.press(KEYS["close"])
        self.assertFalse(self.drawer_on(page))
        self.assertEqual(page.evaluate(FOCUS)["task"], f["task"])  # back on the row it opened from
        self.assertFalse(page.evaluate("document.getElementById('grid').inert"))
        page.keyboard.press(KB["activate"][1])  # the other activate key (Space) does the same
        self.assertTrue(self.drawer_on(page))

    def test_tab_stays_inside_the_drawer_and_shift_tab_wraps(self):
        page = self.go()
        f = self.tab_to(page, "a.matches('.tree li[data-task]')")
        page.keyboard.press(KB["activate"][0])
        page.wait_for_selector("#drawer .body:not(.none)")
        n = page.evaluate(f"""() => [...document.querySelectorAll('#drawer :is({KB["focusable"]})')]
                               .filter(el => el.getClientRects().length).length""")
        self.assertGreaterEqual(n, 1)
        seen = []
        for _ in range(2 * n + 2):
            page.keyboard.press(KB["cycle"])
            s = page.evaluate(FOCUS)
            self.assertTrue(s["inDrawer"], s)
            seen.append(s["cls"] + s["tag"])
        page.keyboard.press(KEYS["close"])
        page.keyboard.press(KB["activate"][0])
        self.assertTrue(page.evaluate("document.activeElement.matches('#drawer .x')"))  # the first stop
        # the reopened body loads by fetch: let it land first, or links it adds after the Shift+Tab
        # move "the last stop" under the check (master 382a00cb, red under a loaded parallel run)
        page.wait_for_selector("#drawer .body:not(.none)")
        page.keyboard.press("Shift+" + KB["cycle"])
        self.assertTrue(page.evaluate("""() => { const all = [...document.querySelectorAll('#drawer :is(""" + KB["focusable"].replace('"', '\\"') + """)')]
                                                   .filter(el => el.getClientRects().length);
                                                 return document.activeElement === all[all.length - 1]; }"""))
        # a live update while it is open replaces the row it came from: closing finds the new one
        page.evaluate("() => { for (const c of D.board.cards) if (c.key === 'tree') c.html += ' '; draw(); }")
        self.assertTrue(page.evaluate(FOCUS)["inDrawer"])  # the redraw did not pull focus out
        page.click("#scrim")
        self.assertFalse(self.drawer_on(page))
        self.assertEqual(page.evaluate(FOCUS)["task"], f["task"])
        self.assertTrue(page.evaluate("document.activeElement.isConnected && document.activeElement.closest('.tree') !== null"))

    def test_the_help_lists_the_keys_from_the_button_or_its_key(self):
        page = self.go()
        page.keyboard.press(KEYS["help"])
        self.assertTrue(self.drawer_on(page))
        h = page.evaluate("""() => ({title: document.querySelector('#drawer h2').textContent,
                                     label: document.getElementById('drawer').getAttribute('aria-label'),
                                     caps: [...document.querySelectorAll('#drawer dt kbd')].map(k => k.textContent),
                                     rows: [...document.querySelectorAll('#drawer dd')].map(d => d.textContent)})""")
        self.assertEqual((h["title"], h["label"]), (KB["words"]["title"], KB["words"]["title"]))
        names = KB["key_names"]
        for k in (KEYS["theme"], KEYS["filter"], KEYS["close"], KEYS["help"], *KB["activate"]):
            self.assertIn(names.get(k, k), h["caps"])
        self.assertIn(next(r["text"] for r in KB["help"] if r.get("key") == "theme"), h["rows"])
        page.keyboard.press(KEYS["help"])  # the same key shuts it
        self.assertFalse(self.drawer_on(page))
        f = self.tab_to(page, "a.id === 'keyhelp'")
        self.assertEqual(f["id"], "keyhelp")
        page.keyboard.press(KB["activate"][0])  # the visible button, pressed from the keyboard
        self.assertTrue(self.drawer_on(page))
        page.keyboard.press(KEYS["close"])
        self.assertEqual(page.evaluate(FOCUS)["id"], "keyhelp")

    def test_no_shortcut_fires_in_an_editable_field(self):
        page = self.go()
        theme = page.evaluate("document.documentElement.dataset.theme")
        page.keyboard.press(KEYS["filter"])
        self.assertEqual(page.evaluate(FOCUS)["id"], "q")
        typed = KEYS["theme"] + KEYS["help"] + KEYS["filter"]
        page.keyboard.type(typed)
        self.assertEqual(page.input_value("#q"), typed)
        self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), theme)
        self.assertFalse(self.drawer_on(page))
        page.keyboard.press(KEYS["close"])  # Escape still clears the filter
        self.assertEqual(page.input_value("#q"), "")
        page.evaluate("""() => { const e = document.createElement('div'); e.id = 'ed'; e.contentEditable = 'true';
                                 document.getElementById('foot').after(e); e.focus(); }""")
        page.keyboard.type(KEYS["theme"] + KEYS["help"])
        self.assertEqual(page.evaluate("document.getElementById('ed').textContent"), KEYS["theme"] + KEYS["help"])
        self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), theme)
        self.assertFalse(self.drawer_on(page))
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press(KEYS["theme"])  # outside the field the key works
        self.assertNotEqual(page.evaluate("document.documentElement.dataset.theme"), theme)

    def test_a_redraw_keeps_the_focused_row_card_and_button(self):
        page = self.go()
        redraw = """() => { for (const c of D.board.cards) c.html += ' '; D.board.header += ' '; draw(); }"""
        f = self.tab_to(page, "a.matches('.tree li[data-task]')")
        old = page.evaluate_handle("document.activeElement")
        page.evaluate(redraw)
        self.assertEqual(page.evaluate(FOCUS)["task"], f["task"])
        self.assertFalse(page.evaluate("el => el.isConnected", old))  # a new element, focused again
        page.focus("#theme")
        page.evaluate(redraw)
        self.assertEqual(page.evaluate(FOCUS)["id"], "theme")
        page.focus("[data-key=roadmaps] [data-open]")
        want = page.evaluate(FOCUS)["open"]
        page.evaluate(redraw)
        self.assertEqual(page.evaluate(FOCUS)["open"], want)
        page.keyboard.press(KB["activate"][0])  # and it still opens from the keyboard
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('aria-expanded')"), "true")
        lane = page.evaluate("!!document.querySelector('[data-section=lane]')")
        if lane:
            page.focus("[data-section=lane]")
            page.evaluate(redraw)
            self.assertEqual(page.evaluate("document.activeElement.dataset.section"), "lane")
        # a row that the update removed takes focus nowhere else
        page.focus(".tree li[data-task]")
        page.evaluate("""() => { const c = D.board.cards.find(c => c.key === 'tree'), t = document.activeElement.dataset.task;
                                 c.html = c.html.split('data-task="' + t + '"').join('data-gone="' + t + '"'); draw(); }""")
        self.assertEqual(page.evaluate("document.activeElement.tagName"), "BODY")

    def test_a_bullet_still_asks_before_it_runs(self):
        page = self.go()
        page.evaluate("""() => { window.ran = [];
          D.run = D.run || {words: {confirm: 'Run {text}?', button: 'Run', started: 'ok', failed: 'no {why}'}, http_path: '/x', token: 't'};
          window.runPrompt = what => window.ran.push(what); draw(); }""")
        asked = []
        answer = {"ok": False}
        page.on("dialog", lambda d: (asked.append(d.message), d.accept() if answer["ok"] else d.dismiss()))
        f = self.tab_to(page, "a.matches('li[data-run]')")
        self.assertEqual(f["tag"], "LI")
        page.keyboard.press(KB["activate"][0])
        self.assertEqual(len(asked), 1)
        self.assertEqual(page.evaluate("window.ran.length"), 0)  # dismissed: nothing runs
        answer["ok"] = True
        page.keyboard.press(KB["activate"][1])
        self.assertEqual(len(asked), 2)
        self.assertEqual(page.evaluate("window.ran.length"), 1)
        self.assertFalse(self.drawer_on(page))


if __name__ == "__main__":
    unittest.main(verbosity=2)
