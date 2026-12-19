"""The section tabs ("live" -> "board" -> "tabs"): the config block reaches the page, every card is in
one panel, and in the browser a tab shows its own cards, hides the rest and is remembered.

Run: python -m unittest atrium.test_tabs
"""
from __future__ import annotations

import json
import unittest

from atrium.test_board import BOARD
from atrium.test_compact import BrowserBase, Fixture, tearDownModule as _close_browser  # noqa: F401

TABS = BOARD["tabs"]


def tabs_on(live):
    live["board"]["tabs"]["on"] = True


class ConfigTest(unittest.TestCase):
    def test_every_panel_card_is_a_card_and_no_card_is_in_two_panels(self):
        cards = [c for p in TABS["panels"] for c in p["cards"]]
        self.assertEqual(len(cards), len(set(cards)))
        ids = {c["id"] for c in BOARD["cards"]}
        self.assertTrue({c for c in cards if not c.startswith("lane:")} <= ids, set(cards) - ids)

    def test_default_and_other_are_panels(self):
        keys = [p["key"] for p in TABS["panels"]]
        self.assertIn(TABS["default"], keys)
        self.assertIn(TABS["other"], keys)
        self.assertTrue(set(TABS["rings_on"]) <= set(keys))


class PayloadTest(Fixture):
    def test_the_board_sends_the_tabs_block(self):
        self.edit(tabs_on)
        t = self.live.collect()["board"]["tabs"]
        self.assertTrue(t["on"])
        self.assertEqual([p["key"] for p in t["panels"]], [p["key"] for p in TABS["panels"]])


class BrowserTest(BrowserBase):
    def setUp(self):
        super().setUp()
        self.edit(tabs_on)

    def shown(self, page, key):
        return page.evaluate("k => { const el = document.querySelector(`#grid > [data-key=\"${k}\"]`);"
                             " return !!el && el.getBoundingClientRect().height > 0; }", key)

    def test_a_tab_shows_its_cards_and_is_remembered(self):
        page = self.browser.new_page(viewport={"width": 1280, "height": 800})
        self.addCleanup(page.close)
        page.goto(self.base + "?once")
        page.wait_for_selector("#tabs [data-tab]", timeout=20000)
        first = next(p for p in TABS["panels"] if p["key"] == TABS["default"])
        work = next(p for p in TABS["panels"] if p["key"] != TABS["default"] and "loop" in p["cards"])
        self.assertTrue(self.shown(page, "do_next") or "do_next" not in first["cards"])
        self.assertFalse(self.shown(page, "loop"))
        page.click(f'#tabs [data-tab="{work["key"]}"]')
        page.wait_for_selector("#grid > [data-key=loop]", state="visible", timeout=5000)
        self.assertFalse(self.shown(page, "do_next"))
        self.assertEqual(page.get_attribute(f'#tabs [data-tab="{work["key"]}"]', "aria-selected"), "true")
        self.assertEqual(page.evaluate(f"localStorage.getItem({json.dumps(TABS['storage_key'])})"), work["key"])
        page.reload()
        page.wait_for_selector("#grid > [data-key=loop]", state="visible", timeout=20000)


if __name__ == "__main__":
    unittest.main()
