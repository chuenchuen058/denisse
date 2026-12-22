"""atrium/handoff_nudge.py: blocks Stop once when context is large, re-arms after it drops."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import handoff_nudge as hn


def transcript(path: Path, tokens: int, model: str = "claude-opus-5-5"):
    c = hn.cfg()
    usage = {c["usage_fields"][0]: tokens}
    lines = [{"type": "user", "message": {"role": "user", "content": "hi"}},
             {"type": "assistant", "message": {"role": "assistant", "model": model, "usage": usage,
                                               "content": [{"type": "text", "text": "ok"}]}}]
    path.write_text("\n".join(json.dumps(l) for l in lines), encoding="utf-8")


class Nudge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.tp = self.root / "s.jsonl"
        self.c = hn.cfg()
        self.level = int(self.c["nudge_at_tokens"])
        os.environ.pop(self.c["off_env"], None)

    def tearDown(self):
        self.tmp.cleanup()

    def ev(self, **kw):
        return {"session_id": "abc", "transcript_path": str(self.tp), "cwd": str(self.root / "proj"), **kw}

    def test_below_level_lets_claude_stop(self):
        transcript(self.tp, self.level - 1)
        self.assertIsNone(hn.decide(self.ev(), vault=self.vault))

    def test_at_level_blocks_once_with_instruction(self):
        transcript(self.tp, self.level + 10)
        a = hn.decide(self.ev(), vault=self.vault)
        self.assertEqual(a["decision"], "block")
        self.assertIn("proj", a["reason"])
        self.assertIsNone(hn.decide(self.ev(), vault=self.vault))

    def test_rearms_after_context_drops(self):
        transcript(self.tp, self.level + 10)
        hn.decide(self.ev(), vault=self.vault)
        transcript(self.tp, 1000)
        hn.decide(self.ev(), vault=self.vault)
        transcript(self.tp, self.level + 10)
        self.assertIsNotNone(hn.decide(self.ev(), vault=self.vault))

    def test_never_nudges_a_hook_continuation(self):
        transcript(self.tp, self.level + 10)
        self.assertIsNone(hn.decide(self.ev(stop_hook_active=True), vault=self.vault))

    def test_env_switch_turns_it_off(self):
        transcript(self.tp, self.level + 10)
        with mock.patch.dict(os.environ, {self.c["off_env"]: self.c["off_values"][0]}):
            self.assertIsNone(hn.decide(self.ev(), vault=self.vault))

    def test_a_damaged_state_file_reads_as_no_state(self):
        sp = hn._state_path(self.c, self.vault)
        sp.parent.mkdir(parents=True, exist_ok=True)
        transcript(self.tp, self.level + 10)
        for damaged in ("[1, 2]", json.dumps({"abc": "armed"}), '"text"'):
            sp.write_text(damaged, encoding="utf-8")
            self.assertEqual(hn.decide(self.ev(), vault=self.vault)["decision"], "block", damaged)
        self.assertFalse(json.loads(sp.read_text(encoding="utf-8"))["abc"]["armed"])
        self.assertEqual([p.name for p in sp.parent.iterdir()], [sp.name])  # no temp file left behind

    def test_odd_transcript_lines_are_passed_over(self):
        transcript(self.tp, self.level + 10)
        odd = ['{"type": "summary", "message": "a bare string"}', "42", "[1]", '{"message": null}', "not json"]
        self.tp.write_text("\n".join([odd[0], self.tp.read_text(encoding="utf-8"), *odd[1:]]), encoding="utf-8")
        self.assertEqual(hn.context_tokens(self.tp, self.c["usage_fields"]), self.level + 10)
        self.assertEqual(hn.model_of(self.tp), "claude-opus-5-5")
        self.assertEqual(hn.decide(self.ev(), vault=self.vault)["decision"], "block")

    def test_model_level_override(self):
        key, lvl = next(iter(self.c["model_levels"].items()))
        self.assertEqual(hn.nudge_level("x" + key, self.c), int(lvl))
        self.assertEqual(hn.nudge_level("plain", self.c), self.level)


if __name__ == "__main__":
    unittest.main()
