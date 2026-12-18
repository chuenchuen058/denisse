"""tutor/ingest.py: `run` is split into helpers, none over the line limit, and a
run on a fixture vault still does what it did (notes, a skipped second run).

    .venv\Scripts\python.exe -m unittest tutor.test_ingest_split -v
"""
from __future__ import annotations

import ast
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import ingest  # noqa: E402
from tutor.test_in_place import InPlace  # noqa: E402

MAX_LINES = 60


def function_lengths(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return {n.name: n.end_lineno - n.lineno + 1 for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


class Split(unittest.TestCase):
    def test_no_function_over_the_limit(self):
        long = {k: v for k, v in function_lengths(ingest.__file__).items() if v > MAX_LINES}
        self.assertEqual(long, {})


class RunStillWorks(InPlace):
    def test_run_writes_then_skips(self):
        first, _log, said = self.run_ingest()
        self.assertEqual(first["failed"], [])
        self.assertEqual(len(first["notes"]), 4)
        self.assertTrue(first["touched"])
        second, log2, _ = self.run_ingest()
        self.assertEqual((second["notes"], log2), ([], []))
        self.assertEqual(len(second["unchanged"]), 4)
        dry, _l, said_dry = self.run_ingest(apply=False)
        self.assertEqual((dry["touched"], dry["notes"]), ([], []))
        self.assertIn(ingest._SAY["dry_model"], said_dry)


if __name__ == "__main__":
    unittest.main()
