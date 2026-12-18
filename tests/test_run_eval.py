"""Characterization tests for eval.run_eval._run and _run_case: what they
print, return and write on a stubbed brain, pinned so the split into named
helpers can't change them, plus the size limit on every function there.

    python tests/test_run_eval.py
"""
import ast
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

from eval import run_eval

MAX_FUNCTION_LINES = 60
GPU = {"quiet": True, "noisy": False, "util_pct": 7, "used_mib": 1, "total_mib": 8}


class FakeBrain:
    """respond() records what it was given, calls confirm for each scripted
    tool, and returns a canned reply (or raises what it was told to)."""

    def __init__(self, reply="Hello   there\nfriend", tools=(), raises=None, tool_msg=None):
        self.reply, self.scripted, self.raises, self.tool_msg = reply, list(tools), raises, tool_msg
        self.seen, self.confirmed = None, []

    def respond(self, messages, confirm=None):
        self.seen = list(messages)
        if self.raises:
            raise self.raises
        self.confirmed = [(n, confirm(n, {})) for n in self.scripted]
        out = list(messages)
        if self.tool_msg:
            out.append({"role": "tool", "content": self.tool_msg})
        return self.reply, out + [{"role": "assistant", "content": self.reply}]


def case(**kw):
    base = {"id": "c1", "prompt": "hi", "expect": {"must_contain": ["hello"]}}
    base.update(kw)
    return base


@contextlib.contextmanager
def _pref(seed, after):
    after["preference_added"] = bool(seed)
    yield


@contextlib.contextmanager
def _tasks(seed, after):
    after["open_tasks"] = ["buy spritzer"]
    yield


class RunCaseTests(unittest.TestCase):
    def test_pass_shape(self):
        b = FakeBrain(tools=["get_weather"])
        r = run_eval.run_case(b, case(), [])
        self.assertEqual(r, {"id": "c1", "prompt": "hi", "reply": "Hello there friend",
                             "tools": ["get_weather"], "seconds": r["seconds"], "passed": True,
                             "failures": [], "robotic": [], "follow_up": False})
        self.assertEqual(b.seen[-1], {"role": "user", "content": "hi"})

    def test_before_and_history_precede_prompt(self):
        b = FakeBrain()
        before = [{"role": "user", "content": "earlier"}]
        r = run_eval.run_case(b, case(before=before), [{"role": "user", "content": "h"}])
        self.assertEqual([m["content"] for m in b.seen], ["h", "earlier", "hi"])
        self.assertTrue(r["follow_up"])

    def test_check_failure_recorded(self):
        r = run_eval.run_case(FakeBrain(tools=["x_y"]), case(expect={"no_tools": True}), [])
        self.assertFalse(r["passed"])
        self.assertEqual(r["failures"], ["called ['x_y'] but should have called nothing"])

    def test_exception_becomes_error(self):
        r = run_eval.run_case(FakeBrain(raises=ValueError("boom")), case(), [])
        self.assertEqual((r["passed"], r["failures"], r["reply"]), (False, ["ValueError: boom"], ""))

    def test_timeout_becomes_error(self):
        b = FakeBrain(raises=run_eval.CaseTimeout(3))
        r = run_eval.run_case(b, case(), [])
        self.assertEqual(r["failures"], ["timed out after 3s (eval.json case_timeout_s)"])

    def test_spy_decisions(self):
        import safety
        risky = sorted(safety.RISKY_TOOLS)[0]
        b = FakeBrain(tools=["fixtured_tool", risky, "plain_tool"])
        run_eval.run_case(b, case(fixtures={"fixtured_tool": "T"}, expect={}), [])
        got = dict(b.confirmed)
        self.assertTrue(got["fixtured_tool"])
        self.assertFalse(got[risky])
        self.assertTrue(got["plain_tool"] or "plain_tool" in run_eval.EVAL_VETO)

    def test_dry_run_tools_confirmed_only_when_dry(self):
        name = sorted(run_eval.DRY_RUN_TOOLS)[0]
        for dry in (True, False):
            b = FakeBrain(tools=[name])
            with mock.patch.object(run_eval, "_dry_run", return_value=dry):
                run_eval.run_case(b, case(expect={}), [])
            import safety
            expect = True if dry else (name not in safety.RISKY_TOOLS and name not in run_eval.EVAL_VETO)
            self.assertEqual(b.confirmed, [(name, expect)])

    def test_fixtures_installed_then_restored(self):
        import tools
        seen = {}

        class B(FakeBrain):
            def respond(self, messages, confirm=None):
                seen["text"] = tools.TOOL_FUNCTIONS["zz_fixture_tool"](a=1)
                return super().respond(messages, confirm)

        run_eval.run_case(B(), case(fixtures={"zz_fixture_tool": "FIX"}, expect={}), [])
        self.assertEqual(seen["text"], "FIX")
        self.assertNotIn("zz_fixture_tool", tools.TOOL_FUNCTIONS)
        orig = tools.TOOL_FUNCTIONS.get("get_weather")
        run_eval.run_case(B(), case(fixtures={"zz_fixture_tool": "FIX", "get_weather": "W"}, expect={}), [])
        self.assertIs(tools.TOOL_FUNCTIONS.get("get_weather"), orig)

    def test_tool_output_counts_as_source_for_invented_paths(self):
        b = FakeBrain(reply="See C:\\Zed\\Qq\\file.txt", tool_msg="found C:\\Zed\\Qq\\file.txt")
        r = run_eval.run_case(b, case(expect={}), [])
        self.assertEqual(r["failures"], [])
        r = run_eval.run_case(FakeBrain(reply="See C:\\Zed\\Qq\\file.txt"), case(expect={}), [])
        self.assertTrue(r["failures"])

    def test_preference_and_tasks_expectations(self):
        with mock.patch.object(run_eval, "_case_preferences", _pref), \
                mock.patch.object(run_eval, "_case_tasks", _tasks):
            r = run_eval.run_case(FakeBrain(), case(expect={"preference_saved": True}), [])
            self.assertEqual(r["failures"], ["no reply preference was saved"])
            r = run_eval.run_case(FakeBrain(), case(preferences=["x"], expect={"preference_saved": True}), [])
            self.assertEqual(r["failures"], [])
            r = run_eval.run_case(FakeBrain(), case(expect={"tasks_gone": ["Spritzer", "nope"]}), [])
            self.assertEqual(r["failures"], ["a task about 'Spritzer' is still open"])
            r = run_eval.run_case(FakeBrain(raises=ValueError("e")),
                                  case(expect={"preference_saved": True, "tasks_gone": ["spritzer"]}), [])
            self.assertEqual(r["failures"], ["ValueError: e"])

    def test_study_clock_state(self):
        for active, paused, want, bad in ((False, False, "off", None), (True, False, "off", "running"),
                                          (True, True, "running", "paused"), (True, False, "running", None)):
            mode = types.SimpleNamespace(active=active, paused=paused)
            r = run_eval._run_case(FakeBrain(), case(study={"ends": want}, expect={}), [], mode)
            self.assertEqual(r["failures"], [f"study clock left {bad}, wanted {want}"] if bad else [])
        r = run_eval._run_case(FakeBrain(), case(study={"ends": "off"}, expect={}), [], None)
        self.assertEqual(r["failures"], [])


class FakeProfile(run_eval.speed.Profile):
    """The real profile with nothing patched into the brain, and a fixed
    summary so the wall-clock numbers can be pinned."""

    def install(self):
        pass

    def summary(self, **kw):
        out = super().summary(wall_s=1.5, cases_s=1.0, startup_s=0.5, learning_s=0)
        return {**out, "model_s": 1, "prefill_s": 2, "gen_s": 3, "tool_s": 4, "other_s": 5}


def args(**kw):
    base = dict(force=True, quiet=False, no_dataset=True, json=None)
    base.update(kw)
    return types.SimpleNamespace(**base)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="run-eval-test-"))
        self.cases = [case(id="a", group="g:x"), case(id="b", expect={"must_contain": ["zzz"]})]
        self.brain = FakeBrain(tools=[])
        self.conv = types.ModuleType("conversation")
        self.conv.get_brain = lambda: self.brain
        self.conv.replay = lambda: [{"role": "user", "content": "old"}]
        self.reseeds = []
        self.stack = contextlib.ExitStack()
        s = self.stack
        s.enter_context(mock.patch.dict(sys.modules, {"conversation": self.conv}))
        s.enter_context(mock.patch.object(run_eval, "isolate_state", lambda: "scratch"))
        s.enter_context(mock.patch.object(run_eval, "reseed_tasks", lambda p: self.reseeds.append(p)))
        s.enter_context(mock.patch.object(run_eval.speed, "Profile", FakeProfile))
        s.enter_context(mock.patch.object(run_eval.speed, "gpu_snapshot",
                                          lambda: GPU))
        s.enter_context(mock.patch.object(run_eval, "DATASET", self.tmp / "ds.jsonl"))
        self.addCleanup(s.close)

    def go(self, a=None, subset=None, lease=None, cases=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = run_eval._run(a or args(), cases or self.cases, subset, self.tmp, lease)
        return code, out.getvalue()

    def test_brain_unavailable(self):
        def boom():
            raise RuntimeError("no model")
        self.conv.get_brain = boom
        self.assertEqual(self.go(), (2, "FATAL: brain unavailable — no model\n"))

    def test_deferred_when_gpu_busy(self):
        busy = {"quiet": False, "util_pct": 99, "waited_s": 4, "noisy": True}
        with mock.patch.object(run_eval.speed, "wait_for_quiet", lambda *a: busy):
            code, out = self.go(args(force=False))
        self.assertEqual(code, run_eval.DEFERRED)
        self.assertIn("DEFERRED: GPU still 99% busy after waiting 4s", out)
        self.assertEqual(list(self.tmp.glob("*.md")), [])

    def test_full_run(self):
        jp = self.tmp / "r.json"
        code, out = self.go(args(json=str(jp)), subset={"ref": "--only", "reasons": ["r"]},
                            lease=types.SimpleNamespace(holder="me"))
        res = json.loads(jp.read_text(encoding="utf-8"))
        self.assertEqual(code, 1)  # case b can never pass
        self.assertEqual([r["id"] for r in res["clean"]], ["a", "b"])
        self.assertEqual([r["id"] for r in res["live"]], ["a", "b"])
        self.assertEqual(res["live"][0]["profile"],
                         {"calls": 0, "model_s": 0, "load_s": 0, "prefill_s": 0, "gen_s": 0,
                          "prompt_tokens": 0, "gen_tokens": 0, "tool_calls": 0, "tool_s": 0})
        self.assertEqual(self.reseeds, ["scratch"])  # once, before live only
        self.assertEqual(res["lease"], {"held": True, "holder": "me"})
        self.assertEqual(res["gpu"], GPU)
        self.assertEqual(res["not_run"], [])
        self.assertEqual((res["clean_pass"], res["live_pass"]), (1, 1))
        self.assertEqual(res["robotic"], 0)
        self.assertEqual(res["dataset_total"], 0)
        self.assertNotIn("learned", res)
        self.assertEqual(res["timing"]["model_s"], 1)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("[OK  ] clean a "))
        self.assertTrue(lines[3].startswith("[FAIL] live  b "))
        summary = [l for l in lines if "clean 1/2" in l][0]
        self.assertIn("live 1/2  median", summary)
        self.assertIn("dataset 0", summary)
        self.assertTrue(any(l.startswith("wall 1.5s: startup 0.5  model 1 (prefill 2, generation 3)  "
                                         "tools 4  python 5  learning 0.0  | GPU at start 7%") for l in lines))
        self.assertTrue(any(l.strip().startswith("g:x") and "clean 1/1" in l for l in lines))
        self.assertTrue(lines[-1].endswith(f"{res['date']}.md"))
        self.assertTrue((self.tmp / f"{res['date']}.md").exists())
        self.assertIsNone(run_eval._CASE_LIMIT["s"])

    def test_quiet_and_dataset_and_learning(self):
        learning = types.ModuleType("learning")
        learning.run = lambda: "ran"
        learning.summary = lambda x: [f"- {x}"]
        with mock.patch.dict(sys.modules, {"learning": learning}):
            code, out = self.go(args(quiet=True, no_dataset=False, json=str(self.tmp / "r.json")),
                                cases=[self.cases[0]])
        res = json.loads((self.tmp / "r.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(res["learned"], ["- ran"])
        self.assertEqual(res["dataset_total"], 1)
        self.assertNotIn("[OK", out)
        self.assertEqual(res["lease"], {"held": False, "holder": run_eval._LAST_HOLDER})
        self.assertIn("Hello there friend", (self.tmp / "ds.jsonl").read_text(encoding="utf-8"))

    def test_learning_failure_is_reported_not_fatal(self):
        learning = types.ModuleType("learning")

        def run():
            raise OSError("bad history")
        learning.run = run
        learning.summary = lambda x: []
        with mock.patch.dict(sys.modules, {"learning": learning}):
            code, _ = self.go(args(json=str(self.tmp / "r.json")), cases=[self.cases[0]])
        res = json.loads((self.tmp / "r.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(res["learned"], ["- learning pass failed: bad history"])

    def test_budget_exhausted_marks_not_run(self):
        with mock.patch.dict(run_eval.CFG, {"run_budget_s": 0}):
            code, out = self.go(args(json=str(self.tmp / "r.json")), subset={"ref": "x", "reasons": []})
        res = json.loads((self.tmp / "r.json").read_text(encoding="utf-8"))
        self.assertEqual(res["not_run"], ["clean:a", "clean:b", "live:a", "live:b"])
        self.assertTrue(all(r.get("not_run") for r in res["clean"] + res["live"]))
        self.assertEqual(code, 1)

    def test_unwritable_report_and_json(self):
        blocker = self.tmp / "file"
        blocker.write_text("x", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_eval._run(args(json=str(self.tmp / "nodir" / "r.json")), [self.cases[0]],
                          {"ref": "x", "reasons": []}, blocker / "sub", None)
        text = out.getvalue()
        self.assertIn("(could not write json:", text)
        self.assertIn("(could not write report:", text)


class SizeTests(unittest.TestCase):
    def test_no_function_over_limit(self):
        tree = ast.parse((ROOT / "eval" / "run_eval.py").read_text(encoding="utf-8"))
        big = {n.name: n.end_lineno - n.lineno + 1 for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.end_lineno - n.lineno + 1 > MAX_FUNCTION_LINES}
        self.assertEqual(big, {})


if __name__ == "__main__":
    unittest.main()
