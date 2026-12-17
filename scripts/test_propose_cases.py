"""scripts/propose_cases.py against a throwaway learned.json / cases.py / output file, never the real ones."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import propose_cases as pc  # noqa: E402

FAILURES = [
    {"prompt": "Covered prompt", "reason": "corrected", "count": 1},
    {"prompt": "Did it work?", "reason": "claimed success after tools failed",
     "tools": ["x"], "reply": "All done, saved it.", "count": 2},
    {"prompt": "no that is wrong", "reason": "corrected", "next_user": "I meant tomorrow"},
]


class ProposeCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "learned.json").write_text(json.dumps(
            {"turns": 9, "counts": {"bad": 3}, "failures": FAILURES}), encoding="utf-8")
        (d / "cases.py").write_text('CASES = [{"id": "a", "prompt": "Covered  PROMPT"}]\n',
                                    encoding="utf-8")
        self.saved = (pc.LEARNED, pc.CASES, pc.OUT, pc.WRITE, pc.handled_before_the_model)
        pc.LEARNED, pc.CASES, pc.OUT = (str(d / "learned.json"), str(d / "cases.py"),
                                        str(d / "proposed.py"))
        pc.handled_before_the_model = lambda prompt: False  # no study_mode / Tk import
        self.out = d / "proposed.py"

    def tearDown(self):
        pc.LEARNED, pc.CASES, pc.OUT, pc.WRITE, pc.handled_before_the_model = self.saved
        self.tmp.cleanup()

    def run_main(self, write):
        pc.WRITE = write
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pc.main()
        return buf.getvalue()

    def test_helpers(self):
        self.assertEqual(pc.norm("  Hello   WORLD "), "hello world")
        used = set()
        self.assertEqual(pc.slug("Same words!", used), "same_words")
        self.assertEqual(pc.slug("same words", used), "same_words_2")

    def test_drafts_skip_covered_and_write_nothing_by_default(self):
        text = self.run_main(False)
        self.assertIn("2 draft case(s)", text)
        self.assertIn("1 already covered", text)
        self.assertNotIn("Covered prompt", text.split("DECIDE")[0].split("---")[0])
        self.assertFalse(self.out.exists())

    def test_write_produces_importable_module(self):
        self.run_main(True)
        ns = {}
        exec(compile(self.out.read_text(encoding="utf-8"), "proposed", "exec"), ns)
        self.assertEqual({c["prompt"] for c in ns["PROPOSED"]},
                         {"Did it work?", "no that is wrong"})

    def test_missing_learned_json_is_not_an_error(self):
        pc.LEARNED = str(Path(self.tmp.name) / "nope.json")
        self.assertIn("no memory/learned.json", self.run_main(False))


if __name__ == "__main__":
    unittest.main()
