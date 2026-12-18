"""Pins tools.find_files: what it returns (glob vs substring, the result cap,
hidden/skipped folders, a missing root) and the three private helpers it
delegates to -- matching (_filename_matcher), filtering (_collect_matches)
and result-limiting (_format_matches), plus root resolution (_resolve_roots).

tmp dirs only; no model, vault or network.

    python tests/test_tools.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tools  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="denisse-find-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cfg = tools.config()["find_files"]

    def touch(self, rel, mtime=None):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return str(p)

    def find(self, query, location=""):
        with mock.patch.object(tools, "_default_search_dirs",
                               return_value={"stuff": str(self.root)}):
            return tools.find_files(query, location)


class FindFilesBehaviour(Base):
    """Pinned before the split: the public output must not change."""

    def test_substring_match_is_case_insensitive(self):
        p = self.touch("Japan_Flight.PDF")
        self.touch("other.txt")
        self.assertEqual(self.find("japan"),
                         f"Found 1 match(es), showing 1 (newest first):\n{p}")

    def test_natural_language_query_matches_all_words_any_order(self):
        p = self.touch("Japan_flight.pdf")
        self.assertIn(p, self.find("my flight japan pdf"))
        self.assertTrue(self.find("japan hotel").startswith("No files matching"))

    def test_glob_pattern(self):
        a, b = self.touch("a.pdf"), self.touch("b.PDF")
        self.touch("c.txt")
        out = self.find("*.pdf")
        self.assertTrue(out.startswith("Found 2 match(es), showing 2"))
        self.assertIn(a, out)
        self.assertIn(b, out)
        self.assertNotIn("c.txt", out)

    def test_results_are_newest_first(self):
        old = self.touch("note_old.txt", mtime=1_000_000)
        new = self.touch("note_new.txt", mtime=2_000_000)
        lines = self.find("note").splitlines()
        self.assertEqual(lines[1:], [new, old])

    def test_result_cap_reports_the_rest(self):
        cap = self.cfg["max_results"]
        for i in range(cap + 3):
            self.touch(f"report_{i}.txt", mtime=1_000_000 + i)
        out = self.find("report").splitlines()
        self.assertEqual(out[0], f"Found {cap + 3} match(es), showing {cap} (newest first):")
        self.assertEqual(len(out), 1 + cap + 1)
        self.assertEqual(out[-1], tools._say("find_files", "more", more=3))

    def test_hidden_and_skipped_directories_are_not_searched(self):
        skipped = sorted(self.cfg["skip_dir_names"])[0]
        self.touch(".hidden/secret_plan.txt")
        self.touch(f"{skipped}/secret_plan.txt")
        visible = self.touch("sub/secret_plan.txt")
        out = self.find("secret_plan")
        self.assertTrue(out.startswith("Found 1 match(es)"))
        self.assertIn(visible, out)

    def test_missing_location_names_known_folders(self):
        out = self.find("x", location=str(self.root / "nope"))
        self.assertTrue(out.startswith("Don't know a location called"))
        self.assertIn("stuff", out)

    def test_location_by_name_and_by_path(self):
        p = self.touch("alpha.txt")
        self.assertIn(p, self.find("alpha", location="Stuff"))
        self.assertIn(p, self.find("alpha", location=str(self.root)))

    def test_empty_query_and_no_folders(self):
        self.assertEqual(self.find("   "), tools._error("find_files", "empty_query"))
        with mock.patch.object(tools, "_default_search_dirs", return_value={}):
            self.assertEqual(tools.find_files("x"), tools._error("find_files", "no_folders"))

    def test_no_match_message_lists_the_root_names(self):
        self.assertEqual(self.find("zzz"),
                         "No files matching 'zzz' found in stuff.")


class Helpers(Base):
    def matcher(self, query):
        return tools._filename_matcher(query, self.cfg)

    def test_matcher_substring_and_tokens(self):
        m = self.matcher("japan flight")
        self.assertTrue(m("Japan_Flight.pdf"))
        self.assertTrue(m("flight to japan.pdf"))
        self.assertFalse(m("japan.pdf"))

    def test_matcher_drops_filler_words_but_not_a_query_of_only_filler(self):
        self.assertTrue(self.matcher("my japan")("japan.pdf"))
        self.assertTrue(self.matcher("the")("the_file.txt"))
        self.assertFalse(self.matcher("the")("notes.txt"))

    def test_matcher_glob_is_case_insensitive_and_anchored(self):
        m = self.matcher("*.PDF")
        self.assertTrue(m("a.pdf"))
        self.assertFalse(m("a.pdf.txt"))
        self.assertTrue(self.matcher("a?c.txt")("abc.txt"))

    def test_collect_skips_hidden_and_configured_dirs(self):
        skipped = sorted(self.cfg["skip_dir_names"])[0]
        self.touch(".git/x.txt")
        self.touch(f"{skipped}/x.txt")
        keep = self.touch("d/x.txt")
        got = tools._collect_matches({"r": str(self.root)}, lambda n: n == "x.txt", self.cfg)
        self.assertEqual([p for _, p in got], [keep])

    def test_collect_stops_at_the_scan_cap(self):
        for i in range(5):
            self.touch(f"f{i}.txt")
        cfg = dict(self.cfg, max_files_scanned=3)
        got = tools._collect_matches({"r": str(self.root)}, lambda n: True, cfg)
        self.assertEqual(len(got), 3)

    def test_collect_missing_root_is_empty(self):
        self.assertEqual(
            tools._collect_matches({"r": str(self.root / "gone")}, lambda n: True, self.cfg), [])

    def test_collect_searches_every_root(self):
        a = self.touch("one/a.txt")
        b = self.touch("two/a.txt")
        got = tools._collect_matches(
            {"1": str(self.root / "one"), "2": str(self.root / "two")},
            lambda n: True, self.cfg)
        self.assertEqual(sorted(p for _, p in got), sorted([a, b]))

    def test_format_empty_names_query_and_roots(self):
        self.assertEqual(tools._format_matches([], "q", {"a": "A", "b": "B"}, 5),
                         "No files matching 'q' found in a, b.")

    def test_format_sorts_newest_first_and_caps(self):
        matches = [(1, "old"), (3, "new"), (2, "mid")]
        out = tools._format_matches(matches, "q", {"a": "A"}, 2).splitlines()
        self.assertEqual(out[0], "Found 3 match(es), showing 2 (newest first):")
        self.assertEqual(out[1:3], ["new", "mid"])
        self.assertEqual(out[3], tools._say("find_files", "more", more=1))

    def test_format_at_exactly_the_cap_has_no_more_line(self):
        out = tools._format_matches([(1, "a"), (2, "b")], "q", {"a": "A"}, 2)
        self.assertNotIn("more", out)
        self.assertEqual(len(out.splitlines()), 3)

    def test_resolve_roots(self):
        dirs = {"documents": "D", "onedrive documents": "OD", "onedrive documents 2": "OD2",
                "desktop": "X"}
        self.assertEqual(tools._resolve_roots("", dirs, self.cfg), (dirs, None))
        roots, err = tools._resolve_roots(" Documents ", dirs, self.cfg)
        self.assertEqual(set(roots), {"documents", "onedrive documents", "onedrive documents 2"})
        self.assertIsNone(err)
        roots, err = tools._resolve_roots(str(self.root), dirs, self.cfg)
        self.assertEqual(roots, {str(self.root): str(self.root)})
        roots, err = tools._resolve_roots("nowhere", dirs, self.cfg)
        self.assertIsNone(roots)
        self.assertIn("nowhere", err)
        self.assertIn("desktop", err)


class FunctionSize(unittest.TestCase):
    def test_find_files_stays_small(self):
        import ast
        tree = ast.parse((ROOT / "tools.py").read_text(encoding="utf8"))
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "find_files")
        self.assertLessEqual(fn.end_lineno - fn.lineno + 1, 40)


if __name__ == "__main__":
    unittest.main()
