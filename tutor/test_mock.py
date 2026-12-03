"""tutor/mock.py: weekly timed mini-exams -- a fixture vault, a fake engine, a clock the test moves.

Never touches the real vault, memory/, Ollama, Claude or the network.

    .venv\\Scripts\\python.exe -m unittest tutor.test_mock -v
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import cards, conf, errlog, mock, progress  # noqa: E402
from tutor.test_dive import MODULES, SS, EM, Clock, _write, make_vault  # noqa: E402

CFG = conf.CONFIG


def paper_model(log, parts=None, fail_marking=False, lost=True):
    """Writes a paper (parts: [(label, week, marks)]) or marks a part: full marks unless `lost`."""
    parts = parts or [("1(a)", 3, 6), ("1(b)", 4, 6), ("2", 9, 8), ("3", None, 4)]

    def call(system, user, **kw):
        log.append(user)
        if "REAL EXAM MATERIAL" in user:
            return json.dumps({"title": "Mini paper", "parts": [
                {"label": l, "week": w, "topic": f"t{w}", "question": f"Question {l}?", "marks": m,
                 "mark_scheme": [{"step": "method", "marks": m - 2}, {"step": "answer", "marks": 2}]}
                for l, w, m in parts]})
        if fail_marking:
            raise cards.model.ModelError("marker down")
        total = int(user.split("Problem: ", 1)[1].split(" marks)", 1)[0].rsplit("(", 1)[1])
        got = total - 2 if lost else total
        return json.dumps({"marks": got, "total": total, "feedback": "Check the answer.",
                           "steps": [{"step": "method", "awarded": total - 2, "of": total - 2, "comment": "good"},
                                     {"step": "answer", "awarded": 2 - (2 if lost else 0), "of": 2, "comment": "wrong sign"}]})
    return call


class MockFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="denisse-mock-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.paths = make_vault(self.tmp)
        _write(os.path.join(self.paths.vault, MODULES, SS, "Week 12", "mock_exam.md"),
               "# Mock exam\nQ1 Convolve two signals. Q2 Fourier transform of a pulse. Q3 Laplace of a ramp.\n")
        self.module = next(m for m in conf.modules(self.paths) if m.folder.endswith(SS))
        self.log = []
        self.calls = {"claude": paper_model(self.log)}
        self.out = []
        self.say = self.out.append

        def refuse(*a, **k):
            raise cards.model.ModelError("real engine refused in tests")
        p = unittest.mock.patch.object(cards.model, "ollama_call", refuse)
        p.start()
        self.addCleanup(p.stop)


class PaperTests(MockFixture):
    def test_only_taught_weeks(self):
        taught = mock.taught_weeks(self.paths, self.module)
        self.assertEqual(taught, [3, 4, 5, 6])
        paper = mock.build(self.paths, self.module, 40, self.calls, say=self.say)
        self.assertEqual([p["week"] for p in paper["parts"]], [3, 4])
        self.assertTrue(all(p["week"] in taught for p in paper["parts"]))
        self.assertTrue(any("dropped 2" in line for line in self.out))
        self.assertIn("mock_exam", paper["material"])
        self.assertEqual(paper["marks"], 12)

    def test_minutes_clamped_and_marks_follow(self):
        self.assertEqual(mock.clamp_minutes(5), 30)
        self.assertEqual(mock.clamp_minutes(120), 45)
        paper = mock.build(self.paths, self.module, 120, self.calls, say=self.say)
        self.assertEqual(paper["minutes"], 45)
        self.assertIn("worth 22 marks", self.log[0])

    def test_nothing_taught_is_said(self):
        empty = next(m for m in conf.modules(self.paths) if m.folder.endswith(EM))
        for week in (1, 2, 3, 4):
            for root, _d, files in os.walk(empty.folder):
                for f in files:
                    os.remove(os.path.join(root, f))
        with self.assertRaises(mock.MockError):
            mock.build(self.paths, empty, 40, self.calls, say=self.say)


class AttemptAndMarking(MockFixture):
    def paper(self):
        return mock.build(self.paths, self.module, 40, self.calls, say=self.say)

    def test_late_line_is_not_counted_and_time_is_up(self):
        paper, clock = self.paper(), Clock()
        script = iter([("first answer", 60), ("/next", 30), ("second answer", 2400), ("too late", 5)])

        def read(_timeout):
            line, after = next(script)
            clock.tick(after)
            return line
        attempt = mock.collect_answers(paper, read, clock, self.say)
        self.assertTrue(attempt["timed_out"])
        self.assertEqual(attempt["answers"], {1: "first answer"})
        self.assertEqual(attempt["used_s"], 40 * 60)

    def test_submit_hands_in_early(self):
        paper, clock = self.paper(), Clock()
        script = iter([("an answer", 120), ("/done", 10)])

        def read(_t):
            line, after = next(script)
            clock.tick(after)
            return line
        attempt = mock.collect_answers(paper, read, clock, self.say)
        self.assertFalse(attempt["timed_out"])
        self.assertEqual(attempt["answers"], {1: "an answer"})

    def test_marking_is_part_by_part_and_writes_the_error_log(self):
        paper = self.paper()
        marked = mock.mark_paper(self.paths, self.module, paper, {1: "my answer"}, self.calls, say=self.say)
        said = [l for l in self.out if l.startswith(("1(a)", "1(b)"))]
        self.assertEqual(len(said), 2)  # each part said as it was marked
        self.assertIn("not answered", said[1])
        self.assertEqual((marked["marks"], marked["total"]), (4, 12))
        files = mock.record(self.paths, self.module, paper, {"used_s": 600, "timed_out": False}, marked,
                            dt.date(2026, 12, 1))
        log = errlog.load(self.paths, self.module)
        self.assertEqual({e["source"] for e in log}, {"mock"})
        self.assertTrue(any("wrong sign" in e["text"] for e in log))
        self.assertTrue(any("not answered" in e["text"] for e in log))
        self.assertEqual(len(files), 2)
        self.assertEqual(mock.history(self.paths, self.module)[-1]["pct"], 33)

    def test_unmarkable_part_is_not_counted_against_him(self):
        paper = self.paper()
        calls = {"claude": paper_model([], fail_marking=True)}
        marked = mock.mark_paper(self.paths, self.module, paper, {1: "a", 2: "b"}, calls, say=self.say)
        self.assertEqual(marked["total"], 0)
        self.assertEqual(marked["mistakes"], [])

    def test_whole_run_records_score_for_progress(self):
        lines = iter(["my answer", "/next", "another", "/done"])
        clock = Clock()

        def read(_t):
            clock.tick(30)
            return next(lines)
        rc = mock.run_cli(self.paths, "signals", 40, False, self.calls, read, clock, self.say)
        self.assertEqual(rc, 0)
        h = mock.history(self.paths, self.module)
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["date"], "2026-11-25")
        self.assertIn("Score:", "\n".join(self.out))
        st = mock.status(self.paths, self.module, conf.modules(self.paths), dt.date(2026, 11, 26))
        self.assertEqual(st["last_pct"], h[0]["pct"])
        self.assertEqual(progress.hub_row({**_minimal_rec(), "mock": st})["mock_last_pct"], h[0]["pct"])


def _minimal_rec():
    return {"module": "m", "code": "c", "lectures": {"read": [], "on_keats": [], "unread": []}, "coursework": [],
            "topics": [], "cards": 0, "reviewed": 0, "mastery": None, "weak": [], "next": [], "updated": "x"}


class ScheduleTests(MockFixture):
    def test_never_saturday_and_one_per_week(self):
        modules = conf.modules(self.paths)
        day = dt.date(2026, 11, 23)
        for i in range(21):
            today = day + dt.timedelta(days=i)
            for m in modules:
                d = mock.due(self.paths, m, modules, today)
                self.assertNotEqual(d["day"], "Saturday")
                self.assertGreaterEqual(d["date"], today.isoformat())
                self.assertLessEqual(dt.date.fromisoformat(d["date"]), today + dt.timedelta(days=14))

    def test_done_this_week_moves_to_next_week(self):
        modules = conf.modules(self.paths)
        before = mock.due(self.paths, self.module, modules, dt.date(2026, 11, 24))
        _write_history(self.paths, self.module, "2026-11-24", 80)
        after = mock.due(self.paths, self.module, modules, dt.date(2026, 11, 25))
        self.assertGreater(after["date"], before["date"])
        self.assertEqual((dt.date.fromisoformat(after["date"]) - dt.date.fromisoformat(before["date"])).days % 7, 0)

    def test_blunt_when_behind(self):
        _write_history(self.paths, self.module, "2026-11-24", 30)
        v = mock.verdict(self.paths, self.module, dt.date(2026, 11, 26))
        self.assertTrue(v["behind"])
        self.assertIn("30%", v["text"])
        _write_history(self.paths, self.module, "2026-11-25", 75)
        self.assertFalse(mock.verdict(self.paths, self.module, dt.date(2026, 11, 26))["behind"])
        self.assertTrue(mock.verdict(self.paths, self.module, dt.date(2026, 12, 20))["behind"])  # stale


def _write_history(paths, module, date, pct):
    from tutor import don
    h = mock.history(paths, module) + [{"date": date, "marks": pct, "total": 100, "pct": pct}]
    don.save_json(paths, mock.history_name(module), {"history": h})


if __name__ == "__main__":
    unittest.main()
