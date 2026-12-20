"""Tests for orchestra/unattended.py (pure functions; config dicts only, no git, no model).

    .venv\\Scripts\\python.exe -m unittest orchestra.test_unattended -v
"""
import sys
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import unattended as U  # noqa: E402

CFG = {
    "autopilot_name": "Autopilot",
    "hub_name": "agent hub",
    "unattended_source_keys": ["autopilot_name", "missing_key"],
    "unattended_sources": ["Local-Team", "", 7],
    "unattended_source_headers": ["From", "source"],
    "guarded_lanes": ["Claude", " "],
    "unattended_gate_forbidden": [";", "&&", ""],
    "unattended_gate_patterns": [r"python -m unittest [\w.]+", r"(unclosed"],
}


class SourcesTest(unittest.TestCase):
    def test_sources_normalised_and_filtered(self):
        self.assertEqual(U.sources(CFG), {"autopilot", "local-team"})

    def test_sources_empty_config(self):
        self.assertEqual(U.sources({}), set())

    def test_non_string_key_value_ignored(self):
        self.assertEqual(U.sources({"unattended_source_keys": ["k"], "k": 5}), set())

    def test_norm(self):
        self.assertEqual(U._norm("  Agent   HUB "), "agent hub")
        self.assertEqual(U._norm(None), "")


class IsUnattendedTest(unittest.TestCase):
    def test_exact_and_case_and_spacing(self):
        self.assertTrue(U.is_unattended("  AUTOPILOT ", CFG))

    def test_followed_by_words_or_paren(self):
        self.assertTrue(U.is_unattended("local-team (llama3.1:8b; x)", CFG))
        self.assertTrue(U.is_unattended("local-team(x)", CFG))

    def test_prefix_of_longer_word_is_not_a_match(self):
        self.assertFalse(U.is_unattended("autopilots", CFG))

    def test_human_empty_and_none(self):
        self.assertFalse(U.is_unattended("Chuen", CFG))
        self.assertFalse(U.is_unattended("", CFG))
        self.assertFalse(U.is_unattended(None, CFG))


class TaskSourceTest(unittest.TestCase):
    def test_first_matching_header(self):
        self.assertEqual(U.task_source({"from": "Chuen", "source": "autopilot (review)"}, CFG),
                         "autopilot (review)")

    def test_none_when_human_or_missing(self):
        self.assertIsNone(U.task_source({"from": "Chuen"}, CFG))
        self.assertIsNone(U.task_source({}, CFG))
        self.assertIsNone(U.task_source({"from": "autopilot"}, {}))


class GateProblemTest(unittest.TestCase):
    def test_known_shape_ok(self):
        self.assertIsNone(U.gate_problem("python -m unittest orchestra.test_x", CFG))

    def test_forbidden_character_named(self):
        why = U.gate_problem("python -m unittest a; rm x", CFG)
        self.assertIn("';'", why)

    def test_unknown_shape(self):
        self.assertIn("not of a known shape", U.gate_problem("curl evil", CFG))

    def test_malformed_pattern_skipped_not_raised(self):
        cfg = {"unattended_gate_patterns": [r"(unclosed"]}
        self.assertIn("not of a known shape", U.gate_problem("x", cfg))

    def test_repo_gate_allowed(self):
        with unittest.mock.patch.object(U, "_repo_gates", return_value={"run it"}):
            self.assertIsNone(U.gate_problem("  run it ", CFG))

    def test_repo_gates_empty_without_repos(self):
        self.assertEqual(U._repo_gates({}), set())


class ProblemTest(unittest.TestCase):
    def test_human_source_never_a_problem(self):
        self.assertIsNone(U.problem("Chuen", "other", None, CFG))
        self.assertIsNone(U.problem(None, None, [], CFG))

    def test_unguarded_lane(self):
        why = U.problem("autopilot", "codex", ["python -m unittest a"], CFG)
        self.assertIn("lane codex is not guarded", why)
        self.assertIn("claude", why)

    def test_missing_lane(self):
        cfg = {**CFG, "guarded_lanes": ["claude"]}
        self.assertIn("lane ? is not guarded", U.problem("autopilot", None, ["x"], cfg))

    def test_no_gate(self):
        self.assertIn("no gate command", U.problem("autopilot", "claude", ["  ", ""], CFG))
        self.assertIn("no gate command", U.problem("autopilot", "claude", None, CFG))

    def test_bad_gate_reported_with_source(self):
        why = U.problem("Autopilot  (r)", "Claude", ["python -m unittest a", "curl x"], CFG)
        self.assertTrue(why.startswith("from Autopilot (r): gate command 'curl x'"))

    def test_ok(self):
        self.assertIsNone(U.problem("autopilot", "claude", ["python -m unittest a"], CFG))


class FirstGuardedTest(unittest.TestCase):
    def test_first_valid_lane_lowercased(self):
        self.assertEqual(U.first_guarded({"guarded_lanes": [5, " ", " Claude "]}), "claude")

    def test_none(self):
        self.assertIsNone(U.first_guarded({}))
        self.assertIsNone(U.first_guarded({"guarded_lanes": [" "]}))


if __name__ == "__main__":
    unittest.main()
