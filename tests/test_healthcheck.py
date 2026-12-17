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
