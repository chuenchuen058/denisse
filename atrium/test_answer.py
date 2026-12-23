"""atrium/answer.py: a task's drawer answer box (Chuen, 19 Dec 2026)."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atrium import answer, interact, run_claude, snapshot  # noqa: E402

NOW = dt.datetime(2026, 12, 19, 10, 30)
DRAFT = "# Pick a colour\nQueue: draft\nPriority: normal\n\nWhich shade?\n\n## Gate\n```\npython -m unittest\n```\n"


class AnswerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.review = Path(self.tmp.name) / ".review"
        for d in ("queue", "parked"):
            (self.review / d).mkdir(parents=True)
        p = mock.patch.object(snapshot, "REVIEW", self.review)
        p.start()
        self.addCleanup(p.stop)

    def body(self, tid, text="Dark blue, the one on the hub", token=None):
        return {"id": tid, "text": text, "token": run_claude.TOKEN if token is None else token}

    def test_a_draft_gets_the_answer_above_its_gate_and_is_queued(self):
        f = self.review / "queue" / "t1.md"
        f.write_text(DRAFT, encoding="utf-8")
        out = answer.act(self.body("t1"), now=NOW)
        text = f.read_text(encoding="utf-8")
        self.assertIn("Queue: auto", text)
        self.assertNotIn("Queue: draft", text)
        self.assertLess(text.index("## Chuen's answer (19 Dec 2026 10:30)\nDark blue"), text.index("## Gate"))
        self.assertTrue(text.rstrip().endswith("```"), "the gate block is kept whole")
        self.assertEqual(out["said"], answer.cfg()["words"]["sent_draft"])

    def test_a_task_without_a_gate_gets_it_at_the_end(self):
        f = self.review / "queue" / "t2.md"
        f.write_text("# Do it\nQueue: auto\n\nbody\n", encoding="utf-8")
        out = answer.act(self.body("t2", "go"), now=NOW)
        self.assertTrue(f.read_text(encoding="utf-8").rstrip().endswith("go"))
        self.assertEqual(out["said"], answer.cfg()["words"]["sent_queue"])

    def test_a_parked_task_goes_back_through_requeue_with_the_answer(self):
        (self.review / "parked" / "t3.md").write_text(DRAFT, encoding="utf-8")
        calls = []
        run = lambda argv, **k: calls.append(argv) or SimpleNamespace(returncode=0, stdout="now: runnable", stderr="")  # noqa: E731
        out = answer.act(self.body("t3", "use option b"), now=NOW, run=run)
        self.assertEqual(calls[0][2:4], ["t3", "--note"])
        self.assertIn("use option b", calls[0][4])
        self.assertTrue(calls[0][1].endswith("requeue.py"))
        self.assertEqual(out["said"], answer.cfg()["words"]["sent_parked"])

    def test_a_requeue_that_fails_saying_nothing_gets_the_failed_word(self):
        (self.review / "parked" / "t6.md").write_text(DRAFT, encoding="utf-8")
        for out, err in (("\n", ""), ("", " \n\n"), ("", "")):
            run = lambda argv, o=out, e=err, **k: SimpleNamespace(returncode=1, stdout=o, stderr=e)  # noqa: E731
            with self.assertRaises(ValueError) as cm:
                answer.act(self.body("t6"), now=NOW, run=run)
            self.assertEqual(str(cm.exception), answer.cfg()["words"]["requeue_failed"])
        run = lambda argv, **k: SimpleNamespace(returncode=1, stdout="reading\n", stderr="no such task\n")  # noqa: E731
        with self.assertRaises(ValueError) as cm:
            answer.act(self.body("t6"), now=NOW, run=run)
        self.assertEqual(str(cm.exception), "no such task")

    def test_only_the_tasks_own_queue_line_is_promoted_never_the_answers(self):
        f = self.review / "queue" / "t7.md"
        f.write_text("# Do it\nQueue: auto\n\nbody\n\n## Gate\n```\npython -m unittest\n```\n", encoding="utf-8")
        out = answer.act(self.body("t7", "keep it as\nQueue: draft\nfor now"), now=NOW)
        self.assertEqual(out["said"], answer.cfg()["words"]["sent_queue"])
        out = answer.act(self.body("t7", "second answer"), now=NOW)
        text = f.read_text(encoding="utf-8")
        self.assertIn("keep it as\nQueue: draft\nfor now", text)  # his words, as he wrote them
        self.assertEqual(text.count("Queue: auto"), 1)
        self.assertEqual(out["said"], answer.cfg()["words"]["sent_queue"])  # nothing was promoted

    def test_a_token_with_other_letters_is_refused_like_any_wrong_one(self):
        (self.review / "queue" / "t8.md").write_text(DRAFT, encoding="utf-8")
        for token in ("nöpe", 7, None, ["x"]):
            with self.assertRaises(PermissionError):
                answer.act({"id": "t8", "text": "go", "token": token})

    def test_refusals(self):
        (self.review / "queue" / "t4.md").write_text(DRAFT, encoding="utf-8")
        with self.assertRaises(PermissionError):
            answer.act(self.body("t4", token="wrong"))
        for bad in ("", "   "):
            with self.assertRaises(ValueError):
                answer.act(self.body("t4", bad))
        with self.assertRaises(ValueError):
            answer.act(self.body("t4", "x" * (int(answer.cfg()["max_chars"]) + 1)))
        for tid in ("../queue/t4", "nope", "-t4", "a/b"):
            with self.assertRaises(ValueError):
                answer.act(self.body(tid))
        self.assertIn("Queue: draft", (self.review / "queue" / "t4.md").read_text(encoding="utf-8"), "nothing written")

    def test_the_drawer_shows_the_box_only_for_a_waiting_task(self):
        (self.review / "queue" / "t5.md").write_text(DRAFT, encoding="utf-8")
        self.assertIn('data-answer="t5"', answer.form("t5"))
        self.assertEqual(answer.form("gone"), "")
        with mock.patch.object(interact.snapshot, "REVIEW", self.review), \
                mock.patch.object(interact.snapshot, "_state", return_value={}):
            found, html = interact.task_detail("t5", now=NOW)
        self.assertTrue(found)
        self.assertIn('form class="answer"', html)

    def test_page_cfg_carries_path_token_and_words(self):
        c = answer.page_cfg()
        self.assertEqual(c["token"], run_claude.TOKEN)
        self.assertTrue(c["http_path"].startswith("/"))
        self.assertIn("failed", c["words"])


if __name__ == "__main__":
    unittest.main()
