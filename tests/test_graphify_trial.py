"""scripts/graphify_trial.py: analyse() on a small fixture log matches the saved baseline,
and analyse() and every helper in the module stay at 40 lines or fewer.

    python tests/test_graphify_trial.py
"""
import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "scripts", ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import graphify_trial as g  # noqa: E402
import graphify_trial_fixture as fixture  # noqa: E402

BASELINE = ROOT / "tests" / "snapshots" / "graphify_trial_analyse.json"
MAX_LINES = 40


class AnalyseTests(unittest.TestCase):
    def test_output_matches_baseline(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "x.lane.log"
            fixture.write(log)
            got = g.analyse(log, g.load_config(g.DEFAULT_CONFIG))
        want = json.loads(BASELINE.read_text(encoding="utf-8"))
        self.assertEqual(got, want)

    def test_empty_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "e.lane.log"
            log.write_text("", encoding="utf-8")
            got = g.analyse(log, g.load_config(g.DEFAULT_CONFIG))
        self.assertEqual(got["api_calls_main"], 0)
        self.assertEqual(got["by_category"], {})

    def test_functions_are_short(self):
        tree = ast.parse((ROOT / "scripts" / "graphify_trial.py").read_text(encoding="utf-8"))
        long = {n.name: n.end_lineno - n.lineno + 1 for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.end_lineno - n.lineno + 1 > MAX_LINES}
        self.assertEqual(long, {})


if __name__ == "__main__":
    unittest.main()
