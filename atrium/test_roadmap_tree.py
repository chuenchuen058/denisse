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


if __name__ == "__main__":
    unittest.main()
