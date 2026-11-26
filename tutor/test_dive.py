"""tutor/dive.py: the daily dive -- a fixture vault, a fake model, a clock the test moves.

Never touches the real vault, memory/, Ollama, Claude or the network: the
vault is built in a temp folder (make_vault, which atrium/test_dive.py uses
too), the model is a function, the learner model's store and note are
pointed into the fixture, and any engine a test did not fake refuses.

    .venv\\Scripts\\python.exe -m unittest tutor.test_dive -v
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import cards, conf, dive, don, rules  # noqa: E402
from tutor import __main__ as cli  # noqa: E402

CFG = conf.CONFIG
_K = CFG["dive"]
MODULES = os.path.join(*CFG["paths"]["modules"])
SS, EM = "5CCYB020 Signals and Systems", "5CCYB010 Electromagnetism"
SECRET = "COURSEWORK-ONLY the answer to question 2 is forty-two"
T0 = dt.datetime(2026, 11, 25, 9, 0, 0)
CANDIDATES = dive.candidates  # the real one: DiveFixture.only() patches the module's
MARKING = '"verdict"'  # in a marking prompt's schema, not in a prompt writer's
COVERED = "electromagnetism"  # a module whose every topic has a note (Signals has UNCOVERED)

# module folder -> {week: (topic, what the tutor note says about it)}
TAUGHT = {
    SS: {3: ("Convolution", "Convolution of two signals slides one over the other and integrates the product. "
                            "Convolution is commutative and associative; convolution with a Dirac delta returns the signal."),
         4: ("Fourier transform", "The Fourier transform writes a signal as a sum of complex exponentials. The Fourier "
                                  "transform is linear; a time shift multiplies it by a phase; Parseval says energy is kept."),
         5: ("Laplace transform", "The Laplace transform turns a derivative into multiplication by s. The Laplace "
                                  "transform needs its region of convergence stated; poles in the right half plane mean unstable."),
         6: ("Sampling theorem", "The sampling theorem: sampling above twice the highest frequency loses nothing. "
                                 "Below that rate the sampling aliases, and no filter afterwards undoes aliasing.")},
    EM: {1: ("Coulomb force", "The Coulomb force between two charges falls with the square of the distance. The Coulomb "
                              "force acts along the line joining them and obeys superposition."),
         2: ("Gauss law", "Gauss law: the flux through a closed surface equals the enclosed charge over epsilon zero. "
                          "Gauss law is most useful with symmetry: spheres, cylinders and planes."),
         3: ("Electric potential", "The electric potential is the work per unit charge; the field is minus the gradient "
                                   "of the electric potential. Electric potential is a scalar, so it adds simply."),
         4: ("Capacitance", "Capacitance is charge per volt. Capacitance of parallel plates grows with area and falls "
                            "with separation; a dielectric raises capacitance.")},
}
UNCOVERED = "Quantum chromodynamics"  # in the Signals topic map (week 6) but in no note


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def make_vault(root: str) -> conf.Paths:
    """A small vault with two modules, a tutor note and a topic per week, their topic maps, one
    topic no note covers, and a coursework note the dive must never read."""
    vault = os.path.join(root, "vault")
    paths = conf.Paths(vault=vault, state=os.path.join(root, "state"))
    marker = CFG["sources"]["generated_marker"]
    for folder, weeks in TAUGHT.items():
        code, title = conf.split_folder(folder)
        module = conf.Module(os.path.join(vault, MODULES, folder), code, title)
        listed = []
        for week, (topic, text) in weeks.items():
            from tutor import notes
            _write(notes.note_path(module, week),
                   f"---\nname: {module.slug}-week-{week}-tutor\nweek: {week}\n{marker[0]}: {marker[1]}\n---\n"
                   f"# {title} Week {week}\n\n{text}\n")
            listed.append({"name": topic, "lectures": [week], "prerequisites": [], "coursework": []})
        if folder == SS:
            listed.append({"name": UNCOVERED, "lectures": [6], "prerequisites": [], "coursework": []})
        don.save_json(paths, CFG["paths"]["topics_file"].format(slug=module.slug),
                      {"module": title, "code": code, "updated": "2026-11-20", "topics": listed})
    _write(os.path.join(vault, MODULES, SS, "Coursework", "Coursework.md"),
           "---\nname: signals-coursework\ntags: [module]\n---\n# Coursework\n\n"
           f"Fourier transform and Laplace transform and Convolution and Sampling theorem questions. {SECRET}. "
           "More words so the note is long enough to count as a source for the module.\n")
    return paths


def fake_model(log, tier=None, correct=True, covered=True, fail=False, quote=None):
    """Writes a prompt naming its topic, or marks: `tier` (a key, or a function of the answer);
    `correct` False = the wrong verdict, `covered` False = the notes do not state it;
    `quote` = what it says the notes state (None: a line really in the notes it was given)."""
    def call(system, user):
        log.append(user)
        if MARKING not in user:  # the prompt writer's schema
            topic = user.split("Topic: ", 1)[1].split(".", 1)[0]
            return json.dumps({"prompt": f"Name one property of {topic} (#{len(log)})."})
        if fail:
            raise cards.model.ModelError("the model is busy")
        answer = user.split("as he typed it:\n", 1)[1].split("\n", 1)[0]
        key = tier(answer) if callable(tier) else tier or _K["tiers"][0]["key"]
        lines = [ln for ln in user.split("NOTES:\n", 1)[1].splitlines() if ln and not ln.startswith(("=", "#"))]
        words = _K["mark"]["verdicts"]
        verdict = words["unsupported"] if not covered else words["right"] if correct else words["wrong"]
        return json.dumps({"notes_say": lines[0] if quote is None else quote,
                           "verdict": verdict.upper(), "tier": key if correct else "",
                           "explanation": f"Marked '{answer}' from the notes."})
    return call


class Clock:
    def __init__(self, at=T0):
        self.t = at

    def __call__(self):
        return self.t

    def tick(self, seconds):
        self.t += dt.timedelta(seconds=seconds)
        return self.t


class DiveFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="denisse-dive-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.paths = make_vault(self.tmp)
        self.log = []
        self.calls = {"local": fake_model(self.log)}
        self.clock = Clock()
        store = pathlib.Path(self.paths.vault, "Dev", "learner", "model.json")
        note = pathlib.Path(self.paths.vault, "Atlas", "Concepts", "Learning", "Learner-Model.md")

        def refuse(*a, **k):
            raise cards.model.ModelError("real engine refused in tests")
        for target in (unittest.mock.patch.multiple("learner.core", STORE=store, NOTE=note),
                       unittest.mock.patch.object(cards.model, "ollama_call", refuse)):
            target.start()
            self.addCleanup(target.stop)
        rules.reset()
        self.addCleanup(rules.reset)
        dive._SOURCES.clear()

    def marks(self, **kw):
        self.calls = {"local": fake_model(self.log, **kw)}

    def start(self, module=""):
        return dive.start(self.paths, module, self.clock(), self.calls)

    def answer(self, v, text="it is linear", after=5, **kw):
        self.clock.tick(after)
        return dive.answer(self.paths, v["current"]["n"], text, self.clock(), self.calls, **kw)

    def next(self):
        return dive.next_prompt(self.paths, self.clock(), self.calls)

    def finish(self, v, text="it is linear"):
        """Answer every prompt left; the day's last view."""
        while v["current"]:
            self.answer(v, text)
            v = self.next()
        return v

    def marking_calls(self):
        return [u for u in self.log if MARKING in u]

    def day(self, date=None):
        return dive.load(self.paths)["days"][(date or self.clock().date()).isoformat()]

    def only(self, topic, folder=SS):
        """Today's dive on one topic alone (count 1), for a test about one prompt."""
        code, title = conf.split_folder(folder)
        cand = [{"module": conf.slug(title), "module_title": title, "code": code, "topic": topic, "weeks": [1],
                 "weight": 1.0, "weak": False, "review": False}]
        for p in (unittest.mock.patch.object(dive, "candidates", return_value=cand),
                  unittest.mock.patch.object(dive, "_grounded", return_value=True),  # drawn whatever the notes hold
                  unittest.mock.patch.dict(_K, count=1)):
            p.start()
            self.addCleanup(p.stop)
        return self.start()


class SetTests(DiveFixture):
    def test_one_date_and_seed_is_one_set(self):
        today = self.clock().date()
        cands = dive.candidates(self.paths, today)
        self.assertEqual(len(cands), 9)  # eight taught topics and the one no note covers
        first = [(c["module"], c["topic"]) for c in dive.draw(cands, today)]
        self.assertEqual(len(first), _K["count"])
        self.assertEqual(len(set(first)), _K["count"])  # no topic twice while there are enough
        self.assertEqual(first, [(c["module"], c["topic"]) for c in dive.draw(list(cands), today)])
        other_day = [(c["module"], c["topic"]) for c in dive.draw(cands, today + dt.timedelta(days=1))]
        other_seed = [(c["module"], c["topic"]) for c in dive.draw(cands, today, seed="another")]
        self.assertNotEqual(first, other_day)
        self.assertNotEqual(first, other_seed)

    def test_the_day_keeps_its_prompts(self):
        v = self.start()
        drawn = [(p["module"], p["topic"]) for p in self.day()["prompts"]]
        self.assertEqual(drawn, [(c["module"], c["topic"])
                                 for c in dive.pick(self.paths, dive.candidates(self.paths, T0.date()), T0.date())])
        self.assertEqual(len(set(drawn)), _K["count"])
        with unittest.mock.patch.dict(_K, count=9):  # every candidate asked for: the one no note covers is left out
            every = dive.pick(self.paths, dive.candidates(self.paths, T0.date()), T0.date())
        self.assertEqual(len({c["topic"] for c in every}), 8)
        self.assertNotIn(UNCOVERED, [c["topic"] for c in every])
        wording = v["current"]["prompt"]
        self.clock.tick(3)
        again = self.start("electromagnetism")  # later the same day, another module asked for: the same set
        self.assertEqual(again["current"]["prompt"], wording)
        self.assertEqual([(p["module"], p["topic"]) for p in self.day()["prompts"]], drawn)
        self.assertEqual(again["current"]["left_s"], _K["seconds"] - 3)  # and the countdown went on
        self.assertEqual(len(self.log), 1)  # the wording was written once

    def test_a_module_can_be_named_and_fewer_topics_come_round_again(self):
        v = self.start("electromagnetism")
        day = self.day()
        self.assertEqual({p["module_title"] for p in day["prompts"]}, {"Electromagnetism"})
        self.assertEqual(len(day["prompts"]), _K["count"])
        self.assertEqual(len({p["topic"] for p in day["prompts"][:4]}), 4)  # every topic once before any twice
        self.assertEqual(v["count"], _K["count"])
        with self.assertRaisesRegex(dive.DiveError, "no module called 'astrology'"):
            dive.start(self.paths, "astrology", self.clock.tick(86400), self.calls)

    def test_recent_weak_and_due_topics_weigh_more(self):
        today = self.clock().date()
        w = _K["pick"]["weights"]
        by = lambda cands: {c["topic"]: c for c in cands}  # noqa: E731
        plain = by(dive.candidates(self.paths, today))
        self.assertEqual(plain["Sampling theorem"]["weight"], w["base"] + w["recent"])  # the latest week
        self.assertGreater(plain["Sampling theorem"]["weight"], plain["Laplace transform"]["weight"])
        self.assertGreater(plain["Laplace transform"]["weight"], plain["Convolution"]["weight"])
        don.save_json(self.paths, CFG["don"]["anki_file"].format(slug="signals-and-systems"), {"weak": ["Convolution"]})
        data = dive.load(self.paths)
        data["review"][dive.review_key("electromagnetism", "Coulomb force")] = {"due": today.isoformat()}
        data["review"][dive.review_key("electromagnetism", "Gauss law")] = {
            "due": (today + dt.timedelta(days=2)).isoformat()}
        after = by(dive.candidates(self.paths, today, data=data))
        self.assertEqual(after["Convolution"]["weight"], plain["Convolution"]["weight"] + w["weak"])
        self.assertTrue(after["Convolution"]["weak"])
        self.assertEqual(after["Coulomb force"]["weight"], plain["Coulomb force"]["weight"] + w["review"])
        self.assertEqual(after["Gauss law"]["weight"], plain["Gauss law"]["weight"])  # not due yet

    def test_nothing_to_dive_on_is_said(self):
        shutil.rmtree(self.paths.data_dir)
        with self.assertRaisesRegex(dive.DiveError, "nothing to dive on"):
            self.start()
        self.assertEqual(dive.status(self.paths, self.clock())["status"], "none")


class MarkingTests(DiveFixture):
    def test_each_answer_is_marked_before_the_next_prompt(self):
        v = self.start()
        self.assertEqual((v["status"], v["current"]["n"], v["current"]["left_s"]), ("running", 1, _K["seconds"]))
        self.assertEqual(v["results"], [])
        v = self.answer(v, "it is linear")
        self.assertIsNone(v["current"])
        self.assertEqual(v["last"], 1)
        r = v["results"][0]
        tier = _K["tiers"][0]
        self.assertEqual((r["state"], r["tier"], r["points"], r["metres"]),
                         (dive.MARKED, tier["name"], tier["points"], tier["points"] * _K["metres_per_point"]))
        self.assertIn("it is linear", r["explanation"])
        self.assertTrue(r["sources"] and all(s.startswith("[[") for s in r["sources"]))
        self.assertEqual(len(self.log), 2)  # prompt 1 written, answer 1 marked: prompt 2 not written yet
        self.assertEqual(self.day()["prompts"][1]["prompt"], "")
        v = self.next()
        self.assertEqual(v["current"]["n"], 2)
        self.assertEqual(len(self.log), 3)

    def test_the_tier_is_the_models_and_points_become_metres(self):
        order = [t["key"] for t in _K["tiers"]] + ["not-a-tier"]
        self.marks(tier=lambda answer: order[int(answer)])
        v = self.start(COVERED)
        for i in range(_K["count"]):
            v = self.answer(v, str(i))
            v = self.next()
        points = [t["points"] for t in _K["tiers"]] + [_K["tiers"][0]["points"]]  # an unknown tier: the first
        self.assertEqual([r["points"] for r in v["results"]], points)
        self.assertEqual(v["points"], sum(points))
        self.assertEqual(v["depth_m"], sum(points) * _K["metres_per_point"])
        self.assertEqual(v["max_m"], _K["count"] * max(t["points"] for t in _K["tiers"]) * _K["metres_per_point"])
        self.assertEqual(dive.tier_for(_K["tiers"][-1]["name"].upper()), _K["tiers"][-1])  # by name too

    def test_a_correct_mark_says_when_the_notes_do_not_state_it(self):
        v = self.answer(self.start(COVERED), "it obeys superposition")
        r = self.day()["prompts"][0]["result"]
        self.assertTrue(r["backed"])  # the marker's quote is really in the notes
        self.assertEqual(v["results"][0]["explanation"], "Marked 'it obeys superposition' from the notes.")
        self.assertIn("notes_say", self.marking_calls()[0])  # asked for, before the verdict
        self.marks(quote="charges repel because they dislike each other")
        v = self.answer(self.next(), "it is a scalar")
        r = self.day()["prompts"][1]["result"]
        self.assertEqual((r["state"], r["backed"], r["points"]), (dive.MARKED, False, _K["tiers"][0]["points"]))
        self.assertTrue(r["explanation"].endswith(_K["mark"]["unbacked"].format(**don.ctx())))

    def test_a_wrong_answer_and_an_empty_one_score_nothing(self):
        self.marks(correct=False)
        v = self.answer(self.start(), "it is periodic")
        self.assertEqual((v["results"][0]["state"], v["results"][0]["points"], v["depth_m"]), (dive.WRONG, 0, 0))
        asked = len(self.marking_calls())
        v = self.answer(self.next(), "   ")
        self.assertEqual((v["results"][1]["state"], v["results"][1]["explanation"]), (dive.WRONG, _K["say"]["empty"]))
        self.assertEqual(len(self.marking_calls()), asked)  # nothing to mark: no model call

    def test_out_of_time_scores_nothing_and_asks_no_model(self):
        self.marks(tier=_K["tiers"][-1]["key"])
        late = _K["seconds"] + _K["grace_s"] + 1
        v = self.answer(self.start(), "a perfect answer", after=late)
        r = v["results"][0]
        self.assertEqual((r["state"], r["points"]), (dive.EXPIRED, 0))
        self.assertEqual(r["explanation"], _K["say"]["expired"].format(seconds=_K["seconds"]))
        self.assertEqual(self.marking_calls(), [])
        v = self.answer(self.next(), "typed as the page's countdown ran out", after=1, expired=True)
        self.assertEqual(v["results"][1]["state"], dive.EXPIRED)  # the page said so: the server agrees
        self.assertEqual(self.marking_calls(), [])
        v = self.next()  # shown, then walked away from
        self.clock.tick(late)
        v = self.next()
        self.assertEqual((v["last"], v["results"][2]["state"], v["current"]), (3, dive.EXPIRED, None))
        v = self.answer(self.next(), "inside the grace", after=_K["seconds"] + _K["grace_s"])
        self.assertEqual(v["results"][3]["state"], dive.MARKED)
        self.assertEqual(v["depth_m"], _K["tiers"][-1]["points"] * _K["metres_per_point"])

    def test_only_the_open_prompt_can_be_answered(self):
        v = self.start()
        with self.assertRaises(dive.DiveError):
            dive.answer(self.paths, 2, "x", self.clock(), self.calls)
        self.answer(v)
        with self.assertRaises(dive.DiveError):  # already answered: one answer each
            dive.answer(self.paths, 1, "a better one", self.clock(), self.calls)

    def test_one_scored_dive_a_day(self):
        v = self.finish(self.start(COVERED))
        self.assertEqual((v["status"], v["answered"], v["current"]), ("done", _K["count"], None))
        depth, calls = v["depth_m"], len(self.log)
        self.assertEqual(depth, _K["count"] * _K["tiers"][0]["points"] * _K["metres_per_point"])
        self.marks(tier=_K["tiers"][-1]["key"])
        again = self.start()
        self.assertEqual((again["status"], again["depth_m"], again["current"]), ("done", depth, None))
        self.assertEqual(again["said"], _K["say"]["locked"].format(depth=depth, max=v["max_m"], **don.ctx()))
        self.assertEqual(len(self.log), calls)  # no prompt written, nothing marked
        with self.assertRaises(dive.DiveError):
            dive.answer(self.paths, 1, "again", self.clock(), self.calls)
        self.assertEqual(dive.load(self.paths)["best"], {"depth_m": depth, "date": T0.date().isoformat()})
        self.clock.tick(86400)  # tomorrow: a new set, the old day kept, the best beaten
        v = self.finish(self.start(COVERED))
        data = dive.load(self.paths)
        self.assertEqual(sorted(data["days"]), [T0.date().isoformat(), self.clock().date().isoformat()])
        self.assertEqual(data["days"][T0.date().isoformat()]["depth_m"], depth)
        self.assertEqual(data["best"]["date"], self.clock().date().isoformat())
        self.assertGreater(data["best"]["depth_m"], depth)

    def test_a_streak_counts_finished_days_in_a_row(self):
        status = lambda: dive.status(self.paths, self.clock())  # noqa: E731
        self.assertEqual(status()["streak"], 0)
        v = self.start(COVERED)
        self.assertEqual(v["streak"], 0)  # under way is not finished
        v = self.finish(v)
        self.assertEqual(v["streak"], 1)
        self.assertEqual(v["results"][0]["tier_key"], _K["tiers"][0]["key"])  # the tier's key, beside its name
        self.clock.tick(86400)
        self.assertEqual(status()["streak"], 1)  # the next day, before its dive: yesterday's still stands
        self.assertEqual(self.finish(self.start(COVERED))["streak"], 2)
        self.clock.tick(2 * 86400)  # a day with no dive went by
        self.assertEqual(status()["streak"], 0)
        self.assertEqual(self.finish(self.start(COVERED))["streak"], 1)

    def test_a_model_that_fails_leaves_the_answer_to_mark_again(self):
        self.marks(fail=True)
        v = self.only("Fourier transform")
        v = self.answer(v, "it is linear")
        r = v["results"][0]
        self.assertEqual((r["state"], r["points"], v["status"], v["unmarked"]), (dive.UNMARKED, 0, "running", 1))
        self.assertIn("the model is busy", r["explanation"])
        self.assertEqual(self.day()["prompts"][0]["answer"], "it is linear")
        self.marks(tier=_K["tiers"][2]["key"])
        v = dive.mark_again(self.paths, self.clock.tick(600), self.calls)  # long after: his answer was in time
        self.assertEqual((v["results"][0]["state"], v["results"][0]["points"], v["status"]),
                         (dive.MARKED, _K["tiers"][2]["points"], "done"))
        with self.assertRaises(dive.DiveError):
            dive.mark_again(self.paths, self.clock(), self.calls)


class GroundingTests(DiveFixture):
    def test_a_prompt_the_notes_do_not_cover_is_not_marked(self):
        v = self.only(UNCOVERED)
        self.assertEqual(v["current"]["prompt"], _K["prompt"]["fallback"].format(
            topic=UNCOVERED, module="Signals and Systems", **don.ctx()))
        self.assertEqual(self.log, [])  # no note to write a prompt from: the model was not asked
        v = self.answer(v, "gluons carry colour charge")
        r = v["results"][0]
        self.assertEqual((r["state"], r["points"], r["sources"]), (dive.REFUSED, 0, []))
        self.assertEqual(r["explanation"], _K["say"]["refused_no_notes"].format(topic=UNCOVERED, **don.ctx()))
        self.assertEqual(self.log, [])  # and nothing was marked
        self.assertEqual(v["status"], "done")
        data = dive.load(self.paths)
        self.assertEqual(data["review"], {})  # neither right nor wrong: no review, no learner belief
        from learner import core
        self.assertEqual(core.load()["beliefs"], [])

    def test_thin_notes_and_an_answer_the_notes_do_not_state_are_not_marked_either(self):
        v = self.only("Fourier transform")
        with unittest.mock.patch.dict(_K["ground"], min_coverage=1.1):
            r = dive.mark(self.paths, dict(self.day()["prompts"][0], answer="it is linear"), self.calls)
        self.assertEqual((r["state"], r["explanation"]),
                         (dive.REFUSED, _K["say"]["refused_thin"].format(topic="Fourier transform", **don.ctx())))
        self.assertEqual(self.marking_calls(), [])
        self.marks(covered=False)  # the marker: it may be true, but the notes do not state it
        v = self.answer(v, "it is its own inverse up to a sign")
        r = v["results"][0]
        self.assertEqual((r["state"], r["points"]), (dive.REFUSED, 0))
        self.assertEqual(r["explanation"], _K["say"]["refused_unsupported"].format(**don.ctx()))
        self.assertEqual(dive.load(self.paths)["review"], {})  # never called wrong: no miss
        self.assertTrue(r["sources"])
        self.calls = {"local": lambda system, user: json.dumps({"explanation": "no verdict at all"})
                      if MARKING in user else "{}"}
        r = dive.mark(self.paths, dict(self.day()["prompts"][0], answer="it is linear"), self.calls)
        self.assertEqual(r["state"], dive.REFUSED)  # no verdict is not a mark

    def test_marking_sees_the_notes_and_never_the_coursework(self):
        v = self.finish(self.start("signals"))
        self.assertEqual(v["status"], "done")
        self.assertTrue(self.marking_calls())
        self.assertFalse([u for u in self.log if SECRET in u])
        asked = [u for u in self.marking_calls() if "Topic: Fourier transform." in u]
        self.assertTrue(asked and all("Parseval says energy is kept" in u.split("NOTES:\n", 1)[1] for u in asked))
        self.assertTrue(all(key in asked[0] for key in (t["key"] for t in _K["tiers"])))
        from tutor import sources
        ss = next(m for m in conf.modules(self.paths) if m.code == "5CCYB020")
        self.assertTrue(any(SECRET in s.text for s in sources.collect(self.paths, ss)))  # it is a source elsewhere
        self.assertFalse(any(SECRET in s.text for s in dive.material_sources(self.paths, ss)))

    def test_a_model_that_writes_no_prompt_gives_the_plain_line(self):
        self.calls = {"local": lambda system, user: "I would rather not."}
        v = self.only("Gauss law", EM)
        self.assertEqual(v["current"]["prompt"], _K["prompt"]["fallback"].format(
            topic="Gauss law", module="Electromagnetism", **don.ctx()))
        self.assertEqual(self.day()["prompts"][0]["by"], dive.FALLBACK)


class FeedbackTests(DiveFixture):
    def test_a_miss_goes_to_the_review_queue_and_the_learner_model(self):
        from learner import core
        self.marks(correct=False)
        v = self.only("Laplace transform")
        v = self.answer(v, "it is periodic")
        today = self.clock().date()
        steps = _K["review"]["intervals_days"]
        key = dive.review_key("signals-and-systems", "Laplace transform")
        queued = dive.load(self.paths)["review"][key]
        self.assertEqual((queued["step"], queued["lapses"], queued["due"]),
                         (0, 1, (today + dt.timedelta(days=steps[0])).isoformat()))
        c = dict(don.ctx(), module="Signals and Systems", topic="Laplace transform")
        beliefs = [b for b in core.load()["beliefs"] if b["status"] == "current"]
        self.assertEqual([b["claim"] for b in beliefs], [_K["learner"]["missed_claim"].format(**c)])
        self.assertEqual((beliefs[0]["area"], beliefs[0]["source"]), (_K["learner"]["area"], "measured"))
        self.assertIn(v["results"][0]["prompt"], beliefs[0]["evidence"])
        # the next day it is due, so it weighs more; answered right, it moves on and the belief is superseded
        self.clock.tick(86400 * steps[0])
        due = {c_["topic"]: c_ for c_ in CANDIDATES(self.paths, self.clock().date())}["Laplace transform"]
        self.assertTrue(due["review"] and due["weak"])
        self.marks()
        data = dive.load(self.paths)
        p = dict(self.day(today)["prompts"][0], answer="needs its region of convergence")
        result = dive.mark(self.paths, p, self.calls)
        dive._settle(self.paths, data, {"date": self.clock().date().isoformat(), "prompts": [p]}, p, result,
                     self.clock(), None)
        self.assertEqual((data["review"][key]["step"], data["review"][key]["due"]),
                         (1, (self.clock().date() + dt.timedelta(days=steps[1])).isoformat()))
        current = [b["claim"] for b in core.load()["beliefs"] if b["status"] == "current"]
        self.assertEqual(current, [_K["learner"]["ok_claim"].format(**c)])

    def test_out_of_time_is_a_miss_too_and_the_last_interval_leaves_the_queue(self):
        v = self.only("Convolution")
        self.answer(v, "late", after=_K["seconds"] + _K["grace_s"] + 5)
        data = dive.load(self.paths)
        key = dive.review_key("signals-and-systems", "Convolution")
        self.assertEqual(data["review"][key]["lapses"], 1)
        p = self.day()["prompts"][0]
        right = {"state": dive.MARKED, "tier": _K["tiers"][0]["key"], "points": _K["tiers"][0]["points"]}
        for _step in _K["review"]["intervals_days"]:
            dive._queue(data, p, right, self.clock().date())
        self.assertNotIn(key, data["review"])


class CommandLineTests(DiveFixture):
    def run_cli(self, answers, **kw):
        said, queue = [], list(answers)

        def ask(prompt):
            said.append(prompt)
            self.clock.tick(4)
            return queue.pop(0)
        code = dive.run_cli(self.paths, COVERED, calls=self.calls, ask=ask, say=said.append, clock=self.clock, **kw)
        return code, said

    def test_a_whole_dive_from_the_command_line(self):
        code, said = self.run_cli(["it is linear"] * _K["count"])
        text = "\n".join(said)
        self.assertEqual(code, 0)
        self.assertIn(f"1/{_K['count']}", text)
        self.assertIn(f"{_K['count']}/{_K['count']}", text)
        self.assertEqual(text.count(_K["tiers"][0]["name"]), _K["count"])  # a mark after every answer
        depth = _K["count"] * _K["tiers"][0]["points"] * _K["metres_per_point"]
        self.assertIn(f"Dive done: {depth} m", text)
        # each mark is said before the next prompt is put
        self.assertLess(text.index("Marked 'it is linear'"), text.index(f"2/{_K['count']}"))
        code, said = self.run_cli([])  # the same day again: locked, nothing asked
        self.assertEqual((code, len(said)), (0, 1))
        self.assertIn("One scored dive a day", said[0])
        code, said = self.run_cli([], status_only=True)
        self.assertIn(f"done: {depth} m", said[0])

    def test_leaving_half_way_and_coming_back(self):
        def gone(prompt):
            raise EOFError
        self.assertEqual(dive.run_cli(self.paths, calls=self.calls, ask=gone, say=lambda s: None, clock=self.clock), 1)
        self.clock.tick(_K["seconds"] * 4)
        code, said = self.run_cli(["it is linear"] * (_K["count"] - 1))
        self.assertEqual(code, 0)
        self.assertIn(_K["say"]["outcome"]["expired"], "\n".join(said))  # the prompt he left ran out
        self.assertEqual(self.day()["prompts"][0]["result"]["state"], dive.EXPIRED)

    def test_the_tutor_command_knows_dive(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["dive", "--status", "--vault", self.paths.vault, "--state", self.paths.state])
        self.assertEqual(code, 0)
        self.assertIn("no dive yet today", out.getvalue())
        self.assertIn("dive", CFG["rules"]["sync_after_cards"]["not_before"])  # no Anki sync before a dive


if __name__ == "__main__":
    unittest.main()
