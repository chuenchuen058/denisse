"""Pure-logic tests for atrium/board_tree.py, board_sponsors.py and board_rings.py, each by name.

No network, no real vault: the sponsors CSV is a temp file, the hot.md bullets and the clock-free
inputs are handed in. Each module gets normal input and an empty or edge input.

    python tests/test_atrium_board_modules.py
"""
import copy
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run as a script from tests/: the atrium package is one level up
    sys.path.insert(0, str(ROOT))

from atrium import board, board_rings, board_sponsors, board_tree, context  # noqa: E402

WORDS = {"empty": "nothing here", "dash": "-", "cant_build": "could not build ({why})"}


# -- board_rings ---------------------------------------------------------------------------
class RingsTests(unittest.TestCase):
    def x(self, passed=3, runs=4, agents=(), usage=(), spend=()):
        return {"counts": {"passed": passed, "runs": runs}, "agents": list(agents),
                "t": {"usage": list(usage), "spend": list(spend)}, "words": WORDS}

    def figures(self, x, loops=None):
        with mock.patch.object(board_rings, "_loops_running", return_value=loops):
            return board_rings._ring_figures(x)

    def test_figures_sum_usage_and_count_agents_not_bad(self):
        x = self.x(agents=[{"state": "ok"}, {"state": "bad"}, {"state": "idle"}],
                   usage=[{"busy": 1, "slots": 2}, {"busy": 2, "slots": 3}, {}],
                   spend=[{"cost_usd": 1.5, "cap_usd": 10}])
        f = self.figures(x, loops=(1, 2))
        self.assertEqual(f["pass"], (3, 4))
        self.assertEqual(f["slots"], (3, 5))
        self.assertEqual(f["ready"], (2, 3))
        self.assertEqual(f["spend"], (1.5, 10))
        self.assertEqual(f["loops"], (1, 2))

    def test_figures_over_nothing_are_zeros_not_errors(self):
        f = self.figures(self.x(passed=0, runs=0))
        self.assertEqual((f["slots"], f["ready"], f["spend"]), ((0, 0), (0, 0), (0, 0)))
        self.assertIsNone(f["loops"])

    def test_spend_with_none_values_counts_as_zero(self):
        f = self.figures(self.x(spend=[{"cost_usd": None, "cap_usd": None}]))
        self.assertEqual(f["spend"], (0, 0))

    def test_quiet_rules(self):
        x = {}
        self.assertTrue(board_rings._quiet({"quiet": ["empty"]}, 0, 0, x))
        self.assertFalse(board_rings._quiet({"quiet": ["empty"]}, 0, 5, x))
        self.assertTrue(board_rings._quiet({"quiet": ["zero"]}, 0, 5, x))
        self.assertFalse(board_rings._quiet({"quiet": ["zero"]}, 0, 0, x))  # no total: "empty"'s case
        self.assertFalse(board_rings._quiet({"quiet": ["zero"]}, 2, 5, x))
        self.assertTrue(board_rings._quiet({"quiet": ["paused_zero"]}, 0, 5, {"idle_paused": True}))
        self.assertFalse(board_rings._quiet({"quiet": ["paused_zero"]}, 0, 5, {"idle_paused": False}))
        self.assertFalse(board_rings._quiet({}, 0, 0, x))  # no rules: never quiet

    def test_loops_running_is_none_when_unreadable(self):
        from atrium import loop
        with mock.patch.object(loop, "observed", side_effect=RuntimeError("no loops file")):
            self.assertIsNone(board_rings._loops_running({}))

    def test_rings_draw_a_tile_for_data_and_collapse_empty_ones(self):
        x = self.x(passed=3, runs=4)
        figures = {"pass": (3, 4), "slots": (0, 0), "ready": (0, 0), "spend": (0, 0), "loops": None}
        with mock.patch.object(board, "_ring_figures", return_value=figures), \
                mock.patch.object(board, "_colour", return_value="#abc"):
            html = board_rings._rings(x)
        self.assertIn('data-ring="pass"', html)
        self.assertIn("75%", html)
        self.assertIn("data-ring-quiet", html)  # the empty tiles became one line
        self.assertNotIn('data-ring="slots"', html)

    def test_rings_with_no_data_at_all_are_one_quiet_line(self):
        figures = {"pass": (0, 0), "slots": (0, 0), "ready": (0, 0), "spend": (0, 0), "loops": (0, 0)}
        with mock.patch.object(board, "_ring_figures", return_value=figures), \
                mock.patch.object(board, "_colour", return_value="#abc"):
            html = board_rings._rings(self.x(passed=0, runs=0))
        self.assertNotIn('class="w rg"', html)
        self.assertEqual(html.count("data-ring-quiet"), 1)


# -- board_sponsors ------------------------------------------------------------------------
class SponsorsTests(unittest.TestCase):
    def cfg(self):
        return copy.deepcopy(board._b()["sponsors"])

    def csv_rows(self, text, encoding="utf-8"):
        c = self.cfg()
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tracker.csv").write_bytes(text.encode(encoding))
            c["path"] = "tracker.csv"
            with mock.patch.object(context, "VAULT", Path(d)):
                return board_sponsors._read_sponsors(c)

    def test_read_keys_rows_by_config_columns_and_strips(self):
        cols = self.cfg()["columns"]
        text = (f'{cols["org"]},{cols["status"]},{cols["owner"]}\n'
                " Acme ,Signed, Sam \n"
                ",Signed,Nobody\n"       # no organisation: dropped
                "Beta,Waiting on them,\n")
        rows = self.csv_rows(text)
        self.assertEqual([r["org"] for r in rows], ["Acme", "Beta"])
        self.assertEqual(rows[0]["owner"], "Sam")
        self.assertEqual(rows[1]["owner"], "")
        self.assertEqual(rows[0]["next"], "")  # a column missing from the file reads as empty

    def test_read_missing_file_is_none_and_header_only_is_empty(self):
        c = self.cfg()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(context, "VAULT", Path(d)):
            self.assertIsNone(board_sponsors._read_sponsors(c))
        cols = c["columns"]
        self.assertEqual(self.csv_rows(f'{cols["org"]},{cols["status"]}\n'), [])

    def test_read_undecodable_file_is_none(self):
        c = self.cfg()
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tracker.csv").write_bytes(b"\xff\xfe\x00bad\x80\x81")
            c["path"] = "tracker.csv"
            c["encoding"] = "utf-8"
            with mock.patch.object(context, "VAULT", Path(d)):
                self.assertIsNone(board_sponsors._read_sponsors(c))

    def row(self, org, status, **kw):
        return {"org": org, "status": status, "next": "", "owner": "", "last": "", **kw}

    def x(self, rows):
        import datetime as dt
        return {"sponsors": rows, "now": dt.datetime(2026, 12, 18, 12, 0), "words": WORDS}

    def test_card_counts_tiles_bar_and_lists(self):
        rows = [self.row("Acme", "Signed"),
                self.row("Beta", "Waiting on them", owner="Sam", last="2026-12-15"),
                self.row("Gamma", "Our reply overdue", next="Reply <now>", last="2026-12-18"),
                self.row("Delta", "Not pursuing")]
        html = board_sponsors._sponsors(self.x(rows))
        self.assertIn('<div class="sp-tiles">', html)
        self.assertRegex(html, r'<b>1</b><span>Signed</span>')
        self.assertIn('<div class="sp-bar"', html)
        self.assertIn("3 live sponsors", html)  # the hidden status is not in the bar
        self.assertIn("Reply &lt;now&gt;", html)  # escaped
        self.assertIn("Sam", html)
        self.assertIn("3 d ago", html)
        self.assertIn("today", html)
        self.assertNotIn("Delta", html)  # hidden status is in no list

    def test_card_collapses_drafts_at_the_configured_minimum(self):
        c = self.cfg()
        n = c["lists"][0].get("collapse_min", 2)
        rows = [self.row(f"Org{i}", "Draft ready") for i in range(n)]
        html = board_sponsors._sponsors(self.x(rows))
        self.assertIn(f"{n} outreach drafts", html)
        self.assertEqual(html.count("<li"), 1)  # one collapsed line, not n

    def test_card_empty_and_unreadable(self):
        self.assertEqual(board_sponsors._sponsors(self.x([])), board._none(WORDS))
        html = board_sponsors._sponsors({"now": None, "words": WORDS, "sponsors": None})
        self.assertIn("cant", html)
        self.assertIn(self.cfg()["path"], html)

    def test_card_with_only_hidden_rows_has_tiles_but_no_bar(self):
        html = board_sponsors._sponsors(self.x([self.row("Delta", "Not pursuing")]))
        self.assertIn("sp-tiles", html)
        self.assertNotIn("sp-bar", html)

    def test_card_survives_a_bad_last_contact_date(self):
        html = board_sponsors._sponsors(self.x([self.row("Beta", "Waiting on them", last="soon")]))
        self.assertIn("Beta", html)


# -- board_tree ----------------------------------------------------------------------------
class TreeTests(unittest.TestCase):
    def test_node_escapes_and_shows_the_small_text_only_when_given(self):
        html = board_tree._node("s", "a <b> & c", "3")
        self.assertIn("a &lt;b&gt; &amp; c", html)
        self.assertIn("<small>3</small>", html)
        self.assertNotIn("<small>", board_tree._node("s", "plain"))
        self.assertIn('class="nd q&quot;x"', board_tree._node('q"x', "t"))

    def hot_group(self):
        return {"source": "hot", "section": "S", "title": "Waiting"}

    def kids(self, g, bullets, x=None):
        c = copy.deepcopy(board._b()["tree"])
        done_re = re.compile(c["done_pattern"])
        skip = {s.upper() for s in c["skip"]}
        with mock.patch.object(board, "_hot_bullets", return_value=bullets), \
                mock.patch.object(board_tree.run_claude, "cfg", return_value=None):
            return c, board_tree._tree_kids(g, c, x or {}, done_re, skip, {})

    def test_hot_group_keeps_open_bullets_and_drops_struck_and_skipped(self):
        c, kids = self.kids(self.hot_group(), ["open one", "~~struck~~", "todo", "", "open two"])
        text = "".join(kids)
        self.assertEqual(len(kids), 2)  # a struck line is done, so not waiting; TODO and blank are skipped
        self.assertIn("open one", text)
        self.assertIn("open two", text)
        self.assertNotIn("struck", text)
        self.assertIn(f'nd {c["open_class"]}', text)

    def test_hot_group_caps_open_and_cuts_long_text(self):
        c = board._b()["tree"]
        bullets = [f"item {i}" for i in range(c["max_open"] + 4)] + ["x" * (c["item_chars"] + 50)]
        _, kids = self.kids(self.hot_group(), bullets)
        self.assertEqual(len(kids), c["max_open"])
        _, kids = self.kids(self.hot_group(), ["x" * (c["item_chars"] + 50)])
        self.assertIn("…", kids[0])

    def test_hot_group_with_no_bullets_has_no_nodes(self):
        self.assertEqual(self.kids(self.hot_group(), [])[1], [])

    def test_unknown_source_has_no_nodes(self):
        self.assertEqual(self.kids({"source": "elsewhere"}, [])[1], [])

    def queue_x(self, tasks):
        return {"t": {"tasks": tasks, "running": []}, "agents": [], "live_words": {"more_files": "+{n} more"}}

    def queue_group(self):
        return {"source": "queue", "title": "Orchestra", "max_per_status": 1, "urgent_priorities": ["urgent"],
                "urgent_class": "u", "statuses": [{"status": "parked", "label": "Parked", "class": "p"}]}

    def test_queue_group_counts_caps_and_flags_urgent(self):
        tasks = [{"id": "a", "status": "parked", "priority": "urgent", "task": "first", "lane": "claude"},
                 {"id": "b", "status": "parked", "priority": "normal", "task": "second", "lane": "claude"},
                 {"id": "c", "status": "draft", "priority": "normal", "task": "other", "lane": "claude"}]
        _, kids = self.kids(self.queue_group(), [], self.queue_x(tasks))
        self.assertEqual(len(kids), 1)
        self.assertIn("<small>2</small>", kids[0])  # both parked tasks counted
        self.assertIn('data-task="a"', kids[0])
        self.assertNotIn('data-task="b"', kids[0])  # capped at max_per_status
        self.assertIn("+1 more", kids[0])
        self.assertIn('class="nd u"', kids[0])  # the urgent one

    def test_queue_group_with_no_tasks_has_no_nodes(self):
        self.assertEqual(self.kids(self.queue_group(), [], self.queue_x([]))[1], [])

    def tree(self, groups, kids_for=None, words=None):
        cfg = copy.deepcopy(board._b())
        cfg["tree"]["groups"] = groups
        x = {"agents": [], "words": words or WORDS}
        patches = [mock.patch.object(board, "_b", return_value=cfg)]
        if kids_for is not None:
            patches.append(mock.patch.object(board_tree, "_tree_kids", side_effect=kids_for))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return board_tree._tree(x)

    def test_tree_with_no_branches_is_the_empty_word(self):
        self.assertEqual(self.tree([]), board._none(WORDS))
        self.assertEqual(self.tree([{"title": "T", "source": "hot"}], kids_for=lambda *a: []),
                         board._none(WORDS))

    def test_tree_draws_one_branch_per_group_with_kids(self):
        groups = [{"title": "One", "source": "hot"}, {"title": "Two", "source": "hot"},
                  {"title": "Empty", "source": "hot"}]
        got = iter([["<li>a</li>"], ["<li>b</li>"], []])
        html = self.tree(groups, kids_for=lambda *a: next(got))
        self.assertIn("--tree-n:2", html)
        self.assertEqual(html.count('data-group="'), 2)
        self.assertIn("One", html)
        self.assertNotIn("Empty", html)

    def test_tree_turns_a_failing_group_into_its_own_branch(self):
        def boom(*a):
            raise ValueError("bad")
        html = self.tree([{"title": "Broken", "source": "hot", "error_class": "u"}], kids_for=boom)
        self.assertIn("could not build (ValueError)", html)
        self.assertIn("Broken", html)


if __name__ == "__main__":
    unittest.main()
