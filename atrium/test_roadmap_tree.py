"""The tree's "roadmap" group: a project's ROADMAP.md checklist as Building now / Up next / Done.
Building now is only the item a running loop session is on (Codex review, 20 Nov 2026); the loop's
state is always a made-up one here."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import board, loop


NOW = dt.datetime(2026, 6, 15, 12, 0, 0)
ROADMAP = ("# R\n\n- [x] Alpha: done (commit abc1234)\n- [!] Beta (Chuen, 18 Nov) - blocked\n"
           "- [ ] Gamma: first open, a line long enough to be cut by the loop\n- [ ] Delta: second open\n")


def st(state="building", event="session", item="", proc=loop.ALIVE, until=None):
    """What loop.status() says of a loop, as far as roadmap_activity reads it."""
    return {"state": state, "event": event, "item": item, "proc": proc, "until": until}


class RoadmapTree(unittest.TestCase):
    def group(self, path, **over):
        g = next(g for g in board._b()["tree"]["groups"] if g["source"] == "roadmap")
        return dict(g, path=str(path), **dict({"loop": ""}, **over))  # no loop: the real one is never read

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p = Path(d.name) / "ROADMAP.md"
        self.p.write_text(ROADMAP, encoding="utf-8")

    def kids(self, status=None, **over) -> str:
        tree = board._b()["tree"]
        if status is None:
            return "".join(board._roadmap_kids(self.group(self.p, **over), tree, NOW))
        with mock.patch.object(loop, "status", return_value=status) as asked:
            out = "".join(board._roadmap_kids(self.group(self.p, **over), tree, NOW))
        self.assertTrue(asked.called)
        return out

    def test_statuses_and_progress(self):
        items = board.roadmap_items(self.group(self.p))
        self.assertEqual([(i["title"], i["status"]) for i in items],
                         [("Alpha", "done"), ("Beta", "blocked"), ("Gamma", "todo"), ("Delta", "todo")])
        html = self.kids()
        self.assertIn("1 of 4 done", html)
        self.assertIn("Gamma", html)

    def test_no_loop_is_no_building_now(self):  # the checklist alone never says what is being built
        html = self.kids()
        now = next(s for s in self.group(self.p)["statuses"] if s["status"] == "now")
        self.assertNotIn(now["label"], html)

    def test_a_running_session_makes_its_item_building_now(self):
        g = self.group(self.p, loop="roblox")
        now = next(s for s in g["statuses"] if s["status"] == "now")
        html = self.kids(st(item="Delta: second open"), loop="roblox")
        self.assertIn(now["label"], html)
        at = html.index(now["label"])
        self.assertIn("Delta", html[at:html.index("</ul>", at)])  # a session on the second open item: that one
        self.assertNotIn("Gamma", html[at:html.index("</ul>", at)])

    def test_a_stopped_loop_shows_its_state_and_no_building_now(self):
        g = self.group(self.p, loop="roblox")
        now = next(s for s in g["statuses"] if s["status"] == "now")
        html = self.kids(st(state="stopped", event="stop_file", item=""), loop="roblox")
        self.assertNotIn(now["label"], html)
        state = loop.cfg()["words"]["state"]["stopped"]
        self.assertIn(g["loop_line"].format(state=state), html)
        self.assertIn(f'class="nd {g["loop_class"]["idle"]}"', html)

    def test_a_flag_in_capitals_stays_with_its_title(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ROADMAP.md"
            p.write_text("- [ ] URGENT - lag and scenery trim (Chuen's playtest): too laggy\n"
                         "- [ ] Gadgets - bought with cash\n- [ ] API keys: rotate them\n", encoding="utf-8")
            self.assertEqual([i["title"] for i in board.roadmap_items(self.group(p))],
                             ["URGENT - lag and scenery trim", "Gadgets", "API keys"])
            self.assertEqual([i["title"] for i in board.roadmap_items(dict(self.group(p), title_lead=""))],
                             ["URGENT", "Gadgets", "API keys"])  # without the setting: the old reading

    def test_missing_file_is_empty(self):
        self.assertEqual(board.roadmap_items(self.group(Path(tempfile.gettempdir()) / "no-such-roadmap.md")), [])


class WindowsText(unittest.TestCase):
    """Roadmaps as Windows writes them (Codex review, 20 Nov 2026): a BOM before a first-line item,
    CRLF line ends, a non-ASCII folder named through %VARS%, and bytes that are not UTF-8; and the
    tree keeps its other branches when one roadmap cannot be read."""
    WORDS = board.roadmaps_cfg()["words"]

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)

    def write(self, data: bytes, name="ROADMAP.md", folder=None) -> Path:
        p = (folder or self.dir) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def group(self, path, **over):
        return RoadmapTree.group(None, path, **over)

    def test_a_bom_before_a_first_line_item_is_not_part_of_it(self):
        p = self.write("﻿- [x] Alpha: first line\n- [ ] Beta: second\n".encode("utf-8"))
        items = board.roadmap_items(self.group(p))
        self.assertEqual([(i["title"], i["status"]) for i in items], [("Alpha", "done"), ("Beta", "todo")])
        self.assertFalse(any("﻿" in i["text"] for i in items))

    def test_crlf_and_lone_cr_line_ends(self):
        p = self.write(b"# R\r\n\r\n- [x] Alpha: done\r\n- [ ] Beta (x)\r- [ ] Gamma: last\r\n")
        items = board.roadmap_items(self.group(p))
        self.assertEqual([(i["title"], i["status"]) for i in items],
                         [("Alpha", "done"), ("Beta", "todo"), ("Gamma", "todo")])
        self.assertFalse(any("\r" in i["text"] for i in items))

    def test_a_non_ascii_folder_through_an_environment_variable(self):
        folder = self.dir / "Spécimen · ロードマップ"
        self.write("- [ ] Ünïcode item: café\n".encode("utf-8"), folder=folder)
        with mock.patch.dict("os.environ", {"ATRIUM_TEST_ROADS": str(folder)}):
            items = board.roadmap_items(self.group("%ATRIUM_TEST_ROADS%/ROADMAP.md"))
        self.assertEqual([i["title"] for i in items], ["Ünïcode item"])

    def test_a_relative_path_is_under_this_checkout(self):  # as the Projects card resolves it (_path)
        r = board.read_roadmap(self.group("atrium/ROADMAP.md"))
        self.assertIsNone(r["error"])
        self.assertTrue(r["items"])

    def test_invalid_bytes_are_unreadable_and_said_where(self):
        p = self.write(b"- [x] Alpha: fine\n- [ ] Beta \xff\xfe broken\n")
        r = board.read_roadmap(self.group(p))
        self.assertEqual((r["items"], r["error"]), ([], "unreadable"))
        enc = board.roadmaps_cfg()["parse"]["encoding"]
        self.assertEqual(r["why"], self.WORDS["why_bytes"].format(encoding=enc, at=29))
        self.assertEqual(board.roadmap_problem(r, "x.md"), self.WORDS["unreadable"].format(path="x.md", why=r["why"]))

    def test_a_folder_in_the_way_and_an_unknown_encoding(self):
        r = board.read_roadmap(self.group(self.dir))  # a directory: open fails, not missing
        self.assertIn(r["error"], ("unreadable", "missing"))
        p = self.write(b"- [ ] Alpha\n")
        r = board.read_roadmap(self.group(p, encoding="no-such-codec"))
        self.assertEqual(r["error"], "unreadable")
        self.assertEqual(r["why"], self.WORDS["why_encoding"].format(encoding="no-such-codec"))

    def test_an_unreadable_roadmap_is_its_own_branch_and_the_others_stay(self):
        good = self.write(b"- [x] Alpha: done\n- [ ] Beta: open\n", name="good.md")
        bad = self.write(b"- [ ] Broken \xc3\x28 here\n", name="bad.md")
        tree = board._b()["tree"]
        groups = [dict(self.group(good), key="good", title="Good one"),
                  dict(self.group(bad), key="bad", title="Bad one"),
                  dict(self.group(self.dir / "gone.md"), key="gone", title="Gone one")]
        x = {"words": board._b()["words"], "agents": [], "now": NOW, "live_words": {}, "t": {"tasks": []}}
        with mock.patch.object(board, "_b", return_value=dict(board._b(), tree=dict(tree, groups=groups))):
            html = board._tree(x)
        import html as h
        out = h.unescape(html)
        self.assertIn("Good one", out)
        self.assertIn("Beta", out)
        self.assertIn("Bad one", out)
        self.assertIn(self.WORDS["unreadable"].format(path=str(bad), why="")[:20], out)
        self.assertIn(f'class="nd {groups[1]["error_class"]}"', html)
        self.assertNotIn("Gone one", out)  # a missing roadmap has no branch (the Projects card says so)

    def test_a_group_that_fails_to_build_keeps_the_others(self):
        good = self.write(b"- [ ] Beta: open\n", name="good.md")
        tree = board._b()["tree"]
        groups = [dict(self.group(good), key="good", title="Good one"), {"key": "odd", "title": "Odd one", "source": "hot"}]
        x = {"words": board._b()["words"], "agents": [], "now": NOW, "live_words": {}, "t": {"tasks": []}}
        with mock.patch.object(board, "_b", return_value=dict(board._b(), tree=dict(tree, groups=groups))):
            html = board._tree(x)  # the hot group has no section: KeyError, in its own branch only
        self.assertIn("Beta", html)
        self.assertIn("Odd one", html)


if __name__ == "__main__":
    unittest.main()
