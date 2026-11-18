"""The tree's "roadmap" group: a project's ROADMAP.md checklist as Building now / Up next / Done."""
import tempfile
import unittest
from pathlib import Path

from atrium import board


class RoadmapTree(unittest.TestCase):
    def group(self, path):
        g = next(g for g in board._b()["tree"]["groups"] if g["source"] == "roadmap")
        return dict(g, path=str(path))

    def test_statuses_and_progress(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ROADMAP.md"
            p.write_text("# R\n\n- [x] Alpha: done (commit abc1234)\n- [!] Beta (Chuen, 18 Nov) - blocked\n"
                         "- [ ] Gamma: first open\n- [ ] Delta\n", encoding="utf-8")
            items = board.roadmap_items(self.group(p))
            self.assertEqual([(i["title"], i["status"]) for i in items],
                             [("Alpha", "done"), ("Beta", "blocked"), ("Gamma", "now"), ("Delta", "todo")])
            html = "".join(board._roadmap_kids(self.group(p), board._b()["tree"]))
            self.assertIn("1 of 4 done", html)
            self.assertIn("Gamma", html)

    def test_missing_file_is_empty(self):
        self.assertEqual(board.roadmap_items(self.group(Path(tempfile.gettempdir()) / "no-such-roadmap.md")), [])


if __name__ == "__main__":
    unittest.main()
