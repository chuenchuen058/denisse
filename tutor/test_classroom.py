"""tutor/classroom.py: the classroom lesson -- a fixture vault, a fake model, scripted answers.

Never touches the real vault, memory/, Ollama, Claude or the network.

    .venv\\Scripts\\python.exe -m unittest tutor.test_classroom -v
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import sys
import unittest
import unittest.mock as mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import classroom, conf, errorlog, model, teach  # noqa: E402
from tutor import __main__ as cli  # noqa: E402
from tutor.session_conf import S  # noqa: E402
from tutor.test_session import NOTE  # noqa: E402
from tutor.test_tutor import MODULES, SS, Fixture  # noqa: E402

C = classroom.C
TODAY = dt.date(2026, 12, 14)
LECTURE = [
    "The Laplace transform of a derivative is s times the transform minus the initial value",
    "A pole in the right half plane makes the system unstable",
    "The final value theorem gives the limit of s times the transform as s goes to zero",
    "Partial fractions split a rational transform into simple terms before inverting each one",
]
OUTSIDE = "The Riemann zeta function has its nontrivial zeros on the critical line"
SECRET = "COURSEWORK ONLY the answer to question two is forty two exactly as marked"


class Model:
    """The fake model: a lesson, classmates' questions and marks, by the kind of prompt it is given."""

    def __init__(self, verdict="right", steps=None, outside_classmate=False):
        self.log, self.verdict = [], verdict
        self.steps = C["step_count"] if steps is None else steps
        self.outside_classmate = outside_classmate

    def kind(self, user):
        if "Teach this week's material as a lesson" in user:
            return "lesson"
        if "Write the questions these classmates ask" in user:
            return "classmates"
        if "REFERENCE parts" in user:
            return "mark"
        raise AssertionError("unexpected prompt: " + user[:80])

    def __call__(self, system, user, **_kw):
        kind = self.kind(user)
        self.log.append((kind, user))
        if kind == "lesson":
            return json.dumps({"title": "Laplace", "steps": [
                {"title": f"step {k}", "explain": f"Explaining {LECTURE[k % len(LECTURE)]}.",
                 "working": f"w{k}", "quote": LECTURE[k % len(LECTURE)],
                 "check": {"question": f"check {k}?", "parts": [{"part": f"part {k}", "quote": LECTURE[k % len(LECTURE)]}]}}
                for k in range(self.steps + 2)]})   # more than asked for: the lesson keeps step_count
        if kind == "classmates":
            keys = [line.split(":")[0].strip("- ").strip() for line in user.split("in this order:\n")[1].split("\n\n")[0]
                    .splitlines()]
            qs = [{"who": k, "question": f"{k} asks about it?", "answer": f"Because {LECTURE[i]}.",
                   "quote": LECTURE[i]} for i, k in enumerate(keys)]
            if self.outside_classmate:
                qs.append({"who": keys[0], "question": "outside?", "answer": OUTSIDE, "quote": OUTSIDE})
                qs = [qs[-1]] + qs[1:]   # the first classmate's only question is from outside the notes
            return json.dumps({"questions": qs})
        block = user.split("REFERENCE parts:")[1].split("His answer:")[0]
        n = sum(1 for line in block.splitlines() if line[:1].isdigit() and ". " in line[:4])
        return json.dumps({"parts": [{"n": i, "verdict": self.verdict, "mistake_type": "sign",
                                      "comment": "check the sign", "fix": f"fix {i}"} for i in range(1, n + 1)]})


class ClassroomFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.module = next(m for m in conf.modules(self.paths) if m.code == "5CCYB020")
        self.note(os.path.join(MODULES, SS, "Week 6", "Signals and Systems Week 6.md"),
                  NOTE.format(w=6, body=". ".join(LECTURE) + "."))
        self.out, self.model = [], Model()

    def replies(self, *answers):
        queue = list(answers)

        def ask(prompt):
            self.out.append("PROMPT " + prompt)
            if not queue:
                raise EOFError
            return queue.pop(0)
        return ask

    def go(self, *answers, week=6, topic="", model=None, write=False):
        return classroom.run(self.paths, self.module, week, topic, calls={C["engine"]: model or self.model},
                             ask=self.replies(*answers), say=self.out.append, today=TODAY, write=write)

    def all_answers(self, answer="my answer"):
        """Enough answers for the whole class: per step, each classmate (blank: the teacher answers) then the check."""
        per_step = [""] * int(C["classmates_per_step"]) + [answer]
        return per_step * int(C["step_count"])


class LessonTests(ClassroomFixture):
    def test_lesson_has_the_configured_number_of_steps(self):
        self.assertEqual(self.go(*self.all_answers()), 0)
        shown = [o for o in self.out if o.startswith("\n--- Step ")]
        self.assertEqual(len(shown), C["step_count"])
        self.assertIn(f"/{C['step_count']}:", shown[0])
        self.assertTrue(any(o == C["say"]["source"].format(source="Signals and Systems Week 6") for o in self.out),
                        "each step names its source file")

    def test_step_count_follows_config(self):
        self.addCleanup(C.__setitem__, "step_count", C["step_count"])
        C["step_count"] = 2
        self.go(*([""] * int(C["classmates_per_step"]) + ["a"]) * 2)
        self.assertEqual(len([o for o in self.out if o.startswith("\n--- Step ")]), 2)
        self.assertIn("exactly 2 steps", next(u for k, u in self.model.log if k == "lesson"))

    def test_ungrounded_steps_are_not_taught(self):
        m = Model()
        real = m.__call__

        def call(system, user, **kw):
            reply = real(system, user, **kw)
            if m.kind(user) == "lesson":
                data = json.loads(reply)
                for step in data["steps"]:
                    step["quote"] = OUTSIDE
                return json.dumps(data)
            return reply
        self.assertEqual(self.go(model=call), 1)
        self.assertFalse([o for o in self.out if o.startswith("\n--- Step ")])


class ClassmateTests(ClassroomFixture):
    def test_each_step_has_classmate_questions_grounded_in_the_material(self):
        self.go(*self.all_answers())
        asked = [o for o in self.out if o.startswith("\n") and " asks about it?" in o]
        self.assertEqual(len(asked), C["step_count"] * int(C["classmates_per_step"]))
        roles = {p["role"] for p in C["personas"]}
        self.assertTrue(all(any(r in o for r in roles) for o in asked))
        answers = [o for o in self.out if o.startswith(teach.don.ctx()["tutor"] + ": Because")]
        self.assertEqual(len(answers), len(asked))
        self.assertTrue(all(any(line in o for line in LECTURE) for o in answers), "answers come from the notes")

    def test_a_classmate_question_from_outside_the_notes_is_dropped(self):
        self.go(*self.all_answers(), model=Model(outside_classmate=True))
        text = "\n".join(self.out)
        self.assertNotIn(OUTSIDE, text)
        self.assertNotIn("outside?", text)

    def test_personas_come_from_config(self):
        self.go(*self.all_answers())
        user = next(u for k, u in self.model.log if k == "classmates")
        for p in C["personas"][:int(C["classmates_per_step"])]:
            self.assertIn(p["key"], user)
            self.assertIn(p["asks"], user)

    def test_he_can_answer_a_classmate_first_and_is_marked(self):
        answers = self.all_answers()
        answers[0] = "my own go at Sam's question"
        self.go(*answers)
        first_q = next(i for i, o in enumerate(self.out) if " asks about it?" in o)
        marked = next(i for i, o in enumerate(self.out) if o.startswith("  - "))
        teacher = next(i for i, o in enumerate(self.out) if o.startswith(teach.don.ctx()["tutor"] + ": Because"))
        self.assertLess(first_q, marked)
        self.assertLess(marked, teacher, "his answer is marked before the teacher answers")


class MarkingTests(ClassroomFixture):
    def test_each_step_is_marked_before_the_next_starts(self):
        self.go(*self.all_answers())
        steps = [i for i, o in enumerate(self.out) if o.startswith("\n--- Step ")]
        checks = [i for i, o in enumerate(self.out) if o == "PROMPT " + C["say"]["ask_check"]]
        marks = [i for i, o in enumerate(self.out) if o.startswith("  - ")]
        self.assertEqual(len(checks), C["step_count"])
        for k in range(len(steps) - 1):
            between = [m for m in marks if checks[k] < m < steps[k + 1]]
            self.assertTrue(between, f"step {k + 1}'s check is marked before step {k + 2}")

    def test_a_wrong_answer_lands_in_the_error_log(self):
        self.go(*self.all_answers("nonsense"), model=Model(verdict="wrong"), write=True)
        rows = errorlog.read(self.paths)
        self.assertEqual(len(rows), C["step_count"])
        self.assertEqual({r["module"] for r in rows}, {"Signals and Systems"})
        self.assertEqual({r["week"] for r in rows}, {"6"})
        self.assertTrue(all(r["mistake"] in S["mistake_types"] for r in rows))
        self.assertTrue(any("You got wrong" in o or o == C["say"]["recap_wrong"] for o in self.out))

    def test_right_answers_log_nothing(self):
        self.go(*self.all_answers(), write=True)
        self.assertEqual(errorlog.read(self.paths), [])

    def test_a_dry_run_marks_but_writes_nothing(self):
        self.go(*self.all_answers("nonsense"), model=Model(verdict="wrong"), write=False)
        self.assertTrue([o for o in self.out if o.startswith("  - ")], "still marked and said")
        self.assertEqual(errorlog.read(self.paths), [])
        self.assertFalse(os.path.exists(errorlog.path(self.paths)))
        self.assertFalse(os.path.exists(teach.lessons_path(self.paths, self.module)))

    def test_quit_ends_the_class(self):
        self.assertEqual(self.go("", "", S["faded"]["quit_replies"][0]), 0)
        self.assertIn(C["say"]["ended"], self.out)

    def test_marking_runs_under_the_classroom_job_and_model(self):
        seen = []

        def call(system, user, **kw):
            seen.append((self.model.kind(user), model._JOB.get(), model._MODEL.get(), model._THINK.get()))
            return self.model(system, user, **kw)
        self.go(*self.all_answers(), model=call)
        self.assertIn("mark", {k for k, *_ in seen})
        self.assertEqual({tuple(x[1:]) for x in seen}, {(C["job"], C["model"] or None, C["think"])})
        self.assertIn(C["job"], conf.CONFIG["model"]["route_jobs"])


class RecapTests(ClassroomFixture):
    def test_recap_and_revise_list_go_to_the_lessons_note(self):
        self.go(*self.all_answers("bad"), model=Model(verdict="wrong"), write=True)
        note = self.read(teach.lessons_path(self.paths, self.module))
        self.assertIn(C["note"]["wrong_heading"], note)
        self.assertIn(C["note"]["revise_heading"], note)
        revise = note.split(C["note"]["revise_heading"])[1].strip().splitlines()
        self.assertEqual(len([line for line in revise if line.startswith("- ")]), C["revise_count"])
        self.assertIn("Signals and Systems Week 6", note)

    def test_revise_items_prefer_wrong_then_partial_then_untested_steps(self):
        steps = [{"title": f"t{n}", "explain": f"e{n}"} for n in range(1, 4)]
        missed = [(2, "t2", {"state": S["verdicts"]["partial"], "fix": "pfix", "part": "p"}),
                  (3, "t3", {"state": S["verdicts"]["wrong"], "fix": "wfix", "part": "w"})]
        items = classroom.revise_items(missed, steps, 3)
        self.assertEqual(len(items), 3)
        self.assertIn("wfix", items[0])
        self.assertIn("pfix", items[1])
        self.assertIn("t1", items[2])


class CourseworkTests(ClassroomFixture):
    def setUp(self):
        super().setUp()
        self.note(os.path.join(MODULES, SS, "Week 6", "Coursework 2 brief.md"),
                  "---\nname: cw2\ntags: [module]\n---\n# CW2\n\n" + SECRET + ".\n" + "x" * 150)
        self.note(os.path.join(MODULES, SS, "Week 6", "Problem sheet 6.md"),
                  "---\nname: ps6\ntags: [module, assessed]\n---\n# Sheet\n\n" + SECRET + ".\n" + "y" * 150)
        self.note(os.path.join(MODULES, SS, "Week 7", "Assessed coursework 3.md"),
                  "---\nname: cw3\ntags: [module]\n---\n# CW3\n\n" + SECRET + ".\n" + "z" * 150)

    def test_coursework_files_are_never_read(self):
        self.go(*self.all_answers())
        sent = "\n".join(u for _k, u in self.model.log)
        self.assertNotIn(SECRET, sent)
        self.assertTrue(any(o.startswith("Left out as assessed coursework") for o in self.out))

    def test_a_coursework_topic_is_refused_before_any_model_call(self):
        self.assertEqual(self.go(topic="coursework 2 question 3"), 1)
        self.assertEqual(self.model.log, [])
        self.assertIn("won't work through it", self.out[0])

    def test_a_coursework_item_named_as_the_topic_is_refused(self):
        self.assertEqual(self.go(topic="Q2 table"), 1)   # the fixture's Coursework note item
        self.assertEqual(self.model.log, [])

    def test_a_week_of_only_coursework_is_refused(self):
        self.assertEqual(self.go(week=7), 1)
        self.assertEqual(self.model.log, [])
        self.assertIn("only assessed coursework", self.out[0])


class ConfigTests(unittest.TestCase):
    def test_config_and_defaults_match(self):
        def load(name):
            with open(os.path.join(REPO, "tutor", name), encoding="utf-8-sig") as f:
                return json.load(f)
        self.assertEqual(load(classroom.CONFIG_FILE), load(classroom.DEFAULTS_FILE))
        self.assertEqual(classroom.load_config(), load(classroom.DEFAULTS_FILE))

    def test_engine_job_and_routing_exist(self):
        self.assertIn(C["engine"], conf.CONFIG["cards"]["engines"])
        import model_routing
        self.assertIn(conf.CONFIG["model"]["route_jobs"][C["job"]], model_routing.jobs())
        self.assertIn("classroom", conf.CONFIG["git"]["messages"])
        self.assertIn("classroom", conf.CONFIG["rules"]["handoff"]["commands"])

    def test_personas_are_well_formed(self):
        self.assertTrue(C["personas"])
        for p in C["personas"]:
            self.assertTrue(all(p.get(k) for k in ("key", "name", "role", "asks")), p)
        self.assertEqual(len({p["key"] for p in C["personas"]}), len(C["personas"]))

    def test_classroom_model_is_used_unless_routing_pins_one(self):
        import tempfile
        import model_routing
        env = model_routing.override_env()
        with mock.patch.dict(os.environ, {env: ""} if env else {}):
            with model.job(C["job"]), model.own_model("own:1b"):
                self.assertEqual(model.model_name(), "own:1b")
            with tempfile.TemporaryDirectory() as tmp:
                pinned = os.path.join(tmp, "routing.json")
                with open(pinned, "w", encoding="utf-8") as f:
                    json.dump({"jobs": {conf.CONFIG["model"]["route_jobs"][C["job"]]: {"model": "pinned:1b"}}}, f)
                with mock.patch.dict(os.environ, {"MODEL_ROUTING": pinned}), model.job(C["job"]), \
                        model.own_model("own:1b"):
                    self.assertEqual(model.model_name(), "pinned:1b")
        with model.job(C["job"]), model.own_model(None):
            self.assertIsNone(model._MODEL.get())

    def test_think_setting_reaches_the_call(self):
        with model.think(True):
            self.assertTrue(model._THINK.get())
        self.assertIsNone(model._THINK.get())


class CliTests(ClassroomFixture):
    def test_classroom_command_is_wired(self):
        with mock.patch("builtins.input", side_effect=EOFError), mock.patch("sys.stdout", new_callable=io.StringIO) as out, \
                mock.patch.object(classroom.don, "commit"), mock.patch.object(classroom.rules, "handoff"):
            code = cli.main(["classroom", "Signals and Systems", "--week", "6", "--vault", self.vault,
                             "--state", self.state], calls={C["engine"]: self.model})
        self.assertEqual(code, 0)
        self.assertIn("classroom", out.getvalue())


if __name__ == "__main__":
    unittest.main()
