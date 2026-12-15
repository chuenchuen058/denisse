"""python -m unittest atrium.test_look -v

The look and feel pass of 19 Nov 2026 (unslop by Damir Sokolovsky, @heydamir, CC BY 4.0): every
size the stylesheet uses is a config value ("live" -> "board" -> "look", defaults in
atrium/config_defaults.json), every theme has every colour the page asks for, text on the accent
and on an agent's colour is readable (WCAG AA, 4.5:1), the interface's own words carry no symbol
or emoji, the status dots have a legend, nothing animates a layout property and reduced motion is
respected. Temp .review, temp vault, a fixed clock; no browser."""
import json
import re
import unittest
from pathlib import Path

from atrium import board, interact
from atrium.test_board import BOARD, SHIPPED, BoardBase, fixture

HERE = Path(__file__).resolve().parent
PAGE = HERE / SHIPPED["live"]["page_dir"]
DEFAULTS = json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8"))["live"]["board"]["look"]
LOOK = BOARD["look"]
AA = 4.5


def luminance(colour: str) -> float:
    h = colour.lstrip("#")
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    r, g, b = (lin(int(h[i:i + 2], 16) / 255) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class ConfigTest(unittest.TestCase):
    def test_the_defaults_file_has_the_same_look(self):
        self.assertEqual(DEFAULTS["vars"], LOOK["vars"])
        self.assertEqual(DEFAULTS["bars"], LOOK["bars"])
        self.assertEqual(DEFAULTS["legend"], LOOK["legend"])

    def test_spacing_is_on_the_4px_grid_and_the_scales_rise(self):
        v = LOOK["vars"]
        px = lambda k: float(v[k].removesuffix("px"))  # noqa: E731
        for k in (k for k in v if k.startswith("sp-")):
            self.assertEqual(px(k) % 4, 0, k)
        for k in ("ctl-h", "btn-h", "row-h", "bar-h", "prog-h", "lane-h", "tile-h", "ring", "icon"):
            self.assertEqual(px(k) % 4, 0, k)
        sizes = [px(k) for k in ("fs-xs", "fs-sm", "fs-md", "fs-lg", "fs-xl", "fs-title", "fs-big")]
        self.assertEqual(sizes, sorted(set(sizes)))  # one scale, each step larger
        self.assertGreaterEqual(sizes[0], 12)  # nothing under 12px
        self.assertLessEqual(int(v["fw-bold"]), 600)  # weights 400 to 600
        corners = [px(k) for k in ("rad-card", "rad-ctl", "rad-row", "rad-tag", "rad-key")]
        self.assertEqual(corners, sorted(set(corners), reverse=True))  # nested corners get smaller
        self.assertGreaterEqual(corners[-1], 4)

    def test_every_theme_has_every_colour_and_no_glow(self):
        css = (PAGE / "style.css").read_text(encoding="utf-8")
        asked = set(re.findall(r"var\(--([a-z][\w-]*)", css))
        optional = {"bg-image", "blur", "ok-text", "warn-text", "bad-text"}  # the stylesheet has a fallback for each
        own = {"c", "gm", "gm-text", "i-empty", "i-alert", "tree-n"}  # set inline per agent, by the switch, by the tree (its branch count), or drawn in the file
        themed = {k for k in asked if k not in LOOK["vars"] and not k.startswith(("ix-", "cur-", "cx-"))} - own - optional
        self.assertEqual(set(BOARD["theme_cycle"]), set(BOARD["theme"]))
        for name, t in BOARD["theme"].items():
            self.assertFalse(themed - set(t), (name, sorted(themed - set(t))))
            self.assertNotIn("glow", t, name)

    def test_text_on_the_accent_and_on_an_agents_colour_is_readable(self):
        for name, t in BOARD["theme"].items():
            self.assertGreaterEqual(contrast(t["on-accent"], t["accent"]), AA, name)
            for a in SHIPPED["live"]["agents"]:
                self.assertGreaterEqual(contrast(t["on-lane"], a["colour"]), AA, (name, a["lane"]))
        gm = SHIPPED["gamemode"]
        self.assertGreaterEqual(contrast(gm["colour_on_text"], gm["colour_on"]), AA)

    def test_the_interfaces_own_words_carry_no_symbol(self):
        lw, gm = SHIPPED["live"]["words"], SHIPPED["gamemode"]
        own = [lw["theme"], lw["ac"], lw["battery"], gm["label_on"], gm["label_off"],
               BOARD["interactive"]["filter"]["quick"]["placeholder"], *BOARD["headings"].values(),
               *(ev["text"] for ev in BOARD["activity"]["events"]), *(l["text"] for l in LOOK["legend"])]
        for text in own:
            # letters, digits, plain punctuation and the middle dot the page joins with; no emoji, arrows or signs
            self.assertRegex(text, r"^[\w\s.,:;'&()/{}\-·]*$", text)
            self.assertFalse(text.isupper() and len(text) > 3, text)  # sentence case, not shouted


class PageFilesTest(unittest.TestCase):
    def setUp(self):
        self.css = (PAGE / "style.css").read_text(encoding="utf-8")
        self.js = (PAGE / "app.js").read_text(encoding="utf-8")
        self.rules = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)

    def test_every_size_is_a_variable(self):
        for prop in ("font-size", "font-weight", "letter-spacing", "border-radius", "gap", "padding", "margin",
                     "min-height", "line-height"):
            for value in re.findall(rf"(?<![\w-]){prop}:([^;}}]+)", self.rules):
                # a size is a variable; what may stay: 0, auto, inherit, 50% (a dot). Unslop pass 2 (25 Nov
                # 2026) moved the nudges (2px, 3px, 4px, .42em, .08em) into look.vars too
                for part in re.sub(r"(var|calc|min)\([^()]*(\([^()]*\)[^()]*)*\)", "", value).split():
                    self.assertIn(part, ("0", "auto", "inherit", "50%"), f"{prop}:{value}")
        # nor anywhere else (chevrons, shadows, a tooltip's width, the focus ring): only a 1px hairline
        # (and a dot lifted by one), and the 0px fallback of a blur are written in the file
        left = re.findall(r"(?<![\w.-])-?\d*\.?\d+(?:px|em)\b", self.rules)
        self.assertEqual(set(left) - {"1px", "-1px", "0px"}, set())
        self.assertIsNone(re.search(r"font(-family)?:[^;}]*(Segoe|monospace|sans-serif)", self.rules))
        self.assertIsNone(re.search(r"[1-9]\d*m?s\b", self.rules))  # no duration of its own, anywhere
        self.assertIsNone(re.search(r"cubic-bezier|ease-in|ease-out|\bease\b(?!-)", self.rules.replace("var(--ease)", "")))

    def test_type_is_sentence_case_and_figures_are_tabular(self):
        self.assertNotIn("text-transform", self.rules)
        self.assertNotIn("font-style:italic", self.rules)
        self.assertIn("font-variant-numeric:tabular-nums", self.rules.split("}")[2])  # on the body: page-wide
        self.assertEqual(set(re.findall(r"font-weight:([^;}]+)", self.rules)),
                         {"var(--fw)", "var(--fw-mid)", "var(--fw-bold)"})

    def test_no_layout_property_is_animated_and_motion_is_optional(self):
        for value in re.findall(r"transition:([^;}]+)", self.rules):
            for prop in re.findall(r"(?:^|,)\s*([a-z-]+)", value):
                self.assertIn(prop, ("none", "transform", "opacity", "visibility", "color", "background-color",
                                     "border-color", "box-shadow", "clip-path", "stroke-dasharray"), value)
        self.assertNotIn("transition:all", self.rules)
        self.assertIsNone(re.search(r"style\.(width|height|left|top)\s*=", self.js))  # nor resized from the script
        # the tooltips and chevrons are ::after boxes, which * alone does not reach (compact view pass, 21 Nov 2026)
        self.assertIn("@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}", self.css)
        grow = self.js.split("function grow(")[1].split("\n}\n")[0]
        self.assertIn("calm.matches", grow)  # the bars' fill is skipped under reduced motion
        self.assertIn("D.board.look.bars", self.js)  # which bars: the config's

    def test_no_glow_gradient_or_pill_of_its_own(self):
        for needle in ("gradient(", "--glow", "999px", "text-shadow", "translateY(calc(-1*var(--ix-lift)))"):
            self.assertNotIn(needle, self.rules, needle)

    def test_the_page_takes_its_sizes_and_the_legend_from_the_data(self):
        self.assertIn("b.look.vars", self.js)
        self.assertIn('$("legend")', self.js)
        self.assertIn('id="legend"', (PAGE / "index.html").read_text(encoding="utf-8"))
        for needle in (".none::before", ".none.cant::before", ".sd.idle", "kbd", ".lk"):
            self.assertIn(needle, self.css, needle)
        self.assertIn(".agent>.more,.proj>.more{display:none}", self.css)  # only an opening card's own block is hidden:
        self.assertNotIn("\n.more{", self.css)  # the pointers card's "+N more" row was hidden by a bare .more rule


class BoardLookTest(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def test_the_look_and_the_legend_are_in_the_data(self):
        b = self.live.collect()["board"]
        self.assertEqual(b["look"], {"vars": LOOK["vars"], "bars": LOOK["bars"]})
        self.assertEqual(re.findall(r'<i class="sd ([a-z]*)"></i>([^<]+)', b["legend"]),
                         [(l["class"], l["text"]) for l in LOOK["legend"]])

    def test_a_config_without_a_look_gets_the_defaults_and_its_own_keys_win(self):
        self.edit(lambda live: live["board"].pop("look"))
        self.assertEqual(self.live.collect()["board"]["look"]["vars"], DEFAULTS["vars"])
        self.edit(lambda live: live["board"].update(look={"vars": {"fs-md": "15px"}, "legend": [{"class": "bad", "text": "Broken"}]}))
        b = self.live.collect()["board"]
        self.assertEqual(b["look"]["vars"]["fs-md"], "15px")
        self.assertEqual(b["look"]["vars"]["sp-4"], DEFAULTS["vars"]["sp-4"])
        self.assertEqual(b["legend"], '<span class="lk"><i class="sd bad"></i>Broken</span>')

    def test_the_filter_shows_its_key_as_a_keycap(self):
        bar = interact.filter_bar()
        key = BOARD["interactive"]["keys"]["filter"]
        self.assertIn(f'<kbd aria-hidden="true">{key}</kbd>', bar)
        self.assertNotIn(key, BOARD["interactive"]["filter"]["quick"]["placeholder"])  # said once, by the keycap

    def test_the_header_says_the_power_in_words(self):
        pill = self.live.collect()["board"]["verdict"]["pill"]
        self.assertIn(SHIPPED["live"]["words"]["battery"], pill)  # the fixture runs on battery at 64%
        self.assertRegex(pill, r"^[\w\s%·]+$")

    def test_a_roadmap_count_is_not_struck_through(self):
        roblox = next(g for g in BOARD["tree"]["groups"] if g["source"] == "roadmap")
        self.assertIn("keep", roblox["progress_class"].split())
        css = (PAGE / "style.css").read_text(encoding="utf-8")
        self.assertIn(".nd.d.keep", css)


if __name__ == "__main__":
    unittest.main()
