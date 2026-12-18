"""Tests for reliability_stats: PR-merge counting (not Orchestra's own merge commits), per-lane
columns from state history, and the fenced README section.

    .venv\\Scripts\\python.exe -m unittest orchestra.test_reliability_stats -v
"""
import datetime as dt
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import reliability_stats as rs  # noqa: E402

CFG = rs.load_settings()
T = lambda s: dt.datetime.fromisoformat(s)
END = T("2026-12-17T23:30:00")
SINCE = END - dt.timedelta(days=CFG["window_days"])
MERGES = [
    ("a1", T("2026-12-17T14:30:00"), "Merge pull request #33 from me/orchestra/2026-12-17T1400-alpha"),
    ("a2", T("2026-12-17T14:29:00"), "orchestra: merge review/2026-12-17T1400-alpha"),
    ("a3", T("2026-12-17T13:50:00"), "Merge pull request #32 from me/orchestra/2026-12-17T1349-beta"),
    ("a4", T("2026-12-10T13:50:00"), "Merge pull request #5 from me/feature/hand-made"),
    ("a5", T("2026-10-01T13:50:00"), "Merge pull request #1 from me/orchestra/2026-10-01T0000-old"),
]
STATE = {"tasks": {
    "2026-12-17T1400-alpha": {"history": [
        {"end": "2026-12-17T14:10:00", "lane": "claude", "result": "PASS", "runner_gate": "pass: ok",
         "review": {"verdict": "block"}},
        {"end": "2026-12-17T14:20:00", "lane": "claude", "result": "PASS", "runner_gate": "pass: ok",
         "review": {"verdict": "pass"}}]},
    "2026-12-17T1349-beta": {"history": [
        {"end": "2026-12-17T13:55:00", "lane": "codex", "result": "FAIL", "runner_gate": "fail: x"},
        {"end": "2026-12-17T13:57:00", "lane": "runner", "result": "PASS", "note": "merge-only"},
        {"end": "2026-12-17T13:58:00", "lane": "codex", "result": "LIMITED"}]},
}}


class Stats(unittest.TestCase):
    def prs(self):
        return rs.orchestra_prs(MERGES, CFG, "orchestra/", SINCE)

    def test_only_orchestra_pr_merges_in_window(self):
        self.assertEqual([p["pr"] for p in self.prs()], [33, 32])  # not the 'orchestra: merge' commit, hand-made PR or old one

    def test_upper_bound_excludes_later_merges(self):
        until = max(m[1] for m in MERGES if m[1] >= SINCE) - __import__("datetime").timedelta(seconds=1)
        got = rs.orchestra_prs(MERGES, CFG, "orchestra/", SINCE, until)
        self.assertEqual(len(got), len(self.prs()) - 1)

    def test_lane_columns(self):
        lanes = rs.compute(CFG, self.prs(), STATE, SINCE)
        self.assertEqual((lanes["claude"]["runs"], lanes["claude"]["gate"], lanes["claude"]["blocks"], lanes["claude"]["merges"]),
                         (2, 2, 1, 1))
        self.assertEqual((lanes["codex"]["runs"], lanes["codex"]["gate"], lanes["codex"]["merges"]), (1, 0, 1))
        self.assertNotIn("runner", lanes)

    def test_merge_total_independent_of_state(self):
        lanes = rs.compute(CFG, self.prs(), {}, SINCE)
        self.assertEqual(lanes[CFG["unknown_lane"]]["merges"], 2)

    def test_time_to_merge(self):
        lanes = rs.compute(CFG, self.prs(), STATE, SINCE)
        self.assertAlmostEqual(lanes["claude"]["hours"][0], 0.5)  # written 14:00, merged 14:30

    def test_section_round_trip_and_total(self):
        lanes = rs.compute(CFG, self.prs(), STATE, SINCE)
        section = rs.render(CFG, lanes, END)
        readme = "# Title\n\ntext\n"
        once = rs.splice(readme, section, CFG)
        self.assertEqual(rs.splice(once, section, CFG), once)  # regenerating changes nothing
        self.assertEqual(rs.readme_merge_total(once, CFG), 2)
        self.assertTrue(once.startswith(readme.rstrip("\n")))

    def test_splice_keeps_text_around_section(self):
        section = rs.render(CFG, {}, END)
        text = "top\n\n" + section + "\n\nbottom\n"
        self.assertEqual(rs.splice(text, section, CFG), text)


if __name__ == "__main__":
    unittest.main()
