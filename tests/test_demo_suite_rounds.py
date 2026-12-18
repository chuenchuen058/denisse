"""demo/suite_rounds.py: the demo worker's fixture and its main() flow, with the eval
runner, brain and tools faked in sys.modules so no model, Ollama or real facts are used.

    python tests/test_demo_suite_rounds.py
"""
import contextlib
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "demo"))

import suite_rounds as sr  # noqa: E402


class SuiteRoundsTests(unittest.TestCase):
    def run_main(self, argv, cases):
        calls = []
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        facts = Path(d.name) / "facts.json"

        run_eval = types.ModuleType("eval.run_eval")
        run_eval.isolate_state = lambda: "scratch"
        run_eval.reseed_tasks = lambda s: calls.append(("reseed", s))

        def run_case(brain, case, hist):
            calls.append(("case", case["id"]))
            return {"id": case["id"], "passed": case["id"] != "bad", "tools": ["t"], "seconds": 0.5,
                    "failures": [] if case["id"] != "bad" else [r"cannot open C:\Users\x\f.txt"],
                    "robotic": 0, "reply": "SECRET REPLY"}
        run_eval.run_case = run_case
        pkg = types.ModuleType("eval"); pkg.__path__ = []
        pkg.run_eval = run_eval
        cases_mod = types.ModuleType("eval.cases"); cases_mod.CASES = cases
        conv = types.ModuleType("conversation"); conv.get_brain = lambda: object()
        tools = types.ModuleType("tools"); tools.FACTS_FILE = str(facts)
        mods = {"eval": pkg, "eval.run_eval": run_eval, "eval.cases": cases_mod,
                "conversation": conv, "tools": tools}
        out = Path(d.name) / "nested" / "out.json"
        stdout = io.StringIO()
        with mock.patch.dict(sys.modules, mods), mock.patch.object(sys, "argv", ["suite_rounds.py", *argv, "--out", str(out)]), \
                contextlib.redirect_stdout(stdout), mock.patch.object(sys.stdout, "reconfigure", create=True):
            rc = sr.main()
        return rc, calls, out, facts, stdout.getvalue()

    def test_demo_facts_are_written_not_real_ones(self):
        _, _, _, facts, _ = self.run_main(["--rounds", "1"], [{"id": "a"}])
        self.assertEqual(json.loads(facts.read_text(encoding="utf-8")), sr.DEMO_FACTS)

    def test_rounds_only_and_records(self):
        cases = [{"id": "a"}, {"id": "bad"}, {"id": "c"}]
        rc, calls, out, _, text = self.run_main(["--rounds", "2", "--only", "a", "bad"], cases)
        self.assertEqual(rc, 0)
        self.assertEqual([c for c in calls if c[0] == "case"], [("case", "a"), ("case", "bad")] * 2)
        self.assertEqual(sum(1 for c in calls if c[0] == "reseed"), 2)
        recs = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([(r["round"], r["id"], r["passed"]) for r in recs],
                         [(1, "a", True), (1, "bad", False), (2, "a", True), (2, "bad", False)])
        self.assertIn("PASS 2/4", text)

    def test_records_hold_no_reply_text_and_paths_are_redacted(self):
        _, _, out, _, _ = self.run_main(["--rounds", "1"], [{"id": "bad"}])
        raw = out.read_text(encoding="utf-8")
        self.assertNotIn("SECRET REPLY", raw)
        self.assertNotIn("Users", raw)
        rec = json.loads(raw)[0]
        self.assertEqual(rec["failures"], ["cannot open <path>"])
        self.assertIs(rec["robotic"], False)
        self.assertEqual(set(rec), {"round", "id", "passed", "tools", "seconds", "failures", "robotic"})


if __name__ == "__main__":
    unittest.main()
