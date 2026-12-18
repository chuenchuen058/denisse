"""The Atrium board's section modules, each tested by name: today, projects, needs, allowance,
local and markets (atrium/board_<name>.py, split out of atrium/board.py).

Per module: its main output over the fixture .review and vault of atrium/test_board.py, and
what it gives over an empty .review and vault (an empty state, never an exception).
The x each section reads is the one board.build() is handed, taken while live.collect() runs.

    python tests/test_atrium_board_sections.py
"""
import copy
import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run as a script from tests/: the atrium package is one level up
    sys.path.insert(0, str(ROOT))

from atrium import (board, board_allowance, board_local, board_markets, board_needs,  # noqa: E402
                    board_projects, board_today)
from atrium.test_board import BoardBase, fixture  # noqa: E402


class SectionBase(BoardBase):
    """A board over a fixed clock; self.x() is the build's data with the per-build reads added."""

    def setUp(self):
        super().setUp()
        cfg = copy.deepcopy(board._b())
        cfg["tokens"]["all_from"] = "2026-05-01"  # before the fixture's oldest run
        p = mock.patch.object(board, "_b", return_value=cfg)
        p.start()
        self.addCleanup(p.stop)

    def x(self) -> dict:
        got = {}
        real = board.build

        def spy(x):
            got["x"] = x
            return real(x)
        with mock.patch.object(board, "build", spy):
            self.live.collect()
        return board._start(got["x"], board._b())[0]

    def full(self) -> dict:
        fixture(self.review, self.vault, self.now)
        return self.x()

    def words(self, *path):
        node = board._b()
        for k in path:
            node = node[k]
        return node


class TodayTests(SectionBase):
    def test_main_output_lists_what_ran_today(self):
        x = self.full()
        html = board_today._today(x)
        rows, problems, ran = board_today.today_rows(x)
        self.assertTrue(rows)
        self.assertTrue(ran)  # the fixture has Orchestra runs
        self.assertEqual(problems, [])
        self.assertIn("<ul>", html)
        self.assertIn(rows[0]["title"], html.replace("&amp;", "&"))
        self.assertEqual(len({r["key"] for r in rows}), len(rows))  # one row per key

    def test_empty_input_gives_no_rows_and_no_error(self):
        x = self.x()
        rows, problems, ran = board_today.today_rows(x)
        self.assertEqual(rows, [])
        self.assertFalse(ran)
        self.assertNotIn("<li", board_today._today(x))

    def test_day_start_is_the_configured_hour_today_or_yesterday(self):
        c = board_today.today_cfg()
        hour = int(c["day_start_hour"])
        after = dt.datetime(2026, 6, 15, hour, 0)
        self.assertEqual(board_today.day_start(after, c), after)
        self.assertEqual(board_today.day_start(after - dt.timedelta(minutes=1), c),
                         after - dt.timedelta(days=1))


class ProjectsTests(SectionBase):
    def test_main_output_is_a_list_of_projects_from_the_note(self):
        x = self.full()
        html = board_projects._projects(x)
        self.assertIn("<li>", html)
        self.assertNotIn(x["words"]["empty"], html)

    def test_empty_input_gives_the_empty_word(self):
        x = self.x()
        self.assertEqual(board_projects._projects(x), board._none(x["words"]))

    def test_roadmaps_with_no_project_says_none(self):
        x = self.x()
        html = board_projects._roadmaps(x)
        self.assertIn(board_projects.roadmaps_cfg()["words"]["none"], html)

    def test_roadmap_checklist_parse(self):
        g = board_projects.roadmaps_cfg()
        items = board_projects.parse_roadmap("- [x] shipped thing\n- [ ] next thing\n- [!] stuck thing\n", g)
        self.assertEqual(len(items), 3)
        self.assertEqual(board_projects.parse_roadmap("", g), [])


class NeedsTests(SectionBase):
    def test_main_output_counts_what_needs_a_look(self):
        x = self.full()
        html, alert = board_needs._needs_look(x)
        rows, problems = board_needs.need_rows(x, board._running(x), board_needs.needs_cfg())
        self.assertTrue(rows)  # the fixture has a parked task and a draft
        self.assertIn(f'<div class="big">{len(rows)}</div>', html)
        self.assertIn("<li", html)
        self.assertIsInstance(alert, bool)
        self.assertEqual(len({r["key"] for r in rows}), len(rows))

    def test_empty_input_says_nothing_needs_a_look(self):
        x = self.x()
        html, alert = board_needs._needs_look(x)
        self.assertIn('<div class="big">0</div>', html)
        self.assertIn(x["words"]["needs_none"], html)
        self.assertNotIn("<li", html)
        self.assertFalse(alert)

    def test_dur_words_minutes_then_hours(self):
        w = board_needs.needs_cfg()["words"]
        self.assertEqual(board_needs._dur(5 * 60, w), w["dur_min"].format(m=5))
        self.assertEqual(board_needs._dur(125 * 60, w), w["dur_h"].format(h=2, m=5))
        self.assertEqual(board_needs._dur(-10, w), w["dur_min"].format(m=0))


class AllowanceTests(SectionBase):
    def groups_cfg(self):
        cfg = copy.deepcopy(board_allowance.allowance_cfg())
        cfg["on"] = True
        cfg["groups"] = [{"label": "Claude", "agent": "claude", "lanes": ["claude"]}]
        return cfg

    def test_main_output_is_a_row_per_group_with_its_label(self):
        x = self.full()
        with mock.patch.object(board_allowance, "allowance_cfg", return_value=self.groups_cfg()):
            html = board_allowance.allowance_rows(x)
        self.assertIn('class="reset"', html)
        self.assertIn("Claude", html)
        self.assertIn(self.groups_cfg()["words"]["heading"], html)

    def test_off_or_no_group_gives_an_empty_string(self):
        x = self.x()
        cfg = self.groups_cfg()
        for change in ({"on": False}, {"groups": []}):
            with mock.patch.object(board_allowance, "allowance_cfg", return_value=dict(cfg, **change)):
                self.assertEqual(board_allowance.allowance_rows(x), "")
                self.assertEqual(board_allowance.allowance_limits(x["state"], x["now"]), {})

    def test_empty_state_has_no_limit_and_no_window(self):
        x = self.x()
        with mock.patch.object(board_allowance, "allowance_cfg", return_value=self.groups_cfg()):
            self.assertEqual(board_allowance.allowance_limits(x["state"], x["now"]), {})
            self.assertIn(self.groups_cfg()["words"]["heading"], board_allowance.allowance_rows(x))

    def test_span_words(self):
        w = board_allowance.allowance_cfg()["words"]
        self.assertEqual(board_allowance._span(30 * 60, w), w["dur_m"].format(m=30))
        self.assertEqual(board_allowance._span(90 * 60, w), w["dur_h"].format(h=1, m=30))
        self.assertEqual(board_allowance._span(26 * 3600, w), w["dur_d"].format(d=1, h=2))
        self.assertEqual(board_allowance._span(-5, w), w["dur_m"].format(m=0))

    def test_allow_row_clamps_the_bar_to_0_100(self):
        self.assertIn("width:100%", board_allowance._allow_row("n", "#fff", 250, "t", "ok"))
        self.assertIn("width:0%", board_allowance._allow_row("n", "#fff", -5, "t", "ok"))


class LocalTests(SectionBase):
    def test_main_output_is_one_tile_per_configured_kind(self):
        x = self.full()
        html = board_local._local(x)
        tiles = self.words("local")["tiles"]
        self.assertTrue(html.startswith('<div class="local">'))
        self.assertEqual(html.count('class="lt"'), len(tiles))
        for t in tiles:
            self.assertIn(t["name"], html)

    def test_empty_input_still_renders_every_tile_without_raising(self):
        x = self.x()
        html = board_local._local(x)
        self.assertEqual(html.count('class="lt"'), len(self.words("local")["tiles"]))

    def test_no_tiles_configured_gives_the_empty_word(self):
        x = self.x()
        cfg = copy.deepcopy(board._b())
        cfg["local"]["tiles"] = []
        with mock.patch.object(board, "_b", return_value=cfg):
            self.assertEqual(board_local._local(x), board._none(x["words"]))

    def test_tile_escapes_its_text(self):
        html = board_local._tile("<n>", "run", "<s>", "<m>", "<f>")
        self.assertNotIn("<n>", html)
        self.assertIn("&lt;s&gt;", html)

    def test_tokens_credits_limits_cards_render_over_full_and_empty_data(self):
        for x in (self.x(), self.full()):
            for card in (board_local._tokens, board_local._credits, board_local._limits):
                self.assertIsInstance(card(x), str)


class MarketsTests(SectionBase):
    def with_markets(self, x, rows, **extra):
        return dict(x, markets=rows, **extra)

    def test_main_output_is_a_row_per_ticker_with_its_change(self):
        x = self.x()
        c = self.words("markets")
        rows = [{"ticker": "AAA", "price": 10.5, "day_change_pct": 1.5},
                {"ticker": "BBB", "price": 3, "day_change_pct": -2.0}]
        html = board_markets._markets(self.with_markets(x, rows))
        self.assertEqual(html.count("<li>"), 2)
        self.assertIn("AAA", html)
        self.assertIn(c["row_change"].format(sign=c["up"], pct=1.5), html)
        self.assertIn(c["row_change"].format(sign=c["down"], pct=-2.0), html)
        self.assertIn('class="why ok"', html)
        self.assertIn('class="why bad"', html)

    def test_rows_without_a_ticker_or_a_change_do_not_raise(self):
        x = self.x()
        rows = ["junk", {"price": 1}, {"ticker": "CCC", "price": 2, "day_change_pct": "n/a"}]
        html = board_markets._markets(self.with_markets(x, rows))
        self.assertEqual(html.count("<li>"), 1)
        self.assertIn("CCC", html)

    def test_empty_input_gives_the_empty_word(self):
        x = self.x()
        for empty in (None, []):
            html = board_markets._markets(self.with_markets(x, empty, markets_info={}, markets_job=None))
            self.assertIn(x["words"]["empty"], html)
            self.assertNotIn("<li>", html)

    def test_never_written_file_says_so(self):
        x = self.x()
        info = {"why": "missing", "file": "markets.json"}
        html = board_markets._markets(self.with_markets(x, [], markets_info=info, markets_job=None))
        self.assertIn(self.words("markets")["none_missing"].format(file="markets.json"), html)

    def test_funds_over_empty_data_does_not_raise(self):
        self.assertIsInstance(board_markets._funds(self.x()), str)


if __name__ == "__main__":
    unittest.main()
