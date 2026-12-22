"""GitHub summaries use temp files; no test modules or live services are run."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_checks


def row(suite, status="PASS", output="Ran 3 tests in 0.1s\n\nOK\n"):
    return {"suite": suite, "status": status,
            "passed": status in ("PASS", "SKIP-SLOW", "QUARANTINED"),
            "seconds": 1.2, "detail": "fixture", "output": output,
            "exit_code": 0 if status == "PASS" else 1, "refusals": []}


class SlowestModules(unittest.TestCase):
    def test_lists_slowest_first_and_flags_only_modules_over_ceiling(self):
        rows = [dict(row("a.py"), seconds=5.0), dict(row("b.py"), seconds=90.0),
                dict(row("c.py"), seconds=30.0), dict(row("skipped.py"), seconds=0.0, exit_code=None)]
        lines, over = run_checks.slowest_lines(rows, shown=2, ceiling=60)
        self.assertEqual(len(lines), 3)
        self.assertIn("b.py", lines[1])
        self.assertIn("c.py", lines[2])
        self.assertEqual([r["suite"] for r in over], ["b.py"])

    def test_nothing_over_when_all_under(self):
        self.assertEqual(run_checks.slowest_lines([row("a.py")], ceiling=60)[1], [])


class RetimeOver(unittest.TestCase):
    """A module over the ceiling under parallel load is re-timed alone before it fails --fast."""

    def retime(self, alone):
        slow = dict(row("slow.py"), seconds=90.0)
        rows = [row("a.py"), slow]
        with patch.object(run_checks, "run_one", return_value=alone), redirect_stdout(io.StringIO()):
            still = run_checks.retime_over(rows, [slow], {}, Path("."), ceiling=60)
        return rows, still

    def test_fast_alone_is_load_not_a_slow_suite(self):
        rows, still = self.retime(dict(row("slow.py"), seconds=20.0))
        self.assertEqual(still, [])
        self.assertIn("20.0s alone", rows[1]["detail"])

    def test_still_slow_alone_stays_over(self):
        rows, still = self.retime(dict(row("slow.py"), seconds=75.0))
        self.assertEqual([r["suite"] for r in still], ["slow.py"])

    def test_failing_alone_replaces_the_row(self):
        rows, still = self.retime(row("slow.py", status="FAIL"))
        self.assertEqual(still, [])
        self.assertFalse(rows[1]["passed"])


class GitHubSummary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "summary.md"
        env = patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(self.path)})
        env.start()
        self.addCleanup(env.stop)

    def test_appends_table_failures_first_without_reordering_rows(self):
        self.path.write_text("Existing summary\n", encoding="utf-8")
        rows = [row("a_pass.py"), row("z_fail.py", "FAIL"), row("b_timeout.py", "TIMEOUT"),
                row("c_guard.py", "GUARD")]
        run_checks.github_summary(rows)
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("Existing summary\n"))
        table = [line for line in text.splitlines() if line.startswith("| <code>")]
        self.assertEqual(table, [
            "| <code>b_timeout.py</code> | TIMEOUT | 1.2 | 3 |",
            "| <code>c_guard.py</code> | GUARD | 1.2 | 3 |",
            "| <code>z_fail.py</code> | FAIL | 1.2 | 3 |",
            "| <code>a_pass.py</code> | PASS | 1.2 | 3 |",
        ])
        self.assertEqual(rows[0]["suite"], "a_pass.py")
        self.assertEqual(text.count("<details>"), 3)
        self.assertNotIn("<summary>a_pass.py", text)
        run_checks.github_summary([row("second_run.py")])
        appended = self.path.read_text(encoding="utf-8")
        self.assertTrue(appended.startswith(text))
        self.assertIn("second_run.py", appended)

    def test_failure_excerpt_is_first_twenty_lines_and_escaped(self):
        output = "\n".join(["</pre></details><script>& café"] + [f"line {n}" for n in range(2, 26)])
        run_checks.github_summary([row("bad|<module>.py", "FAIL", output)])
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("bad&#124;&lt;module&gt;.py", text)
        self.assertIn("&lt;/pre&gt;&lt;/details&gt;&lt;script&gt;&amp; café", text)
        self.assertIn("line 20</pre>", text)
        self.assertNotIn("line 21", text)
        self.assertNotIn("<script>", text)
        self.assertEqual(text.count("</details>"), 1)

    def test_skipped_unknown_and_empty_failure_output(self):
        rows = [row("skip.py", "SKIP-SLOW"), row("quarantine.py", "QUARANTINED"),
                row("unknown.py", output="finished"), row("crash.py", "FAIL", "")]
        for skipped in rows[:2]:
            del skipped["output"]
        run_checks.github_summary(rows)
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(text.count("| 1.2 | - |"), 4)
        self.assertEqual(text.count("<details>"), 1)
        self.assertIn("(no output captured)", text)

    def test_unset_or_empty_environment_does_not_write(self):
        for value in (None, ""):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("GITHUB_STEP_SUMMARY", None)
                else:
                    os.environ["GITHUB_STEP_SUMMARY"] = value
                run_checks.github_summary([row("pass.py")])
                self.assertFalse(self.path.exists())

    def test_test_counts(self):
        cases = [("Ran 1 test in 0.1s\nOK", 1), ("Ran 0 tests in 0s\nOK", 0),
                 ("Ran 2 tests in 0s\nRan 4 tests in 0s\nFAILED", 4),
                 ("7/9 passed", 9), ("Checks: 3/5 OK", 5), ("Crash before tests", None)]
        for output, expected in cases:
            with self.subTest(output=output):
                self.assertEqual(run_checks.test_count(output), expected)

    def test_a_red_run_ends_by_naming_the_modules_that_did_not_pass(self):
        rows = [row("a_pass.py"), row("m_fail.py", "FAIL"), row("skip.py", "SKIP-SLOW"),
                row("t_timeout.py", "TIMEOUT"), row("z_pass.py")]
        self.assertEqual(run_checks.failed_line(rows), "not passed: m_fail.py (FAIL), t_timeout.py (TIMEOUT)")
        self.assertEqual(run_checks.failed_line([row("a_pass.py"), row("skip.py", "SKIP-SLOW")]), "")
        module = run_checks.ROOT / "scripts" / "test_fixture.py"
        for status, last in (("FAIL", "not passed: scripts/test_fixture.py (FAIL)"), ("PASS", None)):
            out = io.StringIO()
            with self.subTest(status=status), \
                 patch.object(sys, "argv", ["run_checks.py"]), \
                 patch.object(sys, "platform", "win32"), \
                 patch.dict(os.environ, {run_checks.RETRIES_ENV: "0"}), \
                 patch.object(run_checks, "discover", return_value=[module, module]), \
                 patch.object(run_checks, "markers", return_value={}), \
                 patch.object(run_checks, "run_one", side_effect=[row("scripts/test_fixture.py", status),
                                                                  row("scripts/test_zzz.py")]), \
                 redirect_stdout(out):
                run_checks.main()
            lines = out.getvalue().strip().splitlines()
            if last:  # the runner's park reason is the tail of this output: the name must be in it
                self.assertEqual(lines[-1], last)
            else:
                self.assertNotIn("not passed", out.getvalue())

    def test_main_writes_summary_on_pass_and_failure_and_keeps_json_transcript_free(self):
        report = Path(self.tmp.name) / "checks.json"
        module = run_checks.ROOT / "scripts" / "test_fixture.py"
        for status, expected_exit in (("PASS", 0), ("FAIL", 1)):
            with self.subTest(status=status), \
                 patch.object(sys, "argv", ["run_checks.py", "--report", str(report)]), \
                 patch.object(sys, "platform", "win32"), \
                 patch.dict(os.environ, {run_checks.RETRIES_ENV: "0"}), \
                 patch.object(run_checks, "discover", return_value=[module]), \
                 patch.object(run_checks, "markers", return_value={}), \
                 patch.object(run_checks, "run_one", return_value=row("scripts/test_fixture.py", status)), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(run_checks.main(), expected_exit)
            text = self.path.read_text(encoding="utf-8")
            self.assertIn(f"| {status} | 1.2 | 3 |", text)
            result = json.loads(report.read_text(encoding="utf-8"))["results"][0]
            self.assertEqual(result["status"], status)
            self.assertNotIn("output", result)


    def test_a_failure_that_passes_alone_is_flaky_not_red(self):
        """CI sets RUN_CHECKS_RETRIES=1 (17 Dec 2026); the tests above pin it to 0, so this one covers it."""
        module = run_checks.ROOT / "scripts" / "test_fixture.py"
        out = io.StringIO()
        with patch.object(sys, "argv", ["run_checks.py", "--retries", "1"]), \
             patch.object(sys, "platform", "win32"), \
             patch.object(run_checks, "discover", return_value=[module]), \
             patch.object(run_checks, "markers", return_value={}), \
             patch.object(run_checks, "run_one", side_effect=[row("scripts/test_fixture.py", "FAIL"),
                                                              row("scripts/test_fixture.py")]), \
             redirect_stdout(out):
            self.assertEqual(run_checks.main(), 0)
        self.assertIn("FLAKY", out.getvalue())
        self.assertNotIn("not passed", out.getvalue())


class ArgumentsAndSelection(unittest.TestCase):
    def test_parser_defaults_and_flags(self):
        args = run_checks.build_parser().parse_args(["--fast", "-j", "3", "invest", "tutor"])
        self.assertTrue(args.fast)
        self.assertFalse(args.desktop)
        self.assertEqual((args.jobs, args.only), (3, ["invest", "tutor"]))
        with patch.dict(os.environ, {run_checks.RETRIES_ENV: "2"}):
            self.assertEqual(run_checks.build_parser().parse_args([]).retries, 2)

    def select(self, argv, marks):
        args = run_checks.build_parser().parse_args(argv)
        paths = [run_checks.ROOT / name for name in marks]
        with patch.object(run_checks, "markers", side_effect=lambda p: marks[p.name]):
            return run_checks.select_modules(args, paths)

    def test_markers_decide_skip_and_run(self):
        marks = {"a.py": {}, "b.py": {"slow": ""}, "c.py": {"desktop": "x"},
                 "d.py": {"quarantine": ""}}
        rows, todo = self.select(["--fast"], marks)
        self.assertEqual([p.name for p in todo], ["a.py"])
        self.assertEqual({r["suite"]: r["status"] for r in rows},
                         {"b.py": "SKIP-SLOW", "c.py": "SKIP-DESKTOP", "d.py": "QUARANTINED"})
        self.assertEqual([r for r in rows if r["suite"] == "d.py"][0]["detail"], "(no reason given)")
        rows, todo = self.select(["--desktop"], marks)
        self.assertEqual(sorted(p.name for p in todo), ["a.py", "b.py", "c.py"])

    def test_only_filters_by_path_substring(self):
        rows, todo = self.select(["b."], {"a.py": {}, "b.py": {}})
        self.assertEqual(([p.name for p in todo], rows), (["b.py"], []))

    def test_build_env_is_sandboxed(self):
        with tempfile.TemporaryDirectory() as tmp,              patch.dict(os.environ, {"GIT_DIR": "x", run_checks.SLOW_ENV: ""}):
            env = run_checks.build_env(Path(tmp), fast=False)
            self.assertEqual(env["DENISSE_VAULT"], str(Path(tmp) / "vault"))
            self.assertEqual(env[run_checks.SLOW_ENV], "1")
            self.assertNotIn("GIT_DIR", env)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {run_checks.SLOW_ENV: ""}):
            self.assertNotEqual(run_checks.build_env(Path(tmp), fast=True).get(run_checks.SLOW_ENV), "1")


class FunctionSize(unittest.TestCase):
    def test_no_function_over_sixty_lines(self):
        import ast
        tree = ast.parse(Path(run_checks.__file__).read_text(encoding="utf-8"))
        big = [(n.name, n.end_lineno - n.lineno + 1) for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.end_lineno - n.lineno + 1 > 60]
        self.assertEqual(big, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
