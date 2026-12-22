"""Tests for orchestra/outside.py (pure text in, reasons out; no git, disk or runner).

    python -m unittest orchestra.test_outside -v
"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import outside as O  # noqa: E402

CFG = json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8"))
ALLOWED = ["C:/work/repo", "C:/work/repo-wt", "C:/vault"]


class OutsideProblems(unittest.TestCase):
    def test_clean_spec(self):
        self.assertEqual(O.outside_problems("Add a test for parse().\nGate: run the tests.", ALLOWED, CFG), [])

    def test_inside_path_is_fine(self):
        for p in (r"C:\work\repo\orchestra\x.py", "C:/work/repo-wt/slug/a.py", r"C:\vault\Notes\a.md"):
            self.assertEqual(O.outside_problems(f"Write {p} with the summary.", ALLOWED, CFG), [], p)

    def test_outside_path_with_write_verb(self):
        got = O.outside_problems(r"Migrate the notes: create C:\Users\Chuen\Desktop\out.md." + "\nDone.", ALLOWED, CFG)
        self.assertEqual(len(got), 1)
        self.assertIn(r"C:\Users\Chuen\Desktop\out.md", got[0])

    def test_outside_path_only_read_is_fine(self):
        self.assertEqual(O.outside_problems(r"See C:\Windows\win.ini for the format.", ALLOWED, CFG), [])

    def test_prefix_sibling_is_outside(self):
        self.assertEqual(len(O.outside_problems("Write C:/work/repo2/a.py", ALLOWED, CFG)), 1)

    def test_worktree_remove_command(self):
        got = O.outside_problems("Then run git worktree remove foo for each stale one.", ALLOWED, CFG)
        self.assertEqual(len(got), 1)
        self.assertIn("worktrees", got[0])

    def test_other_forbidden_commands(self):
        self.assertEqual(len(O.outside_problems("git push origin x", ALLOWED, CFG)), 1)
        self.assertEqual(len(O.outside_problems("git reset --hard HEAD", ALLOWED, CFG)), 1)

    def test_gate_section_is_not_the_lanes_write(self):
        text = chr(10).join(["Do it.", "", "## Gate", "Write C:/Python/python.exe -c x", "", "## Notes", "Write D:/b.txt", ""])
        self.assertEqual(len(O.outside_problems(text, ALLOWED, CFG)), 1)

    def test_config_drives_it(self):
        self.assertEqual(O.outside_problems("git worktree remove x", ALLOWED, {}), [])

    def test_repeats_collapse(self):
        got = O.outside_problems("Write D:/a.txt\nWrite D:/a.txt", ALLOWED, CFG)
        self.assertEqual(len(got), 1)


if __name__ == "__main__":
    unittest.main()
