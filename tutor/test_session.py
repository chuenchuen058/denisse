"""tutor/session.py and tutor/errorlog.py: study sessions -- a fixture vault, a fake model, scripted answers.

Never touches the real vault, memory/, Ollama, Claude or the network.

    .venv\\Scripts\\python.exe -m unittest tutor.test_session -v
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import sys
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import cards, chat, conf, errorlog, session  # noqa: E402
from tutor import __main__ as cli  # noqa: E402
from tutor.session_conf import S  # noqa: E402
from tutor.test_tutor import MODULES, SS, Fixture  # noqa: E402

TODAY = dt.date(2026, 12, 3)
NOTE = ("---\nname: ss-week-{w}\ndescription: week {w}\nweek: {w}\nupdated: 2026-11-01\ntags: [module]\n---\n"
        "# Week {w}\n\n{body}\n\nThis paragraph pads the note past the minimum length so that it is read as a source.\n")
BODIES = {
    2: "The convolution of two signals is the integral of one against a flipped and shifted copy of the other.",
    3: "The Laplace transform of a derivative is s times the transform minus the initial value.",
    4: "The Fourier transform of a rectangular pulse is a sinc whose zero crossings are inversely related to the width.",
    5: "Partial fractions split a rational transform into simple terms before inverting each one.",
    8: "The DTFT of a delta is one for all frequencies and a shift in time multiplies it by a phase.",
}
STEP_QUOTES = ["The DTFT of a delta is one", "a shift in time multiplies it", "multiplies it by a phase"]


def faded_reply(n=4):
    stages = []
    for s in range(n):
        stages.append({"problem": f"Find the DTFT, problem {s + 1}.",
                       "steps": [{"step": f"s{s}-{k}", "result": f"r{s}-{k}", "quote": STEP_QUOTES[k]} for k in range(3)]})
    return {"stages": stages}


class Model:
    """The fake model: answers by the kind of prompt it is given, remembers what it was asked."""

    def __init__(self, verdict="right", ungrounded=False):
        self.log, self.verdict, self.ungrounded = [], verdict, ungrounded

    def __call__(self, system, user, **_kw):
        self.log.append(user)
        if "faded-worked-example" in user or "faded worked-example" in user:
            reply = faded_reply()
            if self.ungrounded:
                for st in reply["stages"]:
                    for step in st["steps"]:
                        step["quote"] = "nothing like the notes at all"
            return json.dumps(reply)
        if "teach-back prompt" in user:
            return json.dumps({"problem": "Explain why a time shift only changes the phase.",
                               "parts": [{"part": "A shift multiplies the DTFT by a phase", "quote": STEP_QUOTES[1]},
                                         {"part": "The magnitude is unchanged", "quote": "a shift in time multiplies it by a phase"}]})
        if "Write ONE short problem" in user:
            week = next(w for w, b in BODIES.items() if b in user)
            return json.dumps({"problem": f"Problem from material {week}?",
                               "parts": [{"part": "pick the method", "quote": BODIES[week][:40]},
                                         {"part": "apply it", "quote": BODIES[week][-40:]}]})
        if "REFERENCE parts" in user:
            block = user.split("REFERENCE parts:")[1].split("His answer:")[0]
            n = sum(1 for line in block.splitlines() if line[:1].isdigit() and ". " in line[:4])
            return json.dumps({"parts": [{"n": i, "verdict": self.verdict, "mistake_type": "Sign",
                                          "comment": "check the sign", "fix": f"fix {i}"} for i in range(1, n + 1)]})
        raise AssertionError("unexpected prompt: " + user[:80])


class SessionFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.module = next(m for m in conf.modules(self.paths) if m.code == "5CCYB020")
        for w, body in BODIES.items():
            self.note(os.path.join(MODULES, SS, f"Week {w}", f"Signals and Systems Week {w}.md"),
                      NOTE.format(w=w, body=body))
        # the DTFT quotes live in week 8's tutorial solutions
        self.note(os.path.join(MODULES, SS, "Week 8", "Tutorial - Solutions (official).md"),
                  "# Solutions\n\n" + ". ".join(STEP_QUOTES) + ". The DTFT of a delta is one for every frequency.\n"
                  + "x" * 150)
        self.out, self.model = [], Model()

    def replies(self, *answers):
        queue = list(answers)

        def ask(prompt):
            self.out.append("PROMPT " + prompt)
            if not queue:
                raise EOFError
            return queue.pop(0)
        return ask

    def go(self, *answers, week=8, model=None, seed=1):
        m = model or self.model
        return session.run(self.paths, self.module, week, calls={S["engine"]: m}, ask=self.replies(*answers),
                           say=self.out.append, rng=random.Random(seed), today=TODAY)


class FadedTests(SessionFixture):
    def test_each_stage_hides_the_right_steps(self):
        steps = [{"text": f"t{i}", "source": "x", "grounded": True} for i in range(3)]
        for blank, shown, hidden in ((0, [0, 1, 2], []), (1, [0, 1], [2]), (2, [0], [1, 2]), (None, [], [0, 1, 2])):
            f = session.Faded("p", steps, blank)
            self.assertEqual((f.shown(), f.hidden()), (shown, hidden), blank)
        self.assertEqual(S["faded"]["blanks"], [0, 1, 2, None])

    def test_stuck_reveals_exactly_one_step(self):
        f = session.Faded("p", [{"text": f"t{i}"} for i in range(3)], None)
        self.assertEqual(f.reveal(), 0)
        self.assertEqual(f.cursor, 1)  # only the first is shown; the second is still his
        self.assertEqual(f.hidden()[f.cursor:], [1, 2])
        self.assertFalse(f.done)

    def test_stuck_reply_in_a_session_shows_only_the_next_step(self):
        stuck = S["faded"]["stuck_replies"][0].upper()  # case does not matter
        # stage 1 is a full worked example (no prompts); stage 2 has one blank step: stuck on it;
        # stage 3 has two blanks: stuck on the first, answers the second himself.
        self.go(stuck, stuck, "my second step")
        revealed = [o for o in self.out if o.lstrip().startswith("Next step")]
        self.assertEqual(len(revealed), 2)
        self.assertIn("(3)", revealed[0])  # stage 2: its last step, the third
        self.assertIn("(2)", revealed[1])  # stage 3: the second step only
        stage3 = "\n".join(self.out[self.out.index(next(o for o in self.out if "Problem 3/4" in o)):])
        self.assertNotIn("r2-2", stage3.split("PROMPT Your step 3")[0] if "PROMPT Your step 3" in stage3 else "")

    def test_answers_are_marked_straight_away_and_slips_logged(self):
        self.model.verdict = "wrong"
        self.go("a", "b", "c")
        marked = [i for i, o in enumerate(self.out) if o.startswith("  - ")]
        asked = [i for i, o in enumerate(self.out) if o.startswith("PROMPT Your step")]
        self.assertTrue(marked and asked)
        self.assertLess(asked[0], marked[0])
        self.assertLess(marked[0], asked[1], "the first answer is marked before the second is asked for")
        self.assertTrue(errorlog.read(self.paths))

    def test_part_cites_the_file_it_rests_on(self):
        self.go("a")
        self.assertTrue(any("[Tutorial - Solutions (official)]" in o for o in self.out))

    def test_notes_that_do_not_cover_it_are_not_invented(self):
        self.go("x", "y", model=Model(ungrounded=True))
        self.assertTrue(any("not covered" in o.lower() or "does not cover" in o.lower() or "do not cover" in o
                            for o in self.out))
        self.assertEqual(errorlog.read(self.paths), [])


class InterleaveTests(SessionFixture):
    def test_draws_from_more_than_one_earlier_week(self):
        cands = session._candidates(self.paths, self.module, 8)
        self.assertGreater(len({w for _m, w, _s in cands}), 1)
        self.assertTrue(all(w < 8 for _m, w, _s in cands))
        for seed in range(5):
            weeks = {w for _m, w, _s in session.pick_weeks(cands, {}, 3, random.Random(seed))}
            self.assertGreater(len(weeks), 1)

    def test_error_log_weights_the_draw(self):
        cands = session._candidates(self.paths, self.module, 8)
        errors = {(self.module.title.casefold(), 3): 40}
        firsts = [session.pick_weeks(cands, errors, 1, random.Random(s))[0][1] for s in range(60)]
        self.assertGreater(firsts.count(3), 40)
        plain = [session.pick_weeks(cands, {}, 1, random.Random(s))[0][1] for s in range(60)]
        self.assertLess(plain.count(3), 40)

    def test_session_asks_problems_from_several_weeks_without_naming_the_topic(self):
        self.go("a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m", "n")
        asked = [u for u in self.model.log if "Write ONE short problem" in u]
        self.assertEqual(len(asked), S["interleave"]["count"])
        weeks = {next(w for w, b in BODIES.items() if b in u) for u in asked}
        self.assertGreater(len(weeks), 1)
        self.assertTrue(any(o.startswith("(that was week") for o in self.out))


class TeachBackTests(SessionFixture):
    def test_teachback_is_marked_part_by_part(self):
        self.go(*["x"] * 20)
        i = next(i for i, o in enumerate(self.out) if o.startswith("\nTeach-back"))
        parts = [o for o in self.out[i:] if o.startswith("  - ")]
        self.assertEqual(len(parts), 2)

    def test_a_second_teachback_is_told_not_to_repeat_the_first(self):
        with unittest.mock.patch.dict(S["teachback"], {"count": 2}):
            self.go(*["x"] * 30)
        asked = [u for u in self.model.log if "teach-back prompt" in u]
        self.assertEqual(len(asked), 2)
        self.assertNotIn("Explain why a time shift only changes the phase.", asked[0])
        self.assertIn("Explain why a time shift only changes the phase.", asked[1])


class ErrorLogTests(SessionFixture):
    def test_append_format_and_append_only(self):
        row = {"date": "2026-12-03", "module": "Signals and Systems", "week": 8, "problem": "DTFT of | a delta",
               "mistake": "sign", "fix": "e^{-jw}\nnot e^{jw}"}
        path = errorlog.append(self.paths, [row], TODAY)
        first = self.read(path)
        lines = first.splitlines()
        self.assertTrue(lines[0] == "---" and f"# {conf.tutor_name()}: error log" in lines)
        self.assertIn("| Date | Module | Week | Problem | Mistake type | Fix |", lines)
        self.assertEqual(lines[-1], "| 2026-12-03 | Signals and Systems | 8 | DTFT of \\| a delta | sign | e^{-jw} not e^{jw} |")
        errorlog.append(self.paths, [dict(row, week=9)], TODAY)
        second = self.read(path)
        self.assertTrue(second.startswith(first), "the earlier text is untouched")
        self.assertEqual(second.count("| Date | Module"), 1, "the header is written once")
        rows = errorlog.read(self.paths)
        self.assertEqual([r["week"] for r in rows], ["8", "9"])
        self.assertEqual(rows[0]["problem"], "DTFT of | a delta")

    def test_session_logs_only_slips(self):
        self.go("a", "b", "c", model=Model(verdict="partial"))
        rows = errorlog.read(self.paths)
        self.assertTrue(rows)
        self.assertTrue(all(r["mistake"] in S["mistake_types"] for r in rows))
        self.assertEqual({r["module"] for r in rows}, {"Signals and Systems"})
        self.out.clear()
        before = len(rows)
        self.go("a", model=Model(verdict="right"))
        self.assertEqual(len(errorlog.read(self.paths)), before, "right answers add nothing")

    def test_weak_reads_the_log(self):
        errorlog.append(self.paths, [{"date": "2026-12-03", "module": "Signals and Systems", "week": 8,
                                      "problem": "p", "mistake": "sign", "fix": "f"}], TODAY)
        chat.PATHS = self.paths
        self.addCleanup(setattr, chat, "PATHS", None)
        self.assertIn("Error log (1 slip(s) in Signals and Systems)", chat.weak_topics("Signals and Systems"))


class CardsSwitchTests(SessionFixture):
    def test_formula_only_by_default_and_switchable(self):
        with open(os.path.join(REPO, "tutor", "tutor.json"), encoding="utf-8-sig") as f:
            shipped = json.load(f)
        self.assertTrue(shipped["cards"]["anki_kinds"]["formula_only"], "on in the shipped config")
        switch = conf.CONFIG["cards"]["anki_kinds"]
        switch["formula_only"] = True
        self.assertEqual(cards.active_kinds(), switch["kinds"])
        switch["formula_only"] = False
        self.assertGreater(len(cards.active_kinds()), len(switch["kinds"]))

    def test_generation_asks_only_for_the_formula_kinds(self):
        conf.CONFIG["cards"]["anki_kinds"]["formula_only"] = True
        asked = []

        def call(system, user, **_kw):
            asked.append(user)
            return json.dumps({"cards": []})
        src = next(s for s in __import__("tutor.sources", fromlist=["x"]).collect(self.paths, self.module))
        cards.generate(self.module, src, calls={e: call for e in conf.CONFIG["cards"]["engines"]}, paths=self.paths)
        self.assertTrue(asked)
        text = "\n".join(asked)
        self.assertIn('(kind: "recall")', text)
        for kind in ("method", "problem", "tutorial"):
            self.assertNotIn(f'(kind: "{kind}")', text)


class CliTests(SessionFixture):
    def test_session_command_is_wired(self):
        import io
        import unittest.mock as mock
        with mock.patch("builtins.input", side_effect=EOFError), mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            code = cli.main(["session", "Signals and Systems", "--week", "8", "--vault", self.vault, "--state", self.state],
                            calls={S["engine"]: self.model})
        self.assertEqual(code, 0)
        self.assertIn("study session", out.getvalue())

    def test_no_material_is_said_not_invented(self):
        out = []
        code = session.run(self.paths, self.module, 12, calls={S["engine"]: self.model}, ask=self.replies(),
                           say=out.append, today=TODAY)
        self.assertEqual(code, 1)
        self.assertEqual(self.model.log, [])


if __name__ == "__main__":
    unittest.main()
