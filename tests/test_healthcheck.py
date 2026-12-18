"""Offline checks for scripts/healthcheck.py: the `check` decorator, the `git`
helper, that importing runs nothing, and main()'s exit code. run_checks and
subprocess are stubbed; no Ollama, git repo state or network is used.

    python tests/test_healthcheck.py
"""
import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "healthcheck.py"


def load():
    spec = importlib.util.spec_from_file_location("healthcheck_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    buf = io.StringIO()
    with redirect_stdout(buf):
        spec.loader.exec_module(mod)
    return mod, buf.getvalue()


class ImportTests(unittest.TestCase):
    def test_import_runs_no_checks_and_prints_nothing(self):
        mod, out = load()
        self.assertEqual(mod.results, [])
        self.assertEqual(out, "")


class CheckDecoratorTests(unittest.TestCase):
    def setUp(self):
        self.mod, _ = load()

    def test_passing_check_records_true_name_detail(self):
        @self.mod.check("ok-one")
        def _f():
            return True, "fine"

        self.assertEqual(self.mod.results, [(True, "ok-one", "fine")])

    def test_failing_result_is_recorded_as_false(self):
        @self.mod.check("bad")
        def _f():
            return False, "nope"

        self.assertEqual(self.mod.results, [(False, "bad", "nope")])

    def test_raising_check_records_type_and_message(self):
        @self.mod.check("boom")
        def _f():
            raise ValueError("bad value")

        self.assertEqual(self.mod.results, [(False, "boom", "ValueError: bad value")])

    def test_decorator_returns_function_and_appends_in_order(self):
        def f():
            return True, "x"

        self.assertIs(self.mod.check("a")(f), f)
        self.mod.check("b")(f)
        self.assertEqual([n for _, n, _ in self.mod.results], ["a", "b"])


class GitHelperTests(unittest.TestCase):
    def test_git_strips_stdout_and_runs_in_root(self):
        mod, _ = load()
        fake = mock.Mock(stdout="  main\n")
        with mock.patch.object(mod.subprocess, "run", return_value=fake) as run:
            self.assertEqual(mod.git("rev-parse", "HEAD"), "main")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["git", "rev-parse", "HEAD"])
        self.assertEqual(kwargs["cwd"], mod.ROOT)


def fake_ollama(names):
    return mock.Mock(list=lambda: {"models": [{"model": n} for n in names]})


class PerCheckTests(unittest.TestCase):
    """One pass and one fail case per check helper; everything is mocked."""

    def setUp(self):
        self.mod, _ = load()

    def test_python_pass_and_fail(self):
        with mock.patch.object(self.mod.sys, "version", "3.12.1 (x)"):
            self.assertTrue(self.mod.check_python()[0])
        with mock.patch.object(self.mod.sys, "version", "2.7.18 (x)"):
            self.assertFalse(self.mod.check_python()[0])

    def test_repo_pass_and_fail(self):
        outs = {"rev-parse": "main", "status": "M a\n?? b", "log": "abc1 msg"}
        with mock.patch.object(self.mod, "git", lambda *a: outs[a[0]]):
            ok, detail = self.mod.check_repo()
        self.assertTrue(ok)
        self.assertIn("2 uncommitted", detail)
        with mock.patch.object(self.mod, "git", lambda *a: ""):
            self.assertFalse(self.mod.check_repo()[0])

    def test_ollama_server_pass_and_fail(self):
        with mock.patch.dict(sys.modules, {"ollama": fake_ollama(["a", "b"])}):
            ok, detail = self.mod.check_ollama_server()
        self.assertTrue(ok)
        self.assertIn("2 model(s): a, b", detail)
        with mock.patch.dict(sys.modules, {"ollama": fake_ollama([])}):
            ok, detail = self.mod.check_ollama_server()
        self.assertFalse(ok)
        self.assertIn("none", detail)

    def test_model_present_pass_and_fail(self):
        brain = mock.Mock(MODEL="m1")
        with mock.patch.dict(sys.modules, {"brain": brain, "ollama": fake_ollama(["m1:latest"])}):
            self.assertTrue(self.mod.check_model_present()[0])
        with mock.patch.dict(sys.modules, {"brain": brain, "ollama": fake_ollama(["other"])}):
            self.assertFalse(self.mod.check_model_present()[0])

    def test_imports_pass_and_fail(self):
        with mock.patch.object(self.mod, "IMPORT_MODULES", ["json"]):
            self.assertEqual(self.mod.check_imports(), (True, "all clean"))
        with mock.patch.object(self.mod, "IMPORT_MODULES", ["json", "no_such_mod_xyz"]):
            ok, detail = self.mod.check_imports()
        self.assertFalse(ok)
        self.assertIn("no_such_mod_xyz(ModuleNotFoundError)", detail)

    def test_tools_registry_pass_and_fail(self):
        with mock.patch.dict(sys.modules, {"tools": mock.Mock(TOOL_FUNCTIONS={"a": 1})}):
            self.assertTrue(self.mod.check_tools_registry()[0])
        with mock.patch.dict(sys.modules, {"tools": mock.Mock(TOOL_FUNCTIONS={})}):
            self.assertFalse(self.mod.check_tools_registry()[0])

    def test_tray_process_pass_and_fail(self):
        name = self.mod.TRAY_PROCESS
        with mock.patch.object(self.mod.subprocess, "run", return_value=mock.Mock(stdout=f"{name} 1\n{name} 2")):
            ok, detail = self.mod.check_tray_process()
        self.assertTrue(ok)
        self.assertIn("2 ", detail)
        with mock.patch.object(self.mod.subprocess, "run", return_value=mock.Mock(stdout="INFO: none")):
            ok, detail = self.mod.check_tray_process()
        self.assertFalse(ok)
        self.assertIn("DOWN", detail)

    def test_conversation_pass_and_fail(self):
        def mods(shown):
            return {
                "conversation": mock.Mock(replay=lambda: shown),
                "memory_store": mock.Mock(load_history=lambda: [1, 2, 3]),
            }

        with mock.patch.dict(sys.modules, mods([{"role": "user"}])):
            ok, detail = self.mod.check_conversation()
        self.assertTrue(ok)
        self.assertIn("3 stored, 1 replayed", detail)
        with mock.patch.dict(sys.modules, mods([{"role": "tool"}])):
            self.assertFalse(self.mod.check_conversation()[0])
        with mock.patch.dict(sys.modules, mods([{"role": "assistant", "tool_calls": [1]}])):
            self.assertFalse(self.mod.check_conversation()[0])

    def test_voice_key_reports_presence_never_value(self):
        with mock.patch.dict(self.mod.os.environ, {"INWORLD_API_KEY": "sekret"}):
            ok, detail = self.mod.check_voice_key()
        self.assertTrue(ok)
        self.assertIn("set", detail)
        self.assertNotIn("sekret", detail)
        with mock.patch.dict(self.mod.os.environ, {}, clear=True):
            ok, detail = self.mod.check_voice_key()
        self.assertTrue(ok)
        self.assertIn("absent", detail)

    def test_round_trip_pass_and_fail(self):
        def mods(reply):
            brain = mock.Mock()
            brain.Brain.return_value.respond.return_value = (reply, None)
            return {"brain": brain, "safety": mock.Mock(RISKY_TOOLS=set())}

        with mock.patch.dict(sys.modules, mods("I am\na model.")):
            self.assertEqual(self.mod.check_round_trip(), (True, "I am a model."))
        with mock.patch.dict(sys.modules, mods("   ")):
            self.assertFalse(self.mod.check_round_trip()[0])


class RunChecksTests(unittest.TestCase):
    def run_with(self, do_ask):
        mod, _ = load()
        fakes = [(n, lambda n=n: (True, n)) for n, _ in mod.CHECKS]
        with mock.patch.object(mod, "CHECKS", fakes),                 mock.patch.object(mod, "check_round_trip", lambda: (True, "rt")):
            mod.run_checks(do_ask)
        return [n for _, n, _ in mod.results]

    def test_runs_every_check_in_order_without_round_trip(self):
        names = self.run_with(False)
        self.assertEqual(names, [n for n, _ in load()[0].CHECKS])
        self.assertNotIn("round-trip", names)

    def test_ask_appends_round_trip_last(self):
        self.assertEqual(self.run_with(True)[-1], "round-trip")


class MainTests(unittest.TestCase):
    def run_main(self, outcomes):
        mod, _ = load()

        def fake_run_checks(do_ask):
            for i, ok in enumerate(outcomes):
                mod.results.append((ok, f"c{i}", "d"))

        buf = io.StringIO()
        with mock.patch.object(mod, "run_checks", fake_run_checks), \
                mock.patch.object(sys, "argv", ["healthcheck.py"]), \
                redirect_stdout(buf):
            code = mod.main()
        return code, buf.getvalue()

    def test_main_nonzero_when_any_result_false(self):
        code, out = self.run_main([True, False])
        self.assertEqual(code, 1)
        self.assertIn("FAILED: c1", out)

    def test_main_zero_when_all_pass(self):
        code, out = self.run_main([True, True])
        self.assertEqual(code, 0)
        self.assertIn("all checks passed", out)


if __name__ == "__main__":
    unittest.main()
