"""scripts/healthcheck.py: all ok -> exit 0, one check failing -> exit 1 and named,
a check raising -> recorded as FAIL with the exception, not a crash.

    .venv\\Scripts\\python.exe scripts\\test_healthcheck.py
Every moving part (git, ollama, tasklist, brain, tools, memory) is faked; nothing real is touched.
"""
import contextlib
from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import healthcheck  # noqa: E402

MODEL = "fake-model"


def fake_modules(models=(MODEL,), tools=None):
    ollama = types.ModuleType("ollama")
    ollama.list = lambda: {"models": [{"model": m} for m in models]}
    brain = types.ModuleType("brain")
    brain.MODEL = MODEL
    tools_mod = types.ModuleType("tools")
    tools_mod.TOOL_FUNCTIONS = {"a": 1, "b": 2} if tools is None else tools
    conv = types.ModuleType("conversation")
    conv.replay = lambda: [{"role": "user", "content": "hi"}]
    mem = types.ModuleType("memory_store")
    mem.load_history = lambda: [{"role": "user", "content": "hi"}]
    stubs = {"ollama": ollama, "brain": brain, "tools": tools_mod,
             "conversation": conv, "memory_store": mem}
    # the "imports" check also loads these; stub them so it stays offline
    for name in ("safety", "auto_organize", "obsidian_sync"):
        stubs[name] = types.ModuleType(name)
    return stubs


def run(stubs, tray_out="pythonw.exe 1 Console\npythonw.exe 2 Console"):
    healthcheck.results.clear()
    done = subprocess.CompletedProcess([], 0, stdout=tray_out, stderr="")
    out = io.StringIO()
    with patch.dict(sys.modules, stubs), \
         patch.object(healthcheck, "git", side_effect=lambda *a: "main" if "--abbrev-ref" in a else ""), \
         patch.object(healthcheck.subprocess, "run", return_value=done), \
         patch.object(sys, "argv", ["healthcheck.py"]), \
         contextlib.redirect_stdout(out):
        code = healthcheck.main()
    return code, out.getvalue(), dict((n, ok) for ok, n, _ in healthcheck.results)


class Outcomes(unittest.TestCase):
    def test_all_ok(self):
        code, out, by_name = run(fake_modules())
        self.assertEqual(code, 0, out)
        self.assertTrue(all(by_name.values()), by_name)
        self.assertIn("all checks passed", out)

    def test_one_check_failing(self):
        code, out, by_name = run(fake_modules(), tray_out="")  # no pythonw -> tray down
        self.assertEqual(code, 1)
        self.assertFalse(by_name["tray-process"])
        self.assertEqual([n for n, ok in by_name.items() if not ok], ["tray-process"])
        self.assertIn("FAILED: tray-process", out)
        self.assertIn("[FAIL] tray-process", out)

    def test_check_raising_is_recorded_not_propagated(self):
        stubs = fake_modules()
        del stubs["ollama"].list  # ollama.list() -> AttributeError inside two checks
        code, out, by_name = run(stubs)
        self.assertEqual(code, 1)
        self.assertFalse(by_name["ollama-server"])
        self.assertIn("AttributeError", out)
        self.assertTrue(by_name["python"])  # later checks still ran

    def test_empty_tool_registry_fails(self):
        code, out, by_name = run(fake_modules(tools={}))
        self.assertEqual(code, 1)
        self.assertFalse(by_name["tools-registry"])



def completed(stdout=""):
    return types.SimpleNamespace(stdout=stdout, returncode=0)


class CheckDecorator(unittest.TestCase):
    def setUp(self):
        healthcheck.results.clear()
        self.addCleanup(healthcheck.results.clear)

    def test_records_a_passing_check(self):
        @healthcheck.check("fine")
        def _f():
            return True, "all good"
        self.assertEqual(healthcheck.results, [(True, "fine", "all good")])

    def test_exception_becomes_a_failure_with_the_error_in_the_detail(self):
        @healthcheck.check("boom")
        def _f():
            raise ValueError("bad thing")
        self.assertEqual(healthcheck.results, [(False, "boom", "ValueError: bad thing")])


class Git(unittest.TestCase):
    def test_returns_stripped_stdout_and_runs_in_the_repo_root(self):
        with patch.object(healthcheck.subprocess, "run", return_value=completed("main\n")) as run:
            self.assertEqual(healthcheck.git("rev-parse", "HEAD"), "main")
        self.assertEqual(run.call_args.args[0], ["git", "rev-parse", "HEAD"])
        self.assertEqual(run.call_args.kwargs["cwd"], healthcheck.ROOT)


class RunChecks(unittest.TestCase):
    def setUp(self):
        healthcheck.results.clear()
        self.addCleanup(healthcheck.results.clear)

    def by_name(self):
        return {name: (ok, detail) for ok, name, detail in healthcheck.results}

    def stubs(self):
        """Fake every heavy module so no real Ollama, memory or brain is touched."""
        mods = {}
        for name in ("brain", "tools", "safety", "memory_store", "auto_organize",
                     "obsidian_sync", "conversation", "ollama"):
            mods[name] = types.ModuleType(name)
        mods["ollama"].list = lambda: {"models": [{"model": "m:1"}]}
        mods["brain"].MODEL = "m"
        mods["brain"].Brain = None
        mods["safety"].RISKY_TOOLS = set()
        mods["tools"].TOOL_FUNCTIONS = {"t": print}
        mods["memory_store"].load_history = lambda: []
        mods["conversation"].replay = lambda: []
        return mods

    def run_with(self, git_out, tasklist_out, do_ask=False, extra=None):
        def fake_run(cmd, **kw):
            return completed(tasklist_out if cmd[0] == "tasklist" else git_out(cmd))
        mods = self.stubs()
        mods.update(extra or {})
        with patch.dict(sys.modules, mods),                 patch.object(healthcheck.subprocess, "run", side_effect=fake_run):
            healthcheck.run_checks(do_ask)
        return self.by_name()

    def test_repo_and_tray_checks_pass_on_healthy_output(self):
        def git_out(cmd):
            if "rev-parse" in cmd:
                return "feature"
            if "status" in cmd:
                return " M a.py\n?? b.py"
            return "abc1234 a commit"
        r = self.run_with(git_out, "pythonw.exe 1\npythonw.exe 2")
        ok, detail = r["repo"]
        self.assertTrue(ok)
        self.assertIn("feature", detail)
        self.assertIn("2 uncommitted", detail)
        ok, detail = r["tray-process"]
        self.assertTrue(ok)
        self.assertIn("2 pythonw.exe", detail)
        self.assertTrue(r["python"][0])

    def test_failure_paths_repo_without_branch_and_tray_down(self):
        r = self.run_with(lambda cmd: "", "INFO: No tasks are running")
        self.assertFalse(r["repo"][0])
        self.assertFalse(r["tray-process"][0])
        self.assertIn("DOWN", r["tray-process"][1])

    def test_voice_key_reports_presence_never_the_value(self):
        with patch.dict(healthcheck.os.environ, {"INWORLD_API_KEY": "s3cret-value"}):
            r = self.run_with(lambda cmd: "x", "")
        self.assertTrue(r["voice-key"][0])
        self.assertNotIn("s3cret-value", r["voice-key"][1])
        self.assertIn("set", r["voice-key"][1])
        with patch.dict(healthcheck.os.environ, {}, clear=True):
            healthcheck.results.clear()
            r = self.run_with(lambda cmd: "x", "")
        self.assertIn("absent", r["voice-key"][1])

    def test_round_trip_only_runs_with_ask(self):
        r = self.run_with(lambda cmd: "x", "")
        self.assertNotIn("round-trip", r)

    def test_round_trip_with_a_mocked_brain(self):
        class FakeBrain:
            def respond(self, messages, confirm=None):
                return "I am a local model.", []
        fake_brain = types.ModuleType("brain")
        fake_brain.Brain = FakeBrain
        fake_brain.MODEL = "m"
        fake_safety = types.ModuleType("safety")
        fake_safety.RISKY_TOOLS = set()
        r = self.run_with(lambda cmd: "x", "", do_ask=True,
                          extra={"brain": fake_brain, "safety": fake_safety})
        self.assertTrue(r["round-trip"][0])
        self.assertIn("local model", r["round-trip"][1])

    def test_round_trip_fails_on_an_empty_reply(self):
        class FakeBrain:
            def respond(self, messages, confirm=None):
                return "  ", []
        fake_brain = types.ModuleType("brain")
        fake_brain.Brain = FakeBrain
        fake_brain.MODEL = "m"
        fake_safety = types.ModuleType("safety")
        fake_safety.RISKY_TOOLS = set()
        r = self.run_with(lambda cmd: "x", "", do_ask=True,
                          extra={"brain": fake_brain, "safety": fake_safety})
        self.assertFalse(r["round-trip"][0])


class Main(unittest.TestCase):
    def run_main(self, rows):
        def fake_run_checks(do_ask):
            healthcheck.results[:] = rows
        out = io.StringIO()
        with patch.object(healthcheck, "run_checks", side_effect=fake_run_checks), \
                patch.object(sys, "argv", ["healthcheck.py"]), \
                redirect_stdout(out):
            code = healthcheck.main()
        return code, out.getvalue()

    def tearDown(self):
        healthcheck.results.clear()

    def test_exit_zero_when_every_check_passes(self):
        code, out = self.run_main([(True, "a", "ok"), (True, "bb", "ok")])
        self.assertEqual(code, 0)
        self.assertIn("all checks passed", out)
        self.assertIn("[OK ] a ", out)

    def test_exit_one_and_names_the_failures(self):
        code, out = self.run_main([(True, "a", "ok"), (False, "bb", "broke")])
        self.assertEqual(code, 1)
        self.assertIn("FAILED: bb", out)
        self.assertIn("[FAIL] bb", out)

    def test_ask_flag_is_passed_through(self):
        seen = []
        with patch.object(healthcheck, "run_checks", side_effect=lambda a: (seen.append(a), healthcheck.results.append((True, "x", "y")))), \
                patch.object(sys, "argv", ["healthcheck.py", "--ask"]), redirect_stdout(io.StringIO()):
            healthcheck.main()
        self.assertEqual(seen, [True])


if __name__ == "__main__":
    unittest.main()
