"""python -m unittest atrium.test_compact -v

The compact phone view (atrium/ROADMAP.md "Add a compact phone view", Codex review 20 Nov 2026):
the page's breakpoints are config values ("live" -> "board" -> "compact" -> "widths", once fixed
900px / 560px media queries in style.css); at the compact_at width the needs-you items, project
progress and loop controls come first, and the action logs and finished lists are disclosures
(board.fold) that stay shut until opened, remembered across redraws and reloads. The browser
checks open the real page (Playwright with the installed Edge, skipped when there is none) at the
configured narrow widths in every theme: no horizontal page scroll with long names, controls a
finger can press, folds across a redraw, a reload and a resize, and reduced motion.
Temp .review, temp vault, a temp loop repo, a fixed clock; no real loop, no network."""
import html
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from atrium import board
from atrium.test_board import BOARD, SHIPPED, fixture, section
from atrium.test_loop import BUILDING, Base as LoopBase

HERE = Path(__file__).resolve().parent
PAGE = HERE / SHIPPED["live"]["page_dir"]
DEFAULTS = json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8"))["live"]["board"]["compact"]
CX = BOARD["compact"]
LONG = "Steal a Specimen with an extraordinarily long project name that never fits on one phone line"
LONG_WORD = "Supercalifragilisticexpialidociousprojectnamewithoutanyspaces"
CHANNEL = "msedge"  # the browser on this laptop (Playwright's own Chromium is not downloaded)
# Every page here is on 127.0.0.1. Without this Edge looks for a proxy (Windows' "automatically
# detect settings") before the first request of each new page: 0.9 s a page, measured 26 Nov 2026,
# and most of the browser checks' time (one check opens 18 pages).
LAUNCH_ARGS = ["--no-proxy-server"]


def items(done=3, todo=2):
    return {"error": None, "why": "", "items": [{"title": f"Finished item {i}", "status": "done", "text": ""} for i in range(done)]
            + [{"title": f"Open item {i}", "status": "todo", "text": ""} for i in range(todo)]}


class Fixture(LoopBase):
    """The fixture board, a running loop with its last actions, and two projects with long names."""

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        self.log(BUILDING)
        self.session()
        self.loops(self.demo(name=LONG), self.demo(key="other", name=LONG_WORD))
        self.edit(lambda live: live["board"]["roadmaps"].update(projects=[
            {"key": "long", "name": LONG, "roadmap": "x/ROADMAP.md"},
            {"key": "word", "name": LONG_WORD, "roadmap": "y/ROADMAP.md"}]))
        p = mock.patch.object(board, "read_roadmap", return_value=items())
        p.start()
        self.addCleanup(p.stop)


class ConfigTest(unittest.TestCase):
    def test_the_defaults_file_has_the_same_keys(self):
        self.assertEqual({k for k in CX if not k.startswith("_")}, set(DEFAULTS))
        for k in ("widths", "folds", "vars", "words", "first", "compact_at", "storage_key"):
            self.assertEqual(CX[k], DEFAULTS[k], k)

    def test_the_widths_rise_and_compact_at_is_one_of_them(self):
        self.assertIn(CX["compact_at"], CX["widths"])
        self.assertTrue(all(isinstance(v, int) and v > 0 for v in CX["widths"].values()))
        self.assertTrue(set(CX["first"]) <= {c["id"] for c in BOARD["cards"]})

    def test_the_stylesheet_writes_no_breakpoint_of_its_own(self):
        css = re.sub(r"/\*.*?\*/", "", (PAGE / "style.css").read_text(encoding="utf-8"), flags=re.S)
        self.assertIsNone(re.search(r"@media[^{]*width", css))
        for name in CX["widths"]:  # every configured width is laid out by name
            self.assertIn(f"[data-width~={name}]", css)
        self.assertIn("[data-compact]", css)
        self.assertIn("var(--cx-tap)", css)
        js = (PAGE / "app.js").read_text(encoding="utf-8")
        self.assertIn("b.compact.vars", js)
        self.assertIn("c.compact_at", js)


class BoardTest(Fixture):
    def test_the_board_sends_the_compact_block(self):
        b = self.live.collect()["board"]
        self.assertEqual(b["compact"], {k: CX[k] for k in ("widths", "compact_at", "first", "storage_key", "vars")})

    def test_the_action_logs_and_the_done_list_are_folds_rendered_open(self):
        page = self.page()
        loop_card = section(page, "loop")
        self.assertIn('<details class="fold" data-fold="loop-actions:demo" open><summary class="mh">', loop_card)
        self.assertIn('data-fold="loop-actions:other"', loop_card)
        self.assertEqual(loop_card.count('<div class="lg">'), 2 * BOARD["loop"]["max_actions"])  # inside the fold
        act = section(page, "activity")
        n = act.count("<li>")
        self.assertIn(f'<details class="fold bare" data-fold="activity" open><summary class="mh">'
                      f'{html.escape(CX["words"]["activity"].format(n=n))}</summary><ul id="feed">', act)
        proj = section(page, "roadmaps")
        self.assertIn('data-fold="roadmap:long:done"', proj)
        self.assertNotIn('data-fold="roadmap:long:todo"', proj)  # up next is no finished list
        done = next(l for l in BOARD["roadmaps"]["lists"] if l["status"] == "done")
        head = BOARD["roadmaps"]["words"]["list_head"].format(label=done["label"], n=3)
        self.assertIn(f'<summary class="mh">{html.escape(head)}</summary>', proj)

    def test_folds_off_in_the_config_is_the_page_as_it_was(self):
        self.edit(lambda live: live["board"].update(compact={"folds": {"activity": False, "loop_actions": False, "lists": []}}))
        page = self.page()
        self.assertNotIn("data-fold", page)
        self.assertIn('<ul id="feed">', section(page, "activity"))
        self.assertIn('<div class="mh">', section(page, "loop"))

    def test_a_config_without_the_block_gets_the_defaults(self):
        self.edit(lambda live: live["board"].pop("compact"))
        self.assertEqual(self.live.collect()["board"]["compact"]["widths"], DEFAULTS["widths"])
        self.assertIn("data-fold", section(self.page(), "loop"))


try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

_PW = {"pw": None, "browser": None, "why": "playwright is not installed" if sync_playwright is None else ""}


def browser():
    """One browser for the whole module (the installed Edge), or None with the reason."""
    if _PW["browser"] is None and not _PW["why"]:
        try:
            _PW["pw"] = sync_playwright().start()
            _PW["browser"] = _PW["pw"].chromium.launch(channel=CHANNEL, args=LAUNCH_ARGS)
        except Exception as exc:  # noqa: BLE001 -- no browser here: the checks skip, saying why
            _PW["why"] = f"no {CHANNEL} browser for Playwright: {type(exc).__name__}"
    return _PW["browser"]


def tearDownModule():
    if _PW["browser"] is not None:
        _PW["browser"].close()
    if _PW["pw"] is not None:
        _PW["pw"].stop()
    _PW["browser"] = _PW["pw"] = None  # another module's browser checks (test_interact) start a fresh one


# What a check measures on the page, in one call: the widths, card order, folds, overflow, touch sizes.
MEASURE = """() => {
  const r = el => el.getBoundingClientRect(), root = document.documentElement;
  const top = key => { const el = document.querySelector(`#grid > [data-key="${key}"]`); return el ? r(el).top : null; };
  const wide = [...document.querySelectorAll("body *")].filter(el => {
    const b = r(el); return b.width && getComputedStyle(el).visibility !== "hidden" && b.right > innerWidth + 1;
  }).map(el => el.className || el.tagName).slice(0, 5);
  const taps = [...document.querySelectorAll("button, summary, .q")].filter(el => r(el).height > 0)
    .map(el => [el.textContent.trim().slice(0, 30), r(el).height]);
  return {width: root.dataset.width, compact: root.hasAttribute("data-compact"),
          scroll: root.scrollWidth, inner: innerWidth, wide,
          tops: Object.fromEntries(["needs_look", "roadmaps", "loop", "do_next", "today"].map(k => [k, top(k)])),
          folds: Object.fromEntries([...document.querySelectorAll("details[data-fold]")].map(d => [d.dataset.fold, d.open])),
          names: [...document.querySelectorAll(".pn")].map(el => [el.scrollWidth, el.clientWidth, r(el).right]),
          taps};
}"""


class BrowserBase(Fixture):
    def setUp(self):
        super().setUp()
        self.browser = browser()
        if self.browser is None:
            self.skipTest(_PW["why"])
        srv = self.serve()
        self.base = "http://%s:%d/" % srv.server_address[:2]

    def open(self, width, theme=None, motion="no-preference", height=800):
        page = self.browser.new_page(viewport={"width": width, "height": height}, reduced_motion=motion,
                                     has_touch=True)
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        if theme:
            page.add_init_script(f"try {{ localStorage.setItem({json.dumps(BOARD['theme_storage_key'])}, {json.dumps(theme)}); }} catch (e) {{}}")
        page.goto(self.base + "?once")
        page.wait_for_selector("#grid > [data-key=loop] details[data-fold]", timeout=20000)
        return page

    @staticmethod
    def names_for(width):
        return sorted(n for n, px in CX["widths"].items() if width <= px)


class NarrowWidthsTest(BrowserBase):
    def test_every_configured_width_in_every_theme_fits_without_scrolling_sideways(self):
        widths = sorted(set(CX["widths"].values())) + [320]
        for theme in BOARD["theme_cycle"]:
            for width in widths:
                with self.subTest(theme=theme, width=width):
                    page = self.open(width, theme)
                    m = page.evaluate(MEASURE)
                    self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), theme)
                    self.assertEqual(sorted(m["width"].split()), self.names_for(width))
                    self.assertLessEqual(m["scroll"], m["inner"], m["wide"])
                    self.assertEqual(m["wide"], [])
                    for scroll_w, client_w, right in m["names"]:  # a long project name wraps, it is not cut
                        self.assertLessEqual(right, width)
                        if m["compact"]:
                            self.assertLessEqual(scroll_w, client_w)
                    page.close()

    def test_compact_puts_needs_projects_and_loops_first_and_shuts_the_folds(self):
        phone = CX["widths"][CX["compact_at"]]
        m = self.open(phone).evaluate(MEASURE)
        self.assertTrue(m["compact"])
        t = m["tops"]
        self.assertLess(t["needs_look"], t["roadmaps"])
        self.assertLess(t["roadmaps"], t["loop"])
        self.assertLess(t["loop"], t["do_next"])  # before the card that is otherwise first
        self.assertTrue(m["folds"])
        self.assertFalse(any(m["folds"].values()), m["folds"])
        tap = float(CX["vars"]["tap"].removesuffix("px"))
        small = [(text, h) for text, h in m["taps"] if h < tap]
        self.assertEqual(small, [])

    def test_above_the_widths_the_page_is_as_it_was(self):
        wide = max(CX["widths"].values()) + 400
        page = self.open(wide)
        m = page.evaluate(MEASURE)
        self.assertEqual(m["width"], "")
        self.assertFalse(m["compact"])
        self.assertTrue(all(m["folds"].values()))
        self.assertLess(m["tops"]["do_next"], m["tops"]["loop"])  # the configured order: Do next first
        self.assertFalse(page.is_visible("[data-fold=activity] > summary"))  # its heading says it
        self.assertEqual(page.get_attribute("[data-fold='loop-actions:demo'] > summary", "tabindex"), "-1")
        page.click("[data-fold='loop-actions:demo'] > summary")  # a heading here, not a control
        self.assertTrue(page.evaluate("document.querySelector(\"[data-fold='loop-actions:demo']\").open"))


class FoldStateTest(BrowserBase):
    SEL = "[data-fold='loop-actions:demo']"

    def is_open(self, page):
        return page.evaluate(f"document.querySelector({json.dumps(self.SEL)}).open")

    def test_an_opened_fold_stays_open_through_a_redraw_a_reload_and_a_resize(self):
        phone = CX["widths"][CX["compact_at"]]
        page = self.open(phone)
        self.assertFalse(self.is_open(page))
        page.tap(self.SEL + " > summary")  # a finger
        self.assertTrue(self.is_open(page))
        # an update whose Loop card changed: the card's HTML is put in again, the fold stays open
        page.evaluate("() => { const c = D.board.cards.find(c => c.key === 'loop'); c.html += ' '; draw(); }")
        self.assertTrue(self.is_open(page))
        self.assertFalse(page.evaluate("document.querySelector(\"[data-fold='loop-actions:other']\").open"))
        page.reload()
        page.wait_for_selector(self.SEL)
        self.assertTrue(self.is_open(page))
        page.set_viewport_size({"width": max(CX["widths"].values()) + 400, "height": 800})
        page.wait_for_function("!document.documentElement.hasAttribute('data-compact')")  # the resize event's frame
        self.assertTrue(page.evaluate("document.querySelector(\"[data-fold='loop-actions:other']\").open"))
        page.set_viewport_size({"width": phone, "height": 800})
        page.wait_for_function("document.documentElement.hasAttribute('data-compact')")
        self.assertTrue(self.is_open(page))
        self.assertFalse(page.evaluate("document.querySelector(\"[data-fold='loop-actions:other']\").open"))
        page.click(self.SEL + " > summary")  # and shut again, by the keyboard's twin: a click
        self.assertFalse(self.is_open(page))
        page.reload()
        page.wait_for_selector(self.SEL)
        self.assertFalse(self.is_open(page))

    def test_a_fold_opens_from_the_keyboard(self):
        page = self.open(CX["widths"][CX["compact_at"]])
        page.focus("[data-fold=activity] > summary")
        page.keyboard.press("Enter")
        self.assertTrue(page.evaluate("document.querySelector('[data-fold=activity]').open"))

    def test_an_opened_project_row_survives_a_redraw_and_a_reload(self):
        page = self.open(CX["widths"][CX["compact_at"]])
        row = "[data-open='roadmap:long']"
        page.tap(row + " .ph")
        self.assertIn("open", page.get_attribute(row, "class"))
        page.evaluate("() => { const c = D.board.cards.find(c => c.key === 'roadmaps'); c.html += ' '; draw(); }")
        self.assertIn("open", page.get_attribute(row, "class"))
        page.reload()
        page.wait_for_selector(row)
        self.assertIn("open", page.get_attribute(row, "class"))
        self.assertEqual(page.get_attribute(row, "aria-expanded"), "true")

    def test_the_filter_highlight_sits_on_a_wrapped_segment(self):
        page = self.open(320, motion="reduce")  # the highlight glides otherwise: measured where it lands
        segs = page.query_selector_all("[data-seg]")
        last = segs[-1]
        last.tap()
        box = page.evaluate("""() => {
          const on = document.querySelector('[data-seg].on'), pill = document.querySelector('.seg .slide');
          const p = pill.getBoundingClientRect(), b = on.getBoundingClientRect();
          const ins = getComputedStyle(pill).clipPath.match(/inset\\(([^r]+)/)[1].trim().split(/\\s+/).map(parseFloat);
          return {top: p.top + ins[0] - b.top, left: p.left + ins[3] - b.left, wrapped: b.top > segs0()};
          function segs0() { return document.querySelector('[data-seg]').getBoundingClientRect().top; }
        }""")
        self.assertAlmostEqual(box["top"], 0, delta=1)
        self.assertAlmostEqual(box["left"], 0, delta=1)
        self.assertTrue(box["wrapped"])  # at 320px the segments do wrap: the case the four-sided clip is for


class ReducedMotionTest(BrowserBase):
    def test_nothing_moves_in_compact_under_reduced_motion(self):
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                page = self.open(CX["widths"][CX["compact_at"]], theme, motion="reduce")
                page.tap("[data-fold=activity] > summary")
                moving = page.evaluate("""() => [...document.querySelectorAll('body *')].filter(el => {
                  const s = getComputedStyle(el), a = getComputedStyle(el, '::after');
                  const on = v => v.split(',').some(t => parseFloat(t) > 0);
                  return on(s.transitionDuration) || on(s.animationDuration) || on(a.transitionDuration);
                }).map(el => el.className).slice(0, 5)""")
                self.assertEqual(moving, [])
                page.close()


if __name__ == "__main__":
    unittest.main()
