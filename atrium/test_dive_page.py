"""python -m unittest atrium.test_dive_page -v

The Dive page (atrium/ROADMAP.md "Dive page", Chuen 26 Nov 2026: "I want it in a website with
animations"): Don's dive, full screen, at /dive on the live server (atrium/dive.py page_html /
page_data; live_page/dive.html, dive.css, dive.js). Checked here: the page is not served while
the card (or the page alone) is off; it and today's dive answer only a loopback Host; its files
write no colour, timing or word of their own; and, in the installed Edge through Playwright
(skipped without it), a whole dive with a fake model: each mark straight after its answer with
its tier's creature, the gauge sinking and the sea darkening, a countdown that runs out, the last
screen, the one scored dive a day, the calm (reduced motion) path, and no text running off the
screen on a phone either way up or a laptop. A temp vault and a fake model only.

ATRIUM_DIVE_SHOTS=<folder> saves a frame of each step there (atrium/design/dive/ holds a set).
"""
import datetime as dt
import http.client
import json
import os
import pathlib
import re
import unittest
from unittest import mock

from atrium import dive, run_claude
from atrium.test_board import SHIPPED, read, strings
from atrium.test_compact import BrowserBase, Fixture, tearDownModule as _close_browser
from atrium.test_dive import DEFAULTS, HIDE, Setup, TK
from atrium.test_look import AA, contrast
from tutor import cards as tcards
from tutor import conf as tconf
from tutor import dive as tdive
from tutor.test_dive import MARKING, fake_model

HERE = pathlib.Path(__file__).resolve().parent
PAGE = HERE / SHIPPED["live"]["page_dir"]
PG = DEFAULTS["page"]
PW = PG["words"]
THEME = PG["themes"][PG["theme"]]
TIERS = TK["tiers"]
SHOTS = "ATRIUM_DIVE_SHOTS"  # the environment variable naming a folder for frames (atrium/design/dive_shots.py)
SIZES = {"laptop": (1280, 665), "phone-wide": (844, 390), "phone-tall": (390, 844)}  # the roadmap item's three
STALL_MS = 60_000  # a stall the whole-dive test sits through without it counting as "nobody could see it"
# what dive.js sets by itself as it runs: the water, the gauge, each bubble, the ring, a row's turn
SET_BY_SCRIPT = {"sea-top", "sea-bottom", "depth", "x", "y", "s", "ms", "delay", "sway", "o", "gone", "i"}
# the page's countdown clock (dive.js reads only Date.now for it) held still, then let go
HOLD_CLOCK = "() => { const t = Date.now(); window.realNow = Date.now; Date.now = () => t; }"
FREE_CLOCK = "() => { Date.now = window.realNow; }"


def tearDownModule():
    _close_browser()


def metres(n: int) -> str:
    return f"{n:,}"


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.html, self.css, self.js = ((PAGE / PG["file"]).with_suffix(s).read_text(encoding="utf-8")
                                        for s in (".html", ".css", ".js"))
        self.rules = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)

    def test_the_page_ships_with_the_card_which_is_off(self):
        self.assertIs(DEFAULTS["on"], False)
        self.assertIs(PG["on"], True)
        self.assertTrue(set(PG["send"]) <= set(PG))
        self.assertFalse({"file", "boot_mark", "path"} & set(PG["send"]))

    def test_no_colour_timing_or_word_is_written_in_the_page_files(self):
        for name, text in (("html", self.html), ("css", self.css), ("js", self.js)):
            self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b(?![\w-])|rgba?\(|hsla?\(", text), name)
        self.assertIsNone(re.search(r"[1-9]\d*m?s\b", self.rules))  # no duration of its own
        self.assertIsNone(re.search(r"cubic-bezier|ease-in|ease-out|\bease\b(?![-)])", self.rules))
        self.assertIsNone(re.search(r"font(-family)?:[^;}]*(Segoe|monospace|sans-serif)", self.rules))
        self.assertIsNone(re.search(r"@media[^{]*width", self.rules))  # it wraps and clamps: no breakpoint
        self.assertNotIn("text-transform:uppercase}", self.rules.replace("::first-letter{text-transform:uppercase}", ""))
        self.assertEqual(read(self.html.replace(PG["boot_mark"], "")).chunks, [])
        self.assertIn(PG["boot_mark"], self.html)
        for word in strings(PW) | strings([c["says"] for c in PG["creatures"]]):
            if " " in word:  # a line of the page (one word alone may be a name in the code)
                self.assertFalse(word in self.js.lower(), word)
        self.assertNotRegex(self.js + self.html, r"https?://(?!www\.w3\.org/2000/svg)")  # no outside asset, no CDN

    def test_every_variable_the_stylesheet_asks_for_is_in_the_config(self):
        asked = set(re.findall(r"var\(--([a-z][\w-]*)", self.css))
        creature = set().union(*(c["vars"] for c in PG["creatures"]))
        given = set(PG["vars"]) | set(THEME["vars"]) | SET_BY_SCRIPT | creature
        self.assertFalse(asked - given, sorted(asked - given))
        for c in PG["creatures"]:
            self.assertEqual(set(c["vars"]), creature, c["name"])

    def test_calm_turns_every_movement_into_a_fade(self):
        calm = self.rules.split("@media (prefers-reduced-motion:reduce){", 1)[1]
        for needle in (".sc,.q,.row{animation-name:fade}", ".bb{animation:none", "animation-name:glimpse",
                       ".rg-arc,.btn{transition:none}"):
            self.assertIn(needle, calm, needle)
        self.assertIn("calm.matches", self.js.split("function sink(")[1].split("\n  }\n")[0])  # the gauge jumps

    def test_a_creature_for_every_tier_and_a_sea_that_only_darkens(self):
        self.assertEqual(len(PG["creatures"]), len(TIERS))
        for c in PG["creatures"]:
            self.assertTrue(c["shapes"] and c["says"] and c["box"], c["name"])
            self.assertTrue(all(s["tag"] in ("path", "circle", "ellipse") for s in c["shapes"]), c["name"])
        sea = THEME["sea"]
        self.assertEqual((sea[0]["at"], sea[-1]["at"]), (0, 1))
        self.assertEqual([s["at"] for s in sea], sorted({s["at"] for s in sea}))
        for a, b in zip(sea, sea[1:]):
            for side in ("top", "bottom"):
                self.assertRegex(b[side], r"^#[0-9a-f]{6}$")
                self.assertGreater(contrast(b[side], "#ffffff"), contrast(a[side], "#ffffff"), (b["at"], side))
        for stop in sea:  # the words are readable on the water at every depth
            for ink in ("text", "sub"):
                self.assertGreaterEqual(contrast(THEME["vars"][ink], stop["top"]), AA, (ink, stop["at"]))
        self.assertGreaterEqual(contrast(THEME["vars"]["on-accent"], THEME["vars"]["accent"]), AA)
        self.assertGreater(PG["ring"]["amber_s"], PG["ring"]["red_s"])


class RouteBase(Setup, Fixture):
    def setUp(self):
        super().setUp()
        self.dive_setup()

    def get(self, srv, path, host=None):
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("GET", path, headers={"Host": host} if host else {})
        r = c.getresponse()
        out = r.status, r.getheader("Content-Type") or "", r.read().decode("utf-8")
        c.close()
        return out

    def boot(self, html_text: str) -> dict:
        return json.loads(re.search(r'<script id="boot" type="application/json">(.*?)</script>', html_text, re.S).group(1))


class RouteTest(RouteBase):
    def test_off_there_is_no_page(self):
        self.off()
        self.assertIsNone(dive.page())
        srv = self.serve()
        for path in (PG["path"], PG["data_path"]):
            self.assertEqual(self.get(srv, path)[0], 404, path)

    def test_the_page_alone_can_be_off(self):
        self.on(page={"on": False})
        self.assertIsNone(dive.page())
        self.assertNotIn("dv-link", self.card())
        self.assertEqual(self.get(self.serve(), PG["path"])[0], 404)

    def test_the_card_links_to_the_page(self):
        self.on()
        self.assertIn(f'<a class="dv-link" href="{PG["path"].lstrip("/")}">{DEFAULTS["words"]["page_link"]}</a>', self.card())

    def test_the_page_arrives_with_its_settings_and_the_token(self):
        self.on()
        srv = self.serve()
        status, ctype, body = self.get(srv, PG["path"])
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("charset=utf-8", ctype.lower())
        self.assertNotIn(PG["boot_mark"], body)
        body.encode("ascii")  # the settings travel as ASCII: no mojibake whatever reads them
        k = self.boot(body)
        self.assertEqual((k["http_path"], k["data_path"], k["token"]), (DEFAULTS["http_path"], PG["data_path"], run_claude.TOKEN))
        self.assertEqual(k["words"], PW)
        self.assertEqual([t["key"] for t in k["tiers"]], [t["key"] for t in TIERS])
        self.assertEqual(k["tiers"][-1]["metres"], TIERS[-1]["points"] * TK["metres_per_point"])
        self.assertEqual((k["submit_key"], k["answer_chars"]), (DEFAULTS["submit_key"], DEFAULTS["answer_chars"]))
        self.assertEqual(k["away"], DEFAULTS["away"])
        self.assertNotIn("file", k)
        for name in ("css", "js"):  # its two files, from the page folder like the hub's own
            self.assertEqual(self.get(srv, "/" + pathlib.Path(PG["file"]).with_suffix("." + name).name)[0], 200)

    def test_a_word_of_the_config_cannot_end_the_settings_element(self):
        self.on(page={"words": {"back": "</script><b>x"}})
        body = dive.page_html()
        self.assertEqual(body.count("</script>"), 2)
        self.assertEqual(self.boot(body)["words"]["back"], "</script><b>x")

    def test_todays_dive_is_read_without_drawing_or_marking_anything(self):
        self.on()
        srv = self.serve()
        status, ctype, body = self.get(srv, PG["data_path"])
        self.assertEqual((status, ctype), (200, "application/json; charset=utf-8"))
        v = json.loads(body)["dive"]
        self.assertEqual((v["status"], v["current"], v["streak"], v["count"]), ("none", None, 0, TK["count"]))
        self.assertEqual(self.model_log, [])
        self.assertEqual(tdive.load(self.paths)["days"], {})
        out = self.press("start")  # a dive begun on the card is the page's dive too
        v = json.loads(self.get(srv, PG["data_path"])[2])["dive"]
        self.assertEqual((v["status"], v["current"]["n"], v["current"]["prompt"]),
                         ("running", 1, out["dive"]["current"]["prompt"]))

    def test_only_this_laptops_own_browser_gets_the_page_and_the_dive(self):
        self.on()
        srv = self.serve()
        for path in (PG["path"], PG["data_path"]):
            status, _ctype, body = self.get(srv, path, host="evil.example")
            self.assertEqual(status, 403, path)
            self.assertNotIn(run_claude.TOKEN, body)

    def test_a_tutor_that_cannot_be_read_is_said_not_a_dropped_connection(self):
        self.on()
        srv = self.serve()
        with mock.patch.object(tdive, "status", side_effect=KeyError("days")):
            status, _ctype, body = self.get(srv, PG["data_path"])
        self.assertEqual(status, 500)
        self.assertIn("KeyError", body)


# What a check measures on the page in one call: which screen, its words, the gauge, the water,
# the creature, and anything running off the side.
LOOK = """() => {
  const r = el => el.getBoundingClientRect(), root = document.documentElement, st = document.getElementById('stage');
  const t = sel => { const el = document.querySelector(sel); return el ? el.textContent : null; };
  const sc = st.querySelector('[data-screen]'), cr = document.querySelector('.cr'), ring = st.querySelector('.ring');
  const seen = [...document.querySelectorAll('.hud *, .deck *, .gauge *')].filter(el => r(el).width > 0);
  const moving = [...document.querySelectorAll('body *')].map(el => [el.className, getComputedStyle(el)])
    .filter(([c, s]) => s.animationName !== 'none' || s.transitionDuration.split(',').some(d => parseFloat(d) > 0))
    .map(([c, s]) => [String(c.baseVal === undefined ? c : c.baseVal), s.animationName]);
  return {screen: sc ? sc.dataset.screen : null, q: t('.q'), meta: t('.meta'), lead: t('.lead'), big: t('.big'),
          tier: t('.mk-tier'), state: sc && sc.querySelector('.mk-tier') ? sc.querySelector('.mk-tier').dataset.state : null,
          why: t('.mk-why'), pts: t('.mk-pts'), said: t('#said'), count: t('#count'), depth: t('#depth'), max: t('#depth-max'),
          best: t('[data-best]'), streak: t('[data-streak]'), rows: [...st.querySelectorAll('.row')].map(li => li.textContent),
          acts: [...st.querySelectorAll('button[data-act]')].map(b => b.dataset.act),
          focus: document.activeElement && (document.activeElement.dataset.act || document.activeElement.className),
          value: st.querySelector('input.ans') ? st.querySelector('input.ans').value : null,
          ring: ring ? {n: ring.textContent, state: ring.dataset.state, label: ring.getAttribute('aria-label')} : null,
          creature: cr ? cr.dataset.creature : null, sea: getComputedStyle(root).getPropertyValue('--sea-top').trim(),
          fill: parseFloat(getComputedStyle(root).getPropertyValue('--depth')),
          scroll: root.scrollWidth, inner: innerWidth,
          wide: seen.filter(el => r(el).right > innerWidth + 1 || r(el).left < -1).map(el => el.className || el.tagName),
          cut: seen.filter(el => !el.closest('.gauge') && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== 'inline')
                   .map(el => el.className || el.tagName),
          over: (() => { const g = r(document.querySelector('.g-mark')); return seen.filter(el => el.closest('.deck') && !el.children.length
                   && r(el).right > g.left + 1 && r(el).bottom > g.top && r(el).top < g.bottom).map(el => el.className); })(),
          moving};
}"""


class PageBase(Setup, BrowserBase):
    def setUp(self):
        super().setUp()
        self.dive_setup()
        self.on()
        # the fake marker gives the tier an answer names ("... tier 3"): every creature gets its turn
        p = mock.patch.object(tcards.model, "ollama_call", fake_model(
            self.model_log, tier=lambda a: TIERS[int(a.rsplit("tier ", 1)[1]) if "tier " in a else 0]["key"]))
        p.start()
        self.addCleanup(p.stop)

    def go(self, size="laptop", motion="no-preference"):
        width, height = SIZES[size]
        page = self.browser.new_page(viewport={"width": width, "height": height}, reduced_motion=motion, has_touch=True)
        self.addCleanup(page.close)
        errors = self.errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.base + PG["path"].lstrip("/"))
        page.wait_for_selector("#stage [data-screen]", timeout=20000)
        return page

    def look(self, page) -> dict:
        return page.evaluate(LOOK)

    def fits(self, page, where):
        s = self.look(page)
        self.assertLessEqual(s["scroll"], s["inner"], (where, s["wide"]))
        self.assertEqual((s["wide"], s["cut"], s["over"]), ([], [], []), where)
        return s

    def shot(self, page, name):
        folder = os.environ.get(SHOTS)
        if folder:
            pathlib.Path(folder).mkdir(parents=True, exist_ok=True)
            page.wait_for_timeout(900)  # the screen has slid in and the creature is on its way across
            page.screenshot(path=str(pathlib.Path(folder) / f"{name}.png"))

    def marking(self) -> int:
        return len([u for u in self.model_log if MARKING in u])


class DiveTest(PageBase):
    def test_a_whole_dive(self):
        key = DEFAULTS["submit_key"]
        f = {"count": TK["count"], "seconds": TK["seconds"], "max": metres(TK["count"] * TIERS[-1]["points"] * TK["metres_per_point"])}
        # A browser starved by the parallel suite can miss ticks for over away.gap_ms; the page then
        # takes the run-out prompt for one slept through and puts it back ("again", tested on its own
        # below) instead of scoring it out of time, and the expired mark never comes (gate, 18 Dec 2026).
        self.on(away={"gap_ms": STALL_MS})
        page = self.go()
        s = self.fits(page, "intro")
        self.assertEqual((s["screen"], s["big"], s["acts"], s["focus"]), ("intro", PW["intro_head"], ["start"], "start"))
        self.assertEqual(s["lead"], PW["intro"]["none"].format(**f))
        self.assertEqual((s["best"], s["streak"], s["depth"], s["max"]),
                         (PW["no_best"], PW["no_streak"], PW["depth"].format(depth=0), PW["depth_max"].format(**f)))
        self.assertEqual(page.title(), PG["title"])
        self.assertEqual(self.model_log, [])  # opening the page drew nothing
        surface = s["sea"]
        self.assertEqual(surface, THEME["sea"][0]["top"])
        self.shot(page, "01-intro")
        page.keyboard.press("Enter")  # keyboard first: the button has the focus
        timed_out, depth, tier = 4, 0, 0
        for n in range(1, TK["count"] + 1):
            page.wait_for_selector(f"input.ans[data-n='{n}']")
            marked = self.marking()
            if n != timed_out:  # (that one's second is too short to stop and look)
                s = self.fits(page, f"prompt {n}")
                self.assertEqual((s["screen"], s["focus"], s["value"], s["acts"]), ("ask", "ans", "", ["answer"]))
                self.assertIn("Name one property of", s["q"])
                self.assertEqual(s["count"], PW["count"].format(n=n, of=TK["count"]))
                self.assertTrue(s["meta"].startswith(PW["meta"].format(module="Electromagnetism", topic="")), s["meta"])
            if n == 1:
                self.assertEqual((s["ring"]["n"], s["ring"]["state"]), (str(TK["seconds"]), ""))
                self.assertEqual(s["ring"]["label"], PW["seconds_label"].format(s=TK["seconds"]))
                page.keyboard.press(key)  # an empty Enter does not use the prompt up
                s = self.look(page)
                self.assertEqual((s["screen"], s["said"]), ("ask", PW["empty"]))
                self.shot(page, "02-prompt")
            if n == timed_out:
                page.keyboard.type("half an ans")
                page.evaluate(FREE_CLOCK)  # typed: now its second runs out
                try:
                    page.wait_for_selector(".mk-tier[data-state=expired]", timeout=15000)
                except Exception as e:  # say what the page showed instead (the "again" line, a failed press...)
                    st = self.look(page)
                    raise AssertionError({k: st[k] for k in ("screen", "said", "ring", "acts")}) from e
                s = self.fits(page, "out of time")
                self.assertEqual((s["tier"], s["pts"]), (TK["say"]["outcome"]["expired"], None))
                # no creature for a miss: at most the last mark's, still on its way across
                self.assertIn(s["creature"], (None, PG["creatures"][tier - 1]["name"]))
                self.assertEqual(self.marking(), marked)  # no model marked it
                self.shot(page, "04-out-of-time")
            else:
                answer = f"it adds simply, tier {tier}"
                page.keyboard.type(answer)
                page.keyboard.press(key)
                page.wait_for_selector(".mk-tier[data-state=marked]")
                s = self.fits(page, f"mark {n}")
                t = TIERS[tier]
                self.assertEqual(self.marking(), marked + 1)  # marked now, before any other prompt is written
                self.assertEqual((s["screen"], s["tier"], s["creature"]), ("mark", t["name"], PG["creatures"][tier]["name"]))
                self.assertIn(answer, s["why"])
                self.assertEqual(s["pts"], PW["points"].format(points=t["points"], metres=metres(t["points"] * TK["metres_per_point"])))
                depth += t["points"] * TK["metres_per_point"]
                if tier in (0, len(TIERS) - 1):
                    self.shot(page, f"03-mark-tier-{tier + 1}")
                tier += 1
            # the gauge sinks to the day's depth, and the water darkens with it
            page.wait_for_function("d => document.getElementById('depth').textContent === d", arg=PW["depth"].format(depth=metres(depth)))
            last = n == TK["count"]
            press = "final" if last else "next"
            self.assertEqual((s["acts"], s["focus"]), ([press], press))
            if n + 1 == timed_out:  # the next prompt's countdown is a second long: it runs out by itself
                # ... once the half answer is typed. A starved browser can take that second before the
                # keys land: the mark is up, "next" has the focus and the space in the typing presses it,
                # so prompt 5 opens at its full seconds (gate, 18 Dec 2026). The page's clock is held
                # still until the typing is in.
                page.evaluate(HOLD_CLOCK)
                with mock.patch.dict(TK, seconds=1, grace_s=0):
                    page.keyboard.press("Enter")
                    page.wait_for_selector(f"input.ans[data-n='{timed_out}']")
                ring = self.look(page)["ring"]
                self.assertIn(ring and ring["state"], ("red", None))  # under red_s from the start
            else:
                page.keyboard.press("Enter")  # the next prompt, or after the last mark the day's screen
        page.wait_for_selector("[data-screen=final]")
        s = self.fits(page, "final")
        self.assertEqual(tier, len(TIERS))  # every tier, and so every creature, had its turn
        self.assertEqual(depth, sum(t["points"] for t in TIERS) * TK["metres_per_point"])
        self.assertEqual(s["big"], PW["final_depth"].format(depth=metres(depth)))
        self.assertEqual(len(s["rows"]), TK["count"])
        self.assertIn(TIERS[-1]["name"], s["rows"][-1])
        self.assertIn(TK["say"]["outcome"]["expired"].lower(), s["rows"][timed_out - 1].lower())
        self.assertEqual(s["streak"], PW["streak_one"])
        self.assertIn(metres(depth), s["best"])
        self.assertEqual((s["acts"], s["focus"]), ([], "btn"))  # nothing left to press but the way back
        self.assertLess(s["fill"], 1)
        self.assertAlmostEqual(s["fill"], depth / (TK["count"] * TIERS[-1]["points"] * TK["metres_per_point"]), places=3)
        self.assertGreater(contrast(s["sea"], "#ffffff"), contrast(surface, "#ffffff"))  # deeper water is darker
        self.shot(page, "05-final")
        day = tdive.load(self.paths)["days"][self.now.date().isoformat()]
        self.assertEqual((day["status"], day["depth_m"]), ("done", depth))
        self.assertEqual(day["prompts"][timed_out - 1]["result"]["state"], tdive.EXPIRED)

        # one scored dive a day: the page opened again is the day's last screen, with nothing to start
        asked = len(self.model_log)
        page.reload()
        page.wait_for_selector("[data-screen=final]")
        s = self.look(page)
        self.assertEqual((s["acts"], s["big"]), ([], PW["final_depth"].format(depth=metres(depth))))
        again = self.press("start")
        self.assertEqual((again["dive"]["status"], again["dive"]["current"]), ("done", None))
        self.assertEqual(len(self.model_log), asked)
        self.assertEqual(self.card().count("data-dive-act"), 0)  # and the hub's card says the same day

    def test_a_dive_left_half_way_carries_on(self):
        out = self.press("start")
        self.press("answer", n=1, answer="it obeys superposition, tier 1")
        page = self.go()
        s = self.look(page)
        f = {"n": 2, "count": TK["count"], "depth": metres(TIERS[1]["points"] * TK["metres_per_point"])}
        self.assertEqual((s["screen"], s["acts"], s["lead"]), ("intro", ["start"], PW["intro"]["running"].format(**f)))
        self.assertEqual(page.inner_text("button[data-act=start]"), PW["resume"])
        page.click("button[data-act=start]")
        page.wait_for_selector("input.ans[data-n='2']")
        page.keyboard.type("half typed")
        self.assertEqual(out["dive"]["current"]["n"], 1)

    def test_opening_the_page_never_shows_times_or_scores_an_open_prompt(self):
        """Chuen, 26 Nov 2026: a prompt ran out when the page was only opened for a look."""
        first = self.press("start")["dive"]["current"]
        self.at += dt.timedelta(seconds=TK["seconds"] * 4)  # prompt 1 is open and its time is long gone
        before = tdive.load(self.paths)
        asked = len(self.model_log)
        page = self.go()
        page.wait_for_timeout(1200)  # longer than a tick: nothing is sent by itself
        s = self.look(page)
        f = {"n": 1, "count": TK["count"], "depth": 0}
        self.assertEqual((s["screen"], s["acts"], s["ring"], s["q"]), ("intro", ["start"], None, None))
        self.assertEqual((s["lead"], s["said"]), (PW["intro"]["running"].format(**f), ""))
        self.assertEqual(page.inner_text("button[data-act=start]"), PW["resume"])
        self.assertEqual(tdive.load(self.paths), before)  # not settled, not put back, not timed
        self.assertEqual(len(self.model_log), asked)
        page.keyboard.press("Enter")  # his press: the same prompt, on screen, with all its seconds
        page.wait_for_selector("input.ans[data-n='1']")
        s = self.look(page)
        self.assertEqual((s["q"], s["ring"]["n"]), (first["prompt"], str(TK["seconds"])))
        self.assertEqual(tdive.load(self.paths)["days"][self.now.date().isoformat()]["prompts"][0]["result"], None)
        page.reload()  # and a reload is an opening too
        page.wait_for_selector("[data-screen=intro]")
        self.assertEqual(self.look(page)["acts"], ["start"])

    def test_without_the_model_the_page_says_what_to_open_and_does_nothing_else(self):
        said = TK["say"]["no_model"].format(tutor=tconf.tutor_name())
        self.model_up = False
        page = self.go()
        page.keyboard.press("Enter")
        page.wait_for_function("t => document.getElementById('said').textContent === t", arg=said)
        s = self.fits(page, "no model")
        self.assertEqual((s["screen"], s["acts"], s["focus"], s["lead"]),
                         ("intro", ["start"], "start", PW["intro"]["none"].format(
                             count=TK["count"], seconds=TK["seconds"],
                             max=metres(TK["count"] * TIERS[-1]["points"] * TK["metres_per_point"]))))
        self.assertEqual(tdive.load(self.paths)["days"], {})  # no set drawn: today's dive is not used up
        self.assertEqual(self.model_log, [])
        self.model_up = True  # he opened the app: the same button now dives
        page.keyboard.press("Enter")
        page.wait_for_selector("input.ans[data-n='1']")
        self.assertIn("Name one property of", self.look(page)["q"])
        self.model_up = False  # and it goes away again with prompt 1 on screen, answered in time
        page.keyboard.type("it adds simply, tier 1")
        page.keyboard.press(DEFAULTS["submit_key"])
        page.wait_for_selector(".mk-tier[data-state=marked]")
        page.keyboard.press("Enter")  # Next prompt: refused, the mark stays, no prompt 2 is shown or timed
        page.wait_for_function("t => document.getElementById('said').textContent === t", arg=said)
        self.assertEqual(self.look(page)["screen"], "mark")
        self.assertIsNone(tdive.load(self.paths)["days"][self.now.date().isoformat()]["prompts"][1]["shown_at"])

    def test_a_countdown_that_runs_out_in_a_hidden_tab_is_asked_again(self):
        said = TK["say"]["again"].format(n=1, tutor=tconf.tutor_name())
        page = self.go()
        with mock.patch.dict(TK, seconds=1, grace_s=0):
            page.keyboard.press("Enter")
            page.wait_for_selector("input.ans[data-n='1']")
            first = self.look(page)["q"]
            page.evaluate(HIDE, True)  # he switched tabs
            page.wait_for_function("t => document.getElementById('said').textContent === t", arg=said, timeout=10000)
            s = self.look(page)
            self.assertEqual((s["screen"], s["acts"], s["ring"]), ("intro", ["start"], None))
            p = tdive.load(self.paths)["days"][self.now.date().isoformat()]["prompts"][0]
            self.assertEqual((p["result"], p["shown_at"], p["again"]), (None, None, 1))
            self.assertEqual(self.marking(), 0)
        page.evaluate(HIDE, False)
        page.click("button[data-act=start]")
        page.wait_for_selector("input.ans[data-n='1']")
        s = self.look(page)
        self.assertEqual((s["q"], s["ring"]["n"]), (first, str(TK["seconds"])))

    def test_a_page_that_stopped_ticking_does_not_score_the_prompt_it_slept_through(self):
        """The laptop slept with the prompt on screen: no tick in view for longer than away.gap_ms."""
        self.on(away={"gap_ms": 300})
        page = self.go()
        with mock.patch.dict(TK, seconds=2, grace_s=0):
            page.keyboard.press("Enter")
            page.wait_for_selector("input.ans[data-n='1']")
            page.evaluate("() => { const t = Date.now() + 2500; while (Date.now() < t); }")  # frozen past the end
            page.wait_for_selector("[data-screen=intro]", timeout=10000)
        day = tdive.load(self.paths)["days"][self.now.date().isoformat()]
        self.assertEqual((day["prompts"][0]["result"], day["prompts"][0]["again"]), (None, 1))

    def test_a_press_that_does_not_get_through_is_said(self):
        page = self.go()
        with mock.patch.object(dive, "act", side_effect=RuntimeError("the tutor is away")):
            page.keyboard.press("Enter")
            page.wait_for_function("document.getElementById('said').textContent.includes('the tutor is away')")
        s = self.look(page)
        self.assertEqual((s["screen"], s["acts"], s["focus"]), ("intro", ["start"], "start"))
        self.assertEqual(s["said"], PW["failed"].format(why="RuntimeError: the tutor is away"))
        self.assertEqual(len(self.errors), 1)  # the browser's own note of the 500, and no script error
        self.assertIn("500", self.errors.pop())


class CalmTest(PageBase):
    def test_reduced_motion_only_fades(self):
        page = self.go(motion="reduce")
        page.keyboard.press("Enter")
        page.wait_for_selector("input.ans[data-n='1']")
        page.keyboard.type(f"it adds simply, tier {len(TIERS) - 1}")
        page.keyboard.press(DEFAULTS["submit_key"])
        page.wait_for_selector(".mk-tier[data-state=marked]")
        s = self.look(page)
        top = TIERS[-1]["points"] * TK["metres_per_point"]
        self.assertEqual(s["depth"], PW["depth"].format(depth=metres(top)))  # the gauge is there at once: no sinking
        self.assertEqual(s["creature"], PG["creatures"][-1]["name"])
        names = {name for _cls, name in s["moving"]}
        self.assertTrue(names <= {"fade", "glimpse"}, s["moving"])  # nothing travels, bobs, rises or pulses
        self.assertEqual([c for c, _n in s["moving"] if c == "bb"], [])
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.cr')).transform"), "none")
        self.shot(page, "06-calm-mark")
        page.keyboard.press("Enter")
        page.wait_for_selector("input.ans[data-n='2']")
        self.assertEqual({name for _cls, name in self.look(page)["moving"]} - {"fade", "glimpse"}, set())

    def test_with_motion_the_water_is_alive(self):
        page = self.go()
        s = self.look(page)
        names = {name for _cls, name in s["moving"]}
        self.assertIn("rise", names)  # the bubbles
        self.assertIn("rise-in", names)  # the screen slid up
        self.assertEqual(page.locator(".bb").count(), PG["bubbles"]["count"])


class CreaturesTest(PageBase):
    def test_every_creature_draws(self):
        """Each tier's creature, drawn from the settings the page was given, has a body to see."""
        page = self.go()
        boxes = page.evaluate("""() => {
          const K = JSON.parse(document.getElementById('boot').textContent), NS = 'http://www.w3.org/2000/svg';
          const row = document.createElement('div');
          row.id = 'all';
          row.style.cssText = 'position:fixed;inset:0;z-index:5;display:flex;flex-wrap:wrap;gap:40px;align-items:center;justify-content:center';
          for (const c of K.creatures) {
            const svg = document.createElementNS(NS, 'svg');
            svg.setAttribute('viewBox', c.box);
            svg.setAttribute('width', 260);
            for (const s of c.shapes) {
              const n = document.createElementNS(NS, s.tag);
              for (const [k, v] of Object.entries(s)) if (k !== 'tag') n.setAttribute(k, v);
              svg.append(n);
            }
            row.append(svg);
          }
          document.getElementById('stage').hidden = true;
          document.body.append(row);
          return [...row.children].map(svg => { const b = svg.getBBox(), v = svg.viewBox.baseVal;
            return {w: b.width, h: b.height, inside: b.x >= -1 && b.y >= -1 && b.x + b.width <= v.width + 1 && b.y + b.height <= v.height + 1}; });
        }""")
        self.assertEqual(len(boxes), len(TIERS))
        for c, b in zip(PG["creatures"], boxes):
            self.assertGreater(min(b["w"], b["h"]), 10, c["name"])
            self.assertTrue(b["inside"], c["name"])  # drawn inside its own box: nothing is cut off as it swims
        self.shot(page, "07-creatures")


class SizesTest(PageBase):
    def test_nothing_runs_off_the_screen_on_a_phone_or_a_laptop(self):
        long_word = "electromagnetism" * 9  # one unbroken answer, wider than any of the screens
        with mock.patch.dict(TK, count=2):
            for i, size in enumerate(SIZES):
                with self.subTest(size=size):
                    self.at = self.now + dt.timedelta(days=i)  # a new day each: one scored dive a day
                    page = self.go(size)
                    self.fits(page, "intro")
                    page.tap("button[data-act=start]")
                    page.wait_for_selector("input.ans[data-n='1']")
                    self.fits(page, "prompt")
                    page.keyboard.type(f"{long_word} tier {len(TIERS) - 1}")
                    self.shot(page, f"size-{size}-prompt")
                    page.tap("button[data-act=answer]")
                    page.wait_for_selector(".mk-tier[data-state=marked]")
                    s = self.fits(page, "mark")
                    self.assertIn(long_word, s["why"])
                    self.shot(page, f"size-{size}-mark")
                    page.tap("button[data-act=next]")
                    page.wait_for_selector("input.ans[data-n='2']")
                    page.keyboard.type("it obeys superposition, tier 2")
                    page.keyboard.press(DEFAULTS["submit_key"])
                    page.wait_for_selector("button[data-act=final]")
                    page.tap("button[data-act=final]")
                    page.wait_for_selector("[data-screen=final]")
                    s = self.fits(page, "final")
                    self.assertEqual(len(s["rows"]), 2)
                    self.shot(page, f"size-{size}-final")
                    for el in page.query_selector_all("button, input, a.btn"):  # a finger can press each control
                        self.assertGreaterEqual(round(el.bounding_box()["height"]), float(PG["vars"]["tap"].removesuffix("px")))
                    page.close()


if __name__ == "__main__":
    unittest.main()
