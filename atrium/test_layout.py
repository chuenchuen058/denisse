"""python -m unittest atrium.test_layout -v

Too much blank space on the hub (atrium/ROADMAP.md, Chuen 25 Nov 2026: "too much blank stuff in
the hub"). Seen at 1280x665 in Focus mode: a Do next card the page's width holding one task, a
Today card stretched to the height of the Needs a look card beside it while holding one line, a
right third of the grid left empty, stat tiles saying nothing while Orchestra is paused (and not
counting the Claude Code loops that were running), and a horizontal scrollbar.

Now (config "live" -> "board" -> "layout", app.js pack): every card is as tall as what it holds and
the grid packs (dense, in rows of row_px); Do next spans one column a task; a card with little text
narrows; the grid has no more columns than the cards on show need; the stat tiles that would say
nothing collapse into one line, and a tile counts the running loops. Board checks build the page;
the browser checks (Playwright with the installed Edge, skipped when there is none) open the real
page at 1280x665, 1920x1080 and 844x390, in light and dark, normal and Focus, and measure it.
Each is saved as a screenshot in .review/hub/shots/ (git-ignored; ATRIUM_SHOTS=<dir> or =off).
Temp .review, temp vault, a temp loop repo, a fixed clock; no real loop, no network."""
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from atrium import board
from atrium.test_board import BOARD
from atrium.test_live import w
from atrium.test_compact import BrowserBase, Fixture, browser, tearDownModule as _close  # noqa: F401 -- browser shared

HERE = Path(__file__).resolve().parent
DEFAULTS = json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8"))["live"]["board"]
LAY = BOARD["layout"]
SIZES = [(1280, 665), (1920, 1080), (844, 390)]
RULES = {"empty", "zero", "paused_zero"}
SHOTS = HERE.parent / ".review" / "hub" / "shots"  # git-ignored; ATRIUM_SHOTS=<dir> elsewhere, =off for none


def tearDownModule():
    _close()


def rings(page: str) -> str:
    return page.split('id="rings"', 1)[1].split('id="grid"', 1)[0]


class ConfigTest(unittest.TestCase):
    def test_the_defaults_file_has_the_same_layout(self):
        self.assertEqual({k: v for k, v in LAY.items() if not k.startswith("_")},
                         {k: v for k, v in DEFAULTS["layout"].items() if not k.startswith("_")})  # "_" = notes

    def test_every_width_name_has_columns_and_every_rule_is_known(self):
        names = set(BOARD["compact"]["widths"]) | {LAY["default_width"]}
        self.assertEqual(set(LAY["columns"]), names)
        self.assertEqual(set(LAY["rings"]["columns"]), names)
        self.assertTrue(all(isinstance(n, int) and n > 0 for n in LAY["columns"].values()))
        self.assertTrue(set(LAY["count"]) | set(LAY["light"]["except"]) <= {c["id"] for c in BOARD["cards"]})
        for r in BOARD["rings"]:
            self.assertLessEqual(set(r.get("quiet") or []), RULES, r["key"])

    def test_no_span_or_row_size_is_written_in_the_stylesheet_or_the_script(self):
        js = (HERE / BOARD_PAGE / "app.js").read_text(encoding="utf-8")
        pack = js.split("function pack()", 1)[1].split("\n}\n", 1)[0]
        self.assertIsNone(re.search(r"span \d|\d+px|repeat\(\d", pack))


BOARD_PAGE = json.loads((HERE / "config.json").read_text(encoding="utf-8"))["live"]["page_dir"]


class TilesTest(Fixture):
    def paused(self):
        w(self.review, BOARD["idle"]["control_file"], json.dumps({"paused": True, "paused_at": self.now.isoformat()}))

    def test_a_running_loop_is_counted_on_its_own_tile(self):
        r = rings(self.page())
        self.assertIn('data-ring="loops"', r)
        loops = next(x for x in BOARD["rings"] if x["key"] == "loops")
        tile = r.split('data-ring="loops"', 1)[1].split('data-ring', 1)[0]
        self.assertIn(f'<div class="v">{loops["value"].format(v=2, m=2)}</div>', tile)  # both fixture loops build

    def test_while_orchestra_is_paused_the_tiles_that_say_nothing_are_one_line(self):
        self.paused()
        figures = {"pass": (0, 0), "slots": (0, 3), "ready": (3, 3), "spend": (0, 5), "loops": (2, 2)}
        with mock.patch.object(board, "_ring_figures", return_value=figures):
            r = rings(self.page())
        quiet = re.search(r'<div class="rg-quiet"[^>]*data-span="(\d+)"><span class="sd idle"></span><span class="t">([^<]*)</span>', r)
        self.assertIsNotNone(quiet, r)
        self.assertEqual(int(quiet.group(1)), LAY["rings"]["quiet_span"])
        line = quiet.group(2)
        self.assertTrue(line.startswith("Orchestra is paused"), line)  # the lead: why
        self.assertIn(BOARD["rings"][0]["empty"], line)
        slots = next(x for x in BOARD["rings"] if x["key"] == "slots")
        self.assertIn(LAY["rings"]["text"].format(value=slots["value"].format(v=0, m=3), label=slots["label"]), line)
        for key in ("pass", "slots", "spend"):
            self.assertNotIn(f'data-ring="{key}"', r)
        self.assertIn('data-ring="loops"', r)  # what does say something stays a tile
        self.assertIn('data-ring="ready"', r)

    def test_a_zero_while_running_is_still_a_tile(self):
        figures = {"pass": (1, 2), "slots": (0, 3), "ready": (3, 3), "spend": (0, 5), "loops": (0, 2)}
        with mock.patch.object(board, "_ring_figures", return_value=figures):
            r = rings(self.page())
        for key in ("slots", "spend", "loops"):
            self.assertIn(f'data-ring="{key}"', r)  # nothing counted, but Orchestra is not paused
        self.assertNotIn("rg-quiet", r)

    def test_without_quiet_rules_every_tile_is_drawn(self):
        self.edit(lambda live: live["board"].update(rings=[{k: v for k, v in r.items() if k != "quiet"} for r in BOARD["rings"]]))
        self.paused()
        r = rings(self.page())
        self.assertEqual(re.findall(r'data-ring="(\w+)"', r), [x["key"] for x in BOARD["rings"]])
        self.assertNotIn("rg-quiet", r)

    def test_an_unreadable_loop_list_says_so_on_its_tile(self):
        from atrium import loop
        with mock.patch.object(loop, "status", side_effect=OSError("locked")):
            r = rings(self.page())
        loops = next(x for x in BOARD["rings"] if x["key"] == "loops")
        self.assertIn(loops["cant"], r)

    def test_the_layout_goes_to_the_page_and_off_sends_none(self):
        b = self.live.collect()["board"]
        self.assertEqual(b["layout"], {k: v for k, v in LAY.items() if k in board.LAYOUT_PAGE_KEYS})
        self.edit(lambda live: live["board"]["layout"].update(on=False))
        self.assertEqual(self.live.collect()["board"]["layout"], {})

    def test_an_older_config_gets_the_defaults(self):
        self.edit(lambda live: live["board"].pop("layout"))
        self.assertEqual(self.live.collect()["board"]["layout"]["columns"], DEFAULTS["layout"]["columns"])


# What a check measures, in one call: the scroll width, each card's box against what it holds,
# the grid's columns and which of them a card covers, and the spans.
MEASURE = """() => {
  const grid = document.getElementById('grid'), gs = getComputedStyle(grid), px = parseFloat;
  const cards = [...grid.children].filter(el => el.getClientRects().length);
  const boxes = cards.map(el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    let bottom = r.top + px(s.borderTopWidth) + px(s.paddingTop);
    for (const k of el.children) if (k.getClientRects().length && getComputedStyle(k).position !== 'absolute')
      bottom = Math.max(bottom, k.getBoundingClientRect().bottom + (px(getComputedStyle(k).marginBottom) || 0));
    const need = Math.max(bottom - r.top + px(s.paddingBottom) + px(s.borderBottomWidth), px(s.minHeight) || 0);
    return {key: el.dataset.key, left: r.left, right: r.right, height: r.height, extra: r.height - need,
            span: s.gridColumnStart};
  });
  const widths = gs.gridTemplateColumns.split(' ').map(px), gap = px(gs.columnGap) || 0;
  let x = grid.getBoundingClientRect().left + px(gs.paddingLeft);
  const empty = [];
  widths.forEach((cw, i) => { const mid = x + cw / 2; if (!boxes.some(b => b.left < mid && b.right > mid)) empty.push(i); x += cw + gap; });
  const wide = [...document.querySelectorAll('body *')].filter(el => el.getBoundingClientRect().right > innerWidth + 1
    && getComputedStyle(el).position !== 'fixed' && !el.closest('#drawer')).map(el => el.className || el.tagName).slice(0, 5);
  return {scroll: document.documentElement.scrollWidth, inner: innerWidth, cols: widths.length, empty, boxes, wide,
          packed: grid.classList.contains('packed'), focus: document.documentElement.hasAttribute('data-focus')};
}"""
FOCUS_ON = "try { localStorage.setItem(%s, JSON.stringify({on: true, until: 4102444800000, to_h: 24, day: ''})); } catch (e) {}"


class PackTest(BrowserBase):
    def view(self, width, height, theme, focus):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.add_init_script(f"try {{ localStorage.setItem({json.dumps(BOARD['theme_storage_key'])}, {json.dumps(theme)}); }} catch (e) {{}}"
                             + (FOCUS_ON % json.dumps(BOARD["focus"]["storage_key"]) if focus else ""))
        page.goto(self.base + "?once")
        page.wait_for_selector("#grid.packed > [data-key=today]", timeout=20000)
        page.wait_for_timeout(100)  # a ResizeObserver round
        return page

    def test_every_size_theme_and_mode_packs_without_blank_columns_stretched_cards_or_sideways_scroll(self):
        shots = os.environ.get("ATRIUM_SHOTS", str(SHOTS))
        shots = "" if shots == "off" else shots
        for width, height in SIZES:
            for theme in BOARD["theme_cycle"]:
                for focus in (False, True):
                    with self.subTest(size=(width, height), theme=theme, focus=focus):
                        page = self.view(width, height, theme, focus)
                        m = page.evaluate(MEASURE)
                        self.assertTrue(m["packed"])
                        self.assertEqual(m["focus"], focus)
                        self.assertLessEqual(m["scroll"], m["inner"], m["wide"])
                        self.assertEqual(m["empty"], [], m["boxes"])
                        tall = [(b["key"], round(b["extra"])) for b in m["boxes"] if b["extra"] > 2]
                        self.assertEqual(tall, [])
                        if focus:
                            self.assertEqual({b["key"] for b in m["boxes"]}, set(BOARD["focus"]["cards"]))
                        if shots:
                            Path(shots).mkdir(parents=True, exist_ok=True)
                            page.screenshot(path=str(Path(shots) / f"{width}x{height}-{theme}-{'focus' if focus else 'normal'}.png"),
                                            full_page=True)
                        page.close()

    def test_a_tip_at_the_right_edge_hangs_from_the_right(self):
        page = self.view(1280, 665, "light", False)
        ends = page.evaluate("[...document.querySelectorAll('[data-tip]')].filter(el => el.hasAttribute('data-tip-end')).length")
        self.assertGreater(ends, 0)  # the last stat tile's, at least: the one that made the page scroll
        page.hover("[data-tip][data-tip-end]")
        page.wait_for_timeout(int(re.sub(r"\D", "", BOARD["interactive"].get("vars", {}).get("tip-wait", "0")) or 0) + 400)
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 1280)

    def spans(self, page):
        return {b["key"]: b["span"] for b in page.evaluate(MEASURE)["boxes"]}

    def test_do_next_spans_one_column_a_task(self):
        page = self.view(1280, 665, "light", False)
        n = page.evaluate("document.querySelectorAll('#grid > [data-key=do_next] ul.do-next > li').length")
        c = LAY["count"]["do_next"]
        want = min(max(n * c["per"], c["min"]), c["max"], LAY["columns"][LAY["default_width"]])
        self.assertEqual(self.spans(page)["do_next"], f"span {want}")
        # one task left: one column, its list one wide
        page.evaluate("""() => { const c = D.board.cards.find(c => c.key === 'do_next'), d = document.createElement('div');
          d.innerHTML = c.html; const li = d.querySelectorAll('ul.do-next > li'); for (let i = 1; i < li.length; i++) li[i].remove();
          c.html = d.innerHTML; draw(); }""")
        self.assertEqual(self.spans(page)["do_next"], "span 1")
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('ul.do-next')).gridTemplateColumns.split(' ').length"), 1)

    def test_a_card_saying_one_short_line_narrows_and_a_full_one_keeps_its_span(self):
        page = self.view(1280, 665, "light", False)
        before = self.spans(page)
        page.evaluate("""() => { const c = D.board.cards.find(c => c.key === 'today');
          c.html = c.html.split('</h3>')[0] + '</h3><div class="none">Orchestra is paused since 14:02 · no runs today</div>'; draw(); }""")
        page.wait_for_timeout(50)
        self.assertEqual(self.spans(page)["today"], f"span {LAY['light']['span']}")
        self.assertEqual(self.spans(page)["tree"], before["tree"])  # except: keeps its span

    def test_a_card_that_grows_is_packed_again(self):
        page = self.view(1280, 665, "light", False)
        rows = lambda: page.evaluate("getComputedStyle(document.querySelector('#grid > [data-key=needs_look]')).gridRowStart")  # noqa: E731
        was = rows()
        page.evaluate("document.querySelector('#grid > [data-key=needs_look]').insertAdjacentHTML('beforeend', '<div style=\"height:200px\"></div>')")
        page.wait_for_function(f"getComputedStyle(document.querySelector('#grid > [data-key=needs_look]')).gridRowStart !== {json.dumps(was)}")
        self.assertGreater(int(rows().split()[1]), int(was.split()[1]))

    def test_off_in_the_config_is_the_grid_as_it_was(self):
        self.edit(lambda live: live["board"]["layout"].update(on=False))
        page = self.browser.new_page(viewport={"width": 1280, "height": 665})
        self.addCleanup(page.close)
        page.goto(self.base + "?once")
        page.wait_for_selector("#grid > [data-key=today]", timeout=20000)
        self.assertFalse(page.evaluate("document.getElementById('grid').classList.contains('packed')"))
        self.assertEqual(page.evaluate("document.getElementById('grid').style.gridTemplateColumns"), "")


if __name__ == "__main__":
    unittest.main()
