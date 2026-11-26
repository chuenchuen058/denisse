"""python -m unittest atrium.test_unslop2 -v

Unslop pass 2 (atrium/ROADMAP.md, Chuen 25 Nov 2026; unslop by Damir Sokolovsky, @heydamir,
CC BY 4.0; the audit is in atrium/SESSIONS.md). What it fixed on the page, each checked here:
the header's controls stay in one row (Keys sat alone under Focus at 1280px); a Do next source
link no longer takes the sources line's margin and hairline (it shares the class name .src); a
Today row's title keeps its words and the long source after it shortens first ("Delta" was cut
to "D..."); "why these?" has the page's chevron, not the browser's triangle; the stat rings use
an agent's colour only when they count that agent; the Needs a look card is a hairline of amber,
not an amber card. The sizes are config values ("look" -> "vars"; test_look checks none is
written in the stylesheet). Browser checks use the installed Edge (skipped when there is none)
at 1280x665, 1920x1080 and 844x390 in every theme, normal and Focus.
Temp .review, temp vault, a temp loop repo, a fixed clock; no real loop, no network."""
import json
import unittest

from atrium.test_board import BOARD
from atrium.test_compact import BrowserBase, tearDownModule as _close  # noqa: F401 -- browser shared
from atrium.test_layout import FOCUS_ON, SIZES

LOOK = BOARD["look"]["vars"]


def tearDownModule():
    _close()


class ConfigTest(unittest.TestCase):
    def test_a_ring_takes_an_agents_colour_only_when_it_counts_that_agent(self):
        laned = {r["key"]: r["colour"][5:] for r in BOARD["rings"] if r["colour"].startswith("lane:")}
        self.assertEqual(laned, {"loops": "claude"})  # the Claude Code loops; slots, ready, spend are no one agent's
        others = {r["colour"] for r in BOARD["rings"] if r["key"] not in laned and r["key"] != "pass"}
        self.assertEqual(len(others), 1, others)  # one accent for the rest

    def test_the_new_sizes_are_config_values(self):
        for k in ("hair", "nudge", "focus-w", "chev", "chev-stroke", "chev-drop", "dot-drop", "small-drop", "tip-w",
                  "head-min", "today-title-max", "lift", "lift-float", "lift-drawer", "alert-fill", "alert-edge"):
            self.assertIn(k, LOOK)
        self.assertLessEqual(float(LOOK["alert-fill"].rstrip("%")), 8)  # a tint, not a washed card


# One call: the header row's tops, each Today title against its box, the Do next source against its
# time pill, and the why-these chevron.
MEASURE = """() => {
  const r = el => el.getBoundingClientRect(), cs = (el, p) => getComputedStyle(el, p);
  const right = document.querySelector('.top .right');
  const tops = right ? [...right.children].filter(el => el.getClientRects().length).map(el => Math.round(r(el).top)) : [];
  const today = [...document.querySelectorAll('#grid > [data-key=today] li .t')].filter(el => el.getClientRects().length)
    .map(el => ({text: el.textContent, cut: el.scrollWidth > el.clientWidth + 1, w: r(el).width, row: r(el.closest('li')).width}));
  const src = [...document.querySelectorAll('.do-next .meta .src')].map(el => {
    const pill = el.parentElement.querySelector('.pill');
    return {border: cs(el).borderTopWidth, pad: cs(el).paddingTop, margin: cs(el).marginTop,
            off: Math.abs((r(el).top + r(el).bottom) / 2 - (r(pill).top + r(pill).bottom) / 2)};
  });
  const why = document.querySelector('.why-these > summary');
  const title = document.querySelector('.top > div:first-child');
  return {tops, today, src, why: why && {list: cs(why).listStyleType, chev: cs(why, '::after').width},
          head: title && {title: r(title).height, h1: r(title.querySelector('h1')).bottom - r(title).top},
          scroll: document.documentElement.scrollWidth, inner: innerWidth};
}"""


class PageTest(BrowserBase):
    def view(self, width, height, theme, focus):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.add_init_script(f"try {{ localStorage.setItem({json.dumps(BOARD['theme_storage_key'])}, {json.dumps(theme)}); }} catch (e) {{}}"
                             + (FOCUS_ON % json.dumps(BOARD["focus"]["storage_key"]) if focus else ""))
        page.goto(self.base + "?once")
        page.wait_for_selector("#grid.packed > [data-key=today]", timeout=20000)
        page.wait_for_timeout(100)
        return page

    def test_every_size_theme_and_mode(self):
        cap = float(LOOK["today-title-max"].rstrip("%")) / 100
        for width, height in SIZES:
            for theme in BOARD["theme_cycle"]:
                for focus in (False, True):
                    with self.subTest(size=(width, height), theme=theme, focus=focus):
                        page = self.view(width, height, theme, focus)
                        m = page.evaluate(MEASURE)
                        page.close()
                        self.assertLessEqual(m["scroll"], m["inner"])
                        self.assertLessEqual(m["head"]["title"], m["head"]["h1"] + 1, m["head"])  # no blank under the title
                        if width >= BOARD["compact"]["widths"]["narrow"]:  # wide: the controls never split over two lines
                            self.assertEqual(len(set(m["tops"])), 1, m["tops"])
                        self.assertTrue(m["today"])
                        for t in m["today"]:  # a title is whole, or it has its full share of the row
                            self.assertTrue(not t["cut"] or t["w"] >= cap * t["row"] - 2, t)
                        self.assertTrue(m["src"])
                        for s in m["src"]:
                            self.assertEqual((s["border"], s["pad"], s["margin"]), ("0px", "0px", "0px"), s)
                            self.assertLessEqual(s["off"], 2, s)  # on the time's line
                        self.assertEqual(m["why"], {"list": "none", "chev": LOOK["chev"]})

    def test_the_header_row_goes_under_the_title_whole(self):
        # a window too narrow for title and controls side by side, above the narrow width
        page = self.view(BOARD["compact"]["widths"]["narrow"] + 40, 665, "light", True)
        m = page.evaluate(MEASURE)
        self.assertEqual(len(set(m["tops"])), 1, m["tops"])
        self.assertLessEqual(m["scroll"], m["inner"])


if __name__ == "__main__":
    unittest.main()
