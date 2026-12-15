"""python -m unittest atrium.test_freshness -v

Each card's own sources and their age (atrium/ROADMAP.md "Expose each source's freshness", Codex
review 20 Nov 2026; atrium/freshness.py). The header's stamp is when the board was built; a card
built now can show a state.json written days ago. Here: an old source in a fresh build says how old
it is (amber past its limit) while the card's build time stays the header's, a source with no time
of its own says why, a failed read says so with the last good read (or that there was none) and
clears when the source reads again, a failed snapshot table counts as its source's failed read,
game mode freezes every line, and an opened line stays open through a redraw and a reload. Every
source, mapping, threshold, format and word: atrium/config.json "live" -> "board" -> "freshness".
Temp .review and vault, a fixed clock (noon, 15 Jun 2026); the browser check uses the installed Edge
through Playwright and skips without it."""
import datetime as dt
import html
import json
import os
import re
import unittest
from unittest import mock

from atrium import conf, freshness
from atrium.test_board import BOARD, BoardBase, fixture, section
from atrium.test_compact import BrowserBase, tearDownModule as _close_browser
from atrium.test_live import w

FR = BOARD["freshness"]
FW = FR["words"]
SRC = FR["sources"]


def tearDownModule():
    _close_browser()


def line(card: str) -> str:
    """The card's source line, unescaped ('' when it has none)."""
    m = re.search(r'<details class="src[^"]*" data-src="[^"]*">.*?</details>', card, re.S)
    return html.unescape(m.group(0)) if m else ""


def summary(card: str) -> str:
    m = re.search(r'<summary class="src-s">([^<]*)</summary>', card)
    return html.unescape(m.group(1)) if m else ""


def state_of(card: str) -> str:
    m = re.search(r'<details class="src ([^"]*)"', card)
    return m.group(1) if m else ""


class Base(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        freshness._seen.clear()
        self.addCleanup(freshness._seen.clear)
        p = mock.patch.object(freshness, "dt", self.live.dt)  # the same fixed clock as live.py
        p.start()
        self.addCleanup(p.stop)

    def age(self, rel, seconds, root=None):
        """Set the file's mtime to seconds before the fixed clock."""
        t = (self.now - dt.timedelta(seconds=seconds)).timestamp()
        os.utime((root or self.review) / rel, (t, t))

    def fmt(self, t):
        return t.strftime(FR["time_today"] if t.date() == self.now.date() else FR["time_other"])


class ConfigTest(unittest.TestCase):
    def test_every_card_mapping_names_a_configured_source_and_every_state_has_a_class(self):
        for cid, keys in FR["cards"].items():
            for k in keys:
                self.assertIn(k, SRC, (cid, k))
        ids = {c["id"] for c in BOARD["cards"]}
        self.assertLessEqual(set(FR["cards"]), ids)
        for st in FR["order"] + ["frozen"]:
            self.assertIn(st, FR["classes"], st)

    def test_the_defaults_file_has_the_same_keys(self):
        d = json.loads(conf.DEFAULTS.read_text(encoding="utf-8"))["live"]["board"]["freshness"]
        self.assertEqual({k for k in d if not k.startswith("_")}, {k for k in FR if not k.startswith("_")})
        self.assertEqual(set(d["words"]), set(FW))
        self.assertEqual(set(d["sources"]), set(SRC))


class AgeTest(Base):
    def test_an_old_source_in_a_fresh_build_says_how_old_it_is(self):
        self.age("state.json", 3 * 86400)
        page = self.page()
        credits = section(page, "credits")  # state.json alone
        self.assertEqual(state_of(credits), "stale")
        self.assertEqual(summary(credits), FW["sum_stale"].format(name=SRC["state"]["name"], age="3 d", more=""))
        written = self.now - dt.timedelta(days=3)
        row = FW["row_ok"].format(name=SRC["state"]["name"], time=self.fmt(written), age="3 d", read=self.fmt(self.now))
        row += FW["row_stale"].format(limit="6 h")
        self.assertIn(row, line(credits))
        # the card's build time is the header's, said apart from the source's own
        self.assertIn(FW["built"].format(time=self.fmt(self.now)), line(credits))
        self.assertIn('<i class="sd warn"></i>', credits)
        # the lane cards share the same source: each says so
        self.assertEqual(state_of(section(page, "lane:claude")), "stale")

    def test_a_recent_source_is_its_age_and_a_card_of_several_says_its_oldest(self):
        self.age("runner.log", 5 * 60)
        self.age("state.json", 20 * 60)
        page = self.page()
        act = section(page, "activity")  # runner.log alone
        self.assertEqual(state_of(act), "ok")
        self.assertEqual(summary(act), FW["sum_one"].format(name=SRC["runner_log"]["name"], age="5 min"))
        merged = section(page, "merged")  # state.json and runner.log
        self.assertEqual(summary(merged), FW["sum_ok"].format(name=SRC["state"]["name"], age="20 min"))

    def test_a_source_with_no_time_of_its_own_says_why(self):
        page = self.page()
        do = line(section(page, "do_next"))
        self.assertIn(FW["row_unknown"].format(name=SRC["notes"]["name"], read=self.fmt(self.now),
                                               why=SRC["notes"]["no_time"]), do)
        loc = section(page, "local")
        self.assertIn(FW["row_live"].format(name=SRC["local"]["name"]), line(loc))
        # a card of live sources only
        self.assertEqual(summary(section(page, "cursors")), FW["sum_live"])

    def test_only_names_and_times_are_shown(self):
        page = self.page()
        for key in ("credits", "tree", "do_next"):
            text = line(section(page, key))
            self.assertNotIn(str(self.review), text)
            self.assertNotIn(str(self.vault), text)

    def test_a_card_the_config_does_not_map_has_no_line(self):
        self.edit(lambda live: live["board"]["freshness"]["cards"].update(credits=[]))
        page = self.page()
        self.assertEqual(line(section(page, "credits")), "")
        self.assertNotEqual(line(section(page, "merged")), "")


class FailedReadTest(Base):
    def test_a_failed_read_says_when_it_last_read_and_recovery_clears_it(self):
        self.age("state.json", 30 * 60)
        self.assertEqual(state_of(section(self.page(), "credits")), "ok")
        good = self.now - dt.timedelta(minutes=30)
        w(self.review, "state.json", "{ not json")
        credits = section(self.page(), "credits")
        self.assertEqual(state_of(credits), "failed")
        self.assertEqual(summary(credits), FW["sum_failed"].format(name=SRC["state"]["name"], more=""))
        row = (FW["row_failed"].format(name=SRC["state"]["name"], why=BOARD["source_why"]["bad_json"])
               + FW["row_last_read"].format(read=self.fmt(self.now))
               + FW["row_written"].format(time=self.fmt(good), age="30 min"))
        self.assertIn(row, line(credits))
        self.assertIn('<i class="sd bad"></i>', credits)
        # the source reads again: the line is back to its age
        w(self.review, "state.json", json.dumps({"tasks": {}, "days": {}}))
        self.age("state.json", 60)
        credits = section(self.page(), "credits")
        self.assertEqual(state_of(credits), "ok")
        self.assertEqual(summary(credits), FW["sum_one"].format(name=SRC["state"]["name"], age="1 min"))
        self.assertNotIn('<i class="sd bad"></i>', credits)

    def test_a_source_never_read_since_the_start_says_so(self):
        (self.review / "state.json").unlink()
        credits = section(self.page(), "credits")
        self.assertEqual(state_of(credits), "failed")
        self.assertIn(FW["row_failed"].format(name=SRC["state"]["name"], why=BOARD["source_why"]["missing"])
                      + FW["row_never_read"], line(credits))

    def test_a_failed_snapshot_table_is_its_sources_failed_read(self):
        with mock.patch.object(self.snap, "_task_rows", side_effect=OSError("gone")):
            page = self.page()
        up = section(page, "up_next")
        self.assertEqual(state_of(up), "failed")
        self.assertIn(FW["why_table"].format(table="tasks", why="OSError"), line(up))

    def test_a_broken_source_entry_costs_only_its_own_row(self):
        self.edit(lambda live: live["board"]["freshness"]["sources"]["state"].update(root=None))
        page = self.page()
        self.assertEqual(state_of(section(page, "credits")), "failed")
        self.assertEqual(state_of(section(page, "activity")), "ok")  # runner.log: untouched

    def test_a_config_with_no_block_anywhere_gives_no_lines(self):
        self.edit(lambda live: live["board"].pop("freshness"))
        with mock.patch.object(conf, "DEFAULTS", self.tmp / "none.json"):
            page = self.page()
        self.assertNotIn('data-src="', page)
        self.assertIn('data-key="credits"', page)


class GameModeTest(Base):
    def set_mode(self, **st):
        (self.review / "gamemode.json").write_text(json.dumps(st), encoding="utf-8")

    def test_game_mode_freezes_every_line_and_off_lifts_it(self):
        self.age("state.json", 3 * 86400)
        hub = self.live.Hub()
        _, d1 = hub.get()
        before = line(next(c["html"] for c in d1["board"]["cards"] if c["key"] == "credits"))
        self.set_mode(on=True, since="2026-06-15T11:14:00", paused=[], ollama={"unloaded": []})
        _, d2 = hub.get()
        cards = {c["key"]: c for c in d2["board"]["cards"]}
        cr = cards["credits"]["html"]
        self.assertEqual(summary(cr), FW["sum_frozen"].format(time="11:14"))
        self.assertIn("frozen", state_of(cr))
        self.assertIn(FW["row_frozen"], line(cr))
        # its rows are the last build's, as they were
        row = re.search(r'<div class="src-r"><i class="sd warn"></i><span>[^<]*</span></div>', before).group(0)
        self.assertIn(html.unescape(row), line(cr))
        # the cursors card's rows (all app.js redraws of it) are frozen too
        self.assertEqual(summary(cards["cursors"]["rows"]), FW["sum_frozen"].format(time="11:14"))
        self.set_mode(on=False)
        _, d3 = hub.get()
        cr = next(c["html"] for c in d3["board"]["cards"] if c["key"] == "credits")
        self.assertNotIn("frozen", state_of(cr))
        self.assertNotIn(FW["row_frozen"], line(cr))

    def test_a_freeze_with_no_time_says_so(self):
        out = freshness.freeze(section(self.page(), "credits"), None, self.now)
        self.assertEqual(summary(out), FW["sum_frozen_unknown"])


class SourceLineBrowserTest(BrowserBase):
    SEL = "#grid > [data-key=credits] details[data-src]"

    def is_open(self, page):
        return page.evaluate(f"document.querySelector({json.dumps(self.SEL)}).open")

    def test_an_opened_line_stays_open_through_a_redraw_and_a_reload(self):
        page = self.open(1400)
        page.wait_for_selector(self.SEL)
        self.assertFalse(self.is_open(page))
        page.click(self.SEL + " > summary")
        self.assertTrue(self.is_open(page))
        self.assertTrue(page.is_visible(self.SEL + " .src-r"))
        page.evaluate("() => { const c = D.board.cards.find(c => c.key === 'credits'); c.html += ' '; draw(); }")
        self.assertTrue(self.is_open(page))
        # another card's line is its own: still shut; a lane card's opens without opening the card
        self.assertFalse(page.evaluate("document.querySelector('#grid > [data-key=merged] details[data-src]').open"))
        lane = "#grid > [data-section=lane]"
        page.click(lane + " details[data-src] > summary")
        self.assertFalse(page.evaluate(f"document.querySelector({json.dumps(lane)}).classList.contains('open')"))
        page.reload()
        page.wait_for_selector(self.SEL)
        self.assertTrue(self.is_open(page))
        page.click(self.SEL + " > summary")
        self.assertFalse(self.is_open(page))
        page.reload()
        page.wait_for_selector(self.SEL)
        self.assertFalse(self.is_open(page))

    def test_the_line_opens_from_the_keyboard(self):
        page = self.open(1400)
        page.focus(self.SEL + " > summary")
        page.keyboard.press("Enter")
        self.assertTrue(self.is_open(page))


if __name__ == "__main__":
    unittest.main(verbosity=2)
