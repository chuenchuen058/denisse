"""Tests for orchestra/exams with fake agents and a temp vault (no model calls).

    .venv\\Scripts\\python.exe -m unittest discover -s orchestra/exams -p "test_*.py" -v
"""
import contextlib
import datetime as dt
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestra.exams import core, lane_for, agents  # noqa: E402
from orchestra.exams import __main__ as cli  # noqa: E402
from orchestra.exams.core import Reply  # noqa: E402

FIXES = {
    "code-edit-1": "def sum_to(n):\n    return sum(range(n + 1))\n",
    "code-edit-2": "def is_leap(y):\n    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)\n",
    "code-edit-3": "def reverse_words(s):\n    return ' '.join(reversed(s.split()))\n",
}
REWRITES = {
    "writing-1": "From 4 May, exam season, the library will open 24 hours a day, thanks to a former student's donation.",
    "writing-2": "The robotics competition has moved to the sports centre and now starts at 10:30. The prize is still a 3D printer.",
    "writing-3": "A Leeds study of 1,200 teenagers found late-night phone use meant lower maths marks.",
}


def good_answer(exam):
    g = exam["grader"]
    if g["type"] == "test":
        return f"Here is the fix:\n```python\n{FIXES[exam['id']]}```\n"
    if g["type"] == "exact":
        return f"The frame shows it.\nANSWER: {g['answer'][0]}"
    if g["type"] == "numeric":
        return f"Working...\nANSWER: {g['answer']}"
    if g["type"] == "writing":
        return f"ANSWER:\n{REWRITES.get(exam['id']) or ' '.join(f[0] for f in g['facts'])}"
    if g["type"] == "json":
        return "```json\n" + json.dumps(g["answer"]) + "\n```"
    raise AssertionError(g["type"])


BANK = core.load_bank()
BY_ID = {e["id"]: e for e in BANK}


def good_agent(prompt, cwd, timeout):
    exam = next(e for e in BANK if e["prompt"] == prompt)
    return Reply(text=good_answer(exam))


def bad_agent(prompt, cwd, timeout):
    return Reply(text="ANSWER: 99999\n```json\n{\"x\": 1}\n```")


def crashing_agent(prompt, cwd, timeout):
    raise RuntimeError("agent fell over")


def sleeping_agent(prompt, cwd, timeout):  # a real process, so the timeout path really kills
    return core.run_proc([sys.executable, "-c", "import time; time.sleep(30)"], cwd=cwd, timeout=timeout)


def gone_agent(prompt, cwd, timeout):
    return Reply(unavailable="IneligibleTierError: This client is no longer supported")


def editing_agent(prompt, cwd, timeout):  # edits the file in place, like codex would
    for eid, fix in FIXES.items():
        target = BY_ID[eid]["grader"]["target"]
        if (cwd / target).exists():
            (cwd / target).write_text(fix, encoding="utf-8")
    return Reply(text="done")


def at(hours_ago=0):
    return core.now() - dt.timedelta(hours=hours_ago)


def row(ok, seconds=10, answered=True):
    return {"exam": "x", "ok": ok, "seconds": seconds, "answered": answered}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="exams-test-"))
        self.scores_file = self.tmp / "scores.json"
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def quiet_run(self, agents_, exams, **kw):
        lines = []
        s = core.run(agents_, exams, scores_file=self.scores_file, log=lines.append, **kw)
        return s, lines


class TestBank(Base):
    def test_at_least_three_per_category_all_auto_graded(self):
        for cat in core.CATEGORIES:
            self.assertGreaterEqual(len(core.load_bank(cat)), 3, cat)
        ids = [e["id"] for e in BANK]
        self.assertEqual(len(ids), len(set(ids)))
        for e in BANK:
            self.assertIn(e["grader"]["type"], ("test", "exact", "numeric", "writing", "json"), e["id"])
        # One canary for the agents at large; the study tutor has its own, which nobody else sits.
        self.assertEqual(sum(1 for e in BANK if e.get("canary") and core.applies(e, "codex")), 1)
        don = [e for e in BANK if core.applies(e, "don")]
        self.assertGreaterEqual(len(don), 2)
        self.assertEqual(sum(1 for e in don if e.get("canary")), 1)
        for e in don:
            self.assertEqual((e["category"], e["agents"]), ("study", ["don"]), e["id"])
            self.assertTrue(any(k.startswith("vault/") for k in e["files"]), f"{e['id']} ships its own vault")
        self.assertEqual([e["id"] for e in BANK if e.get("canary")][0], "extract-1", "the first canary stays the general one")

    def test_every_exam_passes_its_reference_answer_and_fails_a_wrong_one(self):
        for e in BANK:
            with self.subTest(e["id"]):
                good = core.run_exam(good_agent, e)
                self.assertTrue(good["ok"], good)
                bad = core.run_exam(bad_agent, e)
                self.assertFalse(bad["ok"], bad)

    def test_code_edit_in_place_passes_and_unfixed_file_fails(self):
        for e in core.load_bank("code-edit"):
            self.assertTrue(core.run_exam(editing_agent, e)["ok"], e["id"])
            self.assertFalse(core.run_exam(lambda p, c, t: Reply(text="no idea"), e)["ok"])

    def test_writing_grader_counts_words_and_facts(self):
        e = BY_ID["writing-3"]
        long = "ANSWER:\n" + " ".join(["word"] * 30) + " Leeds 1,200 maths"
        ok, why = core.grade(e, long, self.tmp)
        self.assertFalse(ok)
        self.assertIn("words >", why)
        ok, why = core.grade(e, "ANSWER:\nA Leeds study of teenagers and maths.", self.tmp)
        self.assertFalse(ok)
        self.assertIn("1,200", why)

    def test_numeric_tolerance(self):
        e = BY_ID["study-1"]
        self.assertTrue(core.grade(e, "**ANSWER:** 1.2735", self.tmp)[0])
        self.assertTrue(core.grade(e, "ANSWER: 4/pi = 1.2732", self.tmp)[0])
        self.assertFalse(core.grade(e, "ANSWER: 1.30", self.tmp)[0])
        self.assertFalse(core.grade(e, "about 1.27", self.tmp)[0])

    def test_numeric_reads_a_bare_fraction_and_a_signed_exponent(self):
        def numeric(answer, tol, text):
            return core.grade({"id": "n", "grader": {"type": "numeric", "answer": answer, "tol": tol}}, text, self.tmp)
        self.assertEqual(numeric(0.5, 0.01, "ANSWER: .5"), (True, "answered 0.5"))
        self.assertEqual(numeric(1500, 1, "ANSWER: 1.5e+3"), (True, "answered 1500.0"))
        self.assertEqual(numeric(0.0015, 1e-6, "ANSWER: 1.5E-3"), (True, "answered 0.0015"))
        self.assertEqual(numeric(1500, 1, "ANSWER: 1,500."), (True, "answered 1500.0"))
        self.assertEqual(numeric(-2, 0.1, "ANSWER: x = -2"), (True, "answered -2.0"))

    def test_a_failing_test_keeps_its_reason_when_its_output_is_not_valid_text(self):
        (self.tmp / "t.py").write_bytes(b"import sys\nsys.stderr.buffer.write(b'boom \\x81\\x8d detail')\nsys.exit(1)\n")
        ok, why = core._run_test({"grader": {"cmd": ["t.py"]}}, self.tmp)
        self.assertFalse(ok)
        self.assertIn("detail", why)


class TestRun(Base):
    def test_fails_and_timeouts_score_a_fail_and_never_stop_the_run(self):
        exams = [BY_ID["debug-1"], BY_ID["extract-1"]]
        scores, lines = self.quiet_run({"crash": crashing_agent, "slow": sleeping_agent, "good": good_agent},
                                       exams, timeout=1)
        a = scores["agents"]
        self.assertEqual([r["ok"] for r in a["crash"]["debug"]], [False])
        self.assertIn("agent fell over", a["crash"]["debug"][0]["error"])
        self.assertIn("timed out", a["slow"]["extract"][0]["error"])
        self.assertFalse(a["slow"]["extract"][0]["answered"])
        self.assertTrue(a["good"]["debug"][0]["ok"] and a["good"]["extract"][0]["ok"])
        self.assertEqual(len(lines), 6)
        self.assertEqual(json.loads(self.scores_file.read_text(encoding="utf-8"))["agents"].keys(), a.keys())

    def test_an_agent_that_cannot_take_work_is_skipped_not_scored(self):
        scores, lines = self.quiet_run({"gemini": gone_agent}, BANK)
        self.assertNotIn("gemini", scores["agents"])
        self.assertEqual(len(lines), 1)
        self.assertIn("SKIPPED", lines[0])
        self.assertIn("can't take work", core.not_working(scores)["gemini"])
        # a codex that passed before and is now refused (usage limit) is not routed to
        core.record(scores, "codex", "debug", row(True), when=at(hours_ago=2))
        scores["skipped"]["codex"] = {"at": at(hours_ago=1).isoformat(), "why": "usage limit"}
        self.assertIsNone(core.best(scores, "debug"))
        # once it answers again, it is back
        core.record(scores, "codex", "debug", row(True))
        self.assertEqual(core.best(scores, "debug")["agent"], "codex")

    def test_rolling_last_20(self):
        s = {"agents": {}}
        for i in range(25):
            core.record(s, "codex", "debug", row(i % 2 == 0, seconds=i))
        rows = s["agents"]["codex"]["debug"]
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0]["seconds"], 5)

    def test_ollama_not_running_means_no_local_agents(self):
        # port 0: refused at once; a refused port (:9) costs ~2s per try on Windows
        with mock.patch.object(agents, "OLLAMA", "http://127.0.0.1:0"):
            self.assertEqual(agents.ollama_models(timeout=1), [])
            found = agents.available()
            with_claude = agents.available(include_claude=True)  # inside the patch: no real Ollama
        self.assertEqual(sorted(found), ["codex", "copilot", "don", "gemini"])  # claude only on request
        self.assertIn("claude", with_claude)

    # --- the study tutor as an agent (study tutor 5/5)

    def test_don_only_exams_go_to_don_and_don_sits_nothing_else(self):
        self.assertTrue(core.applies(BY_ID["study-don-1"], "don"))
        self.assertFalse(core.applies(BY_ID["study-don-1"], "codex"))
        self.assertFalse(core.applies(BY_ID["study-1"], "don"))
        self.assertTrue(core.applies(BY_ID["study-1"], "codex"))
        scores, lines = self.quiet_run({"codex": good_agent, "don": good_agent}, BANK)
        self.assertEqual(len(scores["agents"]["don"]["study"]), 2)
        self.assertEqual(sorted(scores["agents"]["don"]), ["study"])
        codex_study = [r["exam"] for r in scores["agents"]["codex"]["study"]]
        self.assertNotIn("study-don-1", codex_study)
        self.assertEqual(len(codex_study), 3)
        self.assertEqual(len(lines), 2 + sum(1 for e in BANK if core.applies(e, "codex")))

    def test_exam_files_can_be_a_tree(self):
        seen = {}

        def agent(prompt, cwd, timeout):
            seen["vault"] = (cwd / "vault" / "Atlas" / "Academic" / "SEM 1 Modules" / "5CCYB020 Signals and Systems"
                             / "Week 4" / "Signals and Systems Week 4 tutor.md").read_text(encoding="utf-8")
            return Reply(text=good_answer(BY_ID["study-don-1"]))
        self.assertTrue(core.run_exam(agent, BY_ID["study-don-1"])["ok"])
        self.assertIn("generated_by: denisse-tutor", seen["vault"])

    def test_don_agent_runs_the_consult_cli_on_the_exam_vault(self):
        cwd = self.tmp / "exam"
        (cwd / "vault").mkdir(parents=True)
        opinion = {"answer": "The transform is the integral of x(t) e^{-jwt} dt; Parseval says energy is preserved.",
                   "confidence": "high", "sources": ["[[A/Week 4 tutor|Week 4 tutor]]"], "caveats": [], "who": "local"}
        with mock.patch.object(agents, "run_proc", return_value=Reply(text="  consult  note\n" + json.dumps(opinion))) as run:
            r = agents.don(BY_ID["study-don-1"]["prompt"], cwd, 30)
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[1:4], ["-m", "tutor", "consult"])
        self.assertEqual(argv[4], BY_ID["study-don-1"]["prompt"])
        self.assertIn("--json", argv)
        self.assertEqual(argv[argv.index("--vault") + 1], str(cwd / "vault"), "the exam's vault, never the real one")
        self.assertEqual(argv[argv.index("--state") + 1], str(cwd / "state"))
        self.assertEqual(run.call_args.kwargs["cwd"], core.REPO)
        self.assertNotIn("ANTHROPIC_API_KEY", run.call_args.kwargs["env"])
        self.assertFalse(r.error)
        self.assertIn("ANSWER:\nThe transform is the integral", r.text)
        self.assertIn("(high confidence, local; sources: [[A/Week 4 tutor|Week 4 tutor]]", r.text)
        ok, why = core.grade(BY_ID["study-don-1"], r.text, cwd)
        self.assertTrue(ok, why)
        # No vault folder in the exam dir: the real vault (no --vault), as a daily run would use.
        with mock.patch.object(agents, "run_proc", return_value=Reply(text=json.dumps(opinion))) as run:
            agents.don("q", self.tmp, 30)
        self.assertNotIn("--vault", run.call_args.args[0])
        # Exit 1 with an opinion: no grounded answer, a scored fail with the reason, still answered.
        low = {**opinion, "answer": "Nothing in the vault covers this.", "confidence": "low", "who": "none",
               "caveats": ["No notes found."]}
        with mock.patch.object(agents, "run_proc", return_value=Reply(text=json.dumps(low), error="exit 1: ...")):
            r = agents.don("q", cwd, 30)
        self.assertIn("no grounded answer: No notes found.", r.error)
        self.assertIn("ANSWER:\nNothing in the vault", r.text)
        res = core.run_exam(lambda p, c, t: r, BY_ID["study-don-1"])
        self.assertFalse(res["ok"])
        self.assertTrue(res["answered"])
        # No JSON at all: an error, not an invented answer.
        with mock.patch.object(agents, "run_proc", return_value=Reply(text="Traceback ...")):
            r = agents.don("q", cwd, 30)
        self.assertEqual(r.error, "no opinion in the output")
        with mock.patch.object(agents, "run_proc", return_value=Reply(error="timed out after 30s")):
            self.assertIn("timed out", agents.don("q", cwd, 30).error)

    def test_refusal_text_marks_an_agent_unavailable(self):
        r = agents._refused(Reply(text="IneligibleTierError: This client is no longer supported", error="exit 1"))
        self.assertTrue(r.unavailable)
        r = agents._refused(Reply(text="Traceback ... KeyError", error="exit 1"))
        self.assertFalse(r.unavailable)


def scores_with(**agents_rows):
    s = {"agents": {}}
    for name, cats in agents_rows.items():
        for cat, rows in cats.items():
            for i, r in enumerate(rows):
                core.record(s, name, cat, r, when=at(hours_ago=1) + dt.timedelta(seconds=i))
    return s


class TestRouter(Base):
    def test_highest_pass_rate_wins_ties_by_speed(self):
        s = scores_with(codex={"debug": [row(True, 40), row(True, 50)]},
                        copilot={"debug": [row(True, 10), row(True, 12)]},
                        **{"local:llama3.1:8b": {"debug": [row(True, 5), row(False, 5), row(True, 5)]}})
        self.assertEqual(core.best(s, "debug")["agent"], "copilot")
        self.assertIsNone(core.best(s, "study"))

    def test_not_working_is_never_chosen(self):
        s = scores_with(codex={"debug": [row(True, 5), row(False), row(False), row(False)]},
                        copilot={"debug": [row(True, 60), row(False, 60), row(True, 60)]})
        self.assertIn("codex", core.not_working(s))
        self.assertEqual(core.best(s, "debug")["agent"], "copilot")

    def test_silent_for_24h_is_not_working(self):
        s = {"agents": {}}
        core.record(s, "codex", "debug", row(True), when=at(hours_ago=30))
        core.record(s, "copilot", "debug", row(True), when=at(hours_ago=2))
        core.record(s, "copilot", "debug", row(False, answered=False), when=at(hours_ago=1))
        down = core.not_working(s)
        self.assertIn("codex", down)
        self.assertIn("no answer since", down["codex"])
        self.assertNotIn("copilot", down)

    def test_results_are_ordered_by_time_across_a_clock_change(self):
        # the night the clocks go back: 01:30+01:00 is 40 minutes BEFORE 01:10+00:00
        scores = {"agents": {"a": {
            "study": [{"at": "2026-10-25T01:30:00+01:00", "ok": True, "seconds": 1}],
            "debug": [{"at": f"2026-10-25T01:1{i}:00+00:00", "ok": False, "seconds": 1, "why": "wrong"}
                      for i in range(3)]}}}
        at = dt.datetime.fromisoformat("2026-10-25T01:15:00+00:00")
        self.assertEqual(core._all_rows(scores["agents"]["a"])[0]["ok"], True)
        self.assertIn("last 3 results failed", core.not_working(scores, at)["a"])
        self.assertIsNone(core.best(scores, "study", at=at))

    def test_claude_only_when_nobody_else_passes(self):
        s = scores_with(claude={"writing": [row(True, 5)] * 3}, codex={"writing": [row(True, 90), row(False, 90), row(True, 9)]})
        self.assertEqual(core.best(s, "writing")["agent"], "codex")
        s = scores_with(claude={"writing": [row(True, 5)] * 3}, codex={"writing": [row(False), row(True), row(False)]})
        self.assertEqual(core.best(s, "writing")["agent"], "codex")
        s = scores_with(claude={"writing": [row(True, 5)] * 3}, codex={"study": [row(True)]})
        self.assertEqual(core.best(s, "writing")["agent"], "claude")
        self.assertEqual(core.best(s, "writing", among=["codex", "gemini"]), None)

    def test_cli_best_and_hub_kinds(self):
        s = scores_with(codex={"code-edit": [row(True)] * 3}, copilot={"code-edit": [row(False)] * 3})
        core.save_scores(s, self.scores_file)
        for arg in ("code-edit", "code_change"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(["--scores", str(self.scores_file), "best", arg, "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["agent"], "codex")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["--scores", str(self.scores_file), "best", "study"])
        self.assertEqual(rc, 1)
        self.assertIn("none", out.getvalue())

    def test_lane_for(self):
        missing = self.tmp / "none.json"
        self.assertEqual(lane_for.lane_for("code-edit", scores_file=missing), "claude")
        s = scores_with(codex={"code-edit": [row(True)] * 3, "writing": [row(False)] * 3},
                        **{"local:llama3.1:8b": {"writing": [row(True)] * 3}})
        core.save_scores(s, self.scores_file)
        self.assertEqual(lane_for.lane_for("code_change", scores_file=self.scores_file), "codex")
        self.assertEqual(lane_for.lane_for(None, "Fix the tray restart bug", scores_file=self.scores_file), "codex")
        # the best writer is a local model, which is not an Orchestra lane: the default lane
        self.assertEqual(lane_for.lane_for("writing", scores_file=self.scores_file), "claude")
        self.assertEqual(lane_for.lane_for(None, "Something vague", scores_file=self.scores_file), "claude")

    def test_lane_for_copilot_only_once_it_has_scores(self):
        self.assertIn("copilot", lane_for.orchestra_lanes(), "the router knows every lane in config.json")
        s = scores_with(codex={"code-edit": [row(True, 30)] * 3})
        core.save_scores(s, self.scores_file)
        self.assertEqual(lane_for.lane_for("code-edit", scores_file=self.scores_file), "codex",
                         "no copilot scores yet: never routed to copilot")
        s = scores_with(codex={"code-edit": [row(True, 30), row(False, 30)]},
                        copilot={"code-edit": [row(True, 10)] * 3})
        core.save_scores(s, self.scores_file)
        self.assertEqual(lane_for.lane_for("code-edit", scores_file=self.scores_file), "copilot")
        self.assertEqual(lane_for.lane_for("code-edit", scores_file=self.scores_file, lanes=("claude", "codex")),
                         "codex", "a lane the runner doesn't have is never picked")


class TestNoteAndCanary(Base):
    def test_note_in_temp_vault(self):
        vault = self.tmp / "vault"
        vault.mkdir()
        s = scores_with(codex={"debug": [row(True, 12)] * 3, "study": [row(False)]},
                        gemini={"debug": [row(False, answered=False)] * 3})
        note = core.write_note(s, vault)
        self.assertEqual(note, vault / "Dev" / "Agent-Scores.md")
        text = note.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: Agent-Scores\ndescription: "))
        for want in ("type: generated", "tags: [orchestra, agents]", f"updated: {core.now().date()}",
                     "| codex | - | 100% (3/3), 12s | - | 0% (0/1)","100% (3/3), 12s", "## Not working", "**gemini**: last 3"):
            self.assertIn(want, text)
        self.assertIn("- debug: **codex**", text)
        self.assertIsNone(core.write_note(s, self.tmp / "no-vault"))

    def test_canary_runs_one_exam_per_agent_and_writes_the_note(self):
        vault = self.tmp / "vault"
        vault.mkdir()
        fakes = {"codex": good_agent, "copilot": crashing_agent, "gemini": gone_agent}
        out = io.StringIO()
        with mock.patch.object(agents, "available", return_value=fakes), contextlib.redirect_stdout(out):
            rc = cli.main(["--scores", str(self.scores_file), "--vault", str(vault), "canary"])
        self.assertEqual(rc, 0)
        s = core.load_scores(self.scores_file)
        self.assertEqual(sorted(s["agents"]), ["codex", "copilot"])
        self.assertEqual(sum(len(v) for v in s["agents"]["codex"].values()), 1)
        self.assertTrue((vault / "Dev" / "Agent-Scores.md").exists())
        self.assertIn("SKIPPED", out.getvalue())

    def test_run_filters_by_category(self):
        out = io.StringIO()
        with mock.patch.object(agents, "available", return_value={"codex": good_agent}), contextlib.redirect_stdout(out):
            cli.main(["--scores", str(self.scores_file), "--vault", str(self.tmp / "nope"), "run", "--category", "study"])
        s = core.load_scores(self.scores_file)
        self.assertEqual(list(s["agents"]["codex"]), ["study"])
        self.assertEqual(len(s["agents"]["codex"]["study"]),
                         len([e for e in core.load_bank("study") if core.applies(e, "codex")]))


if __name__ == "__main__":
    unittest.main()
