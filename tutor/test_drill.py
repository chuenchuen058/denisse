r"""tutor/drill.py: code drills -- a fixture vault with a week of code, a fake engine, the real sandbox.

The sandbox is real (a child python in a temp folder) but only ever runs the fixture's own
tiny functions and the test's own submissions. Never touches the real vault, Ollama or the network.

    .venv\Scripts\python.exe -m unittest tutor.test_drill -v
"""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tutor import conf, drill, errlog  # noqa: E402
from tutor.test_dive import MODULES, SS, _write, make_vault  # noqa: E402

CODE = '''import math


def trapezoid(ys, h):
    """Trapezium rule for equally spaced samples ys, spacing h."""
    total = 0.0
    for i in range(len(ys) - 1):
        total += (ys[i] + ys[i + 1]) * h / 2
    return total
'''
TESTS = [{"call": "trapezoid([0, 1, 2], 1)", "expected": "2.0"},
         {"call": "trapezoid([1, 1, 1, 1], 0.5)", "expected": "1.5"},
         {"call": "trapezoid([2, 4], 3)", "expected": "9.0"}]


def tests_model(log, tests=TESTS):
    def call(system, user, **kw):
        log.append(user)
        return json.dumps({"tests": tests})
    return call


class DrillFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="denisse-drill-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.paths = make_vault(self.tmp)
        self.module = next(m for m in conf.modules(self.paths) if m.folder.endswith(SS))
        _write(os.path.join(self.paths.vault, MODULES, SS, "Week 3", "quadrature.py"), CODE)
        self.log = []
        self.calls = {"local": tests_model(self.log)}
        self.out = []

    def set(self, mode, week=3):
        original = drill._D["modes"]
        drill._D["modes"] = [mode]
        self.addCleanup(drill._D.__setitem__, "modes", original)
        return drill.set_drill(self.paths, self.module, week, self.calls, random.Random(1))


class SettingTests(DrillFixture):
    def test_bug_drill_has_one_planted_bug_the_tests_catch(self):
        item = self.set("bug")
        self.assertEqual(item["mode"], "bug")
        self.assertTrue(item["bug"])
        self.assertNotEqual(item["code"].strip(), CODE.split("\n\n\n", 1)[1].strip())
        self.assertFalse(drill.passed(drill.run_in_sandbox(item["header"] + "\n" + item["code"], item["tests"])))

    def test_complete_drill_is_a_stub_with_signature_and_docstring(self):
        item = self.set("complete")
        self.assertIn("def trapezoid(ys, h)", item["code"])
        self.assertIn("Trapezium rule", item["code"])
        self.assertNotIn("total +=", item["code"])

    def test_no_code_in_the_week_is_said(self):
        with self.assertRaises(drill.DrillError):
            drill.set_drill(self.paths, self.module, 5, self.calls, random.Random(1))

    def test_tests_that_fail_on_the_original_are_not_kept(self):
        wrong = [{"call": "trapezoid([0, 1, 2], 1)", "expected": "99"}, {"call": "trapezoid([1], 1)", "expected": "7"}]
        with self.assertRaises(drill.DrillError):
            drill.set_drill(self.paths, self.module, 3, {"local": tests_model([], wrong)}, random.Random(1))


class CheckingTests(DrillFixture):
    def test_planted_bug_fix_passes(self):
        item = self.set("bug")
        fixed = item["header"] + "\n\n" + CODE.split("\n\n\n", 1)[1]
        result = drill.check(self.paths, self.module, fixed, say=self.out.append)
        self.assertTrue(result["passed"], self.out)
        self.assertIn("PASS", self.out[0])
        self.assertIsNone(drill.don.load_json(self.paths, drill.state_name(self.module))["open"])

    def test_unfixed_code_fails_explains_and_logs(self):
        item = self.set("bug")
        result = drill.check(self.paths, self.module, item["header"] + "\n" + item["code"], say=self.out.append)
        text = "\n".join(self.out)
        self.assertFalse(result["passed"])
        self.assertIn("returned", text)
        self.assertIn("planted bug", text)
        self.assertTrue(errlog.load(self.paths, self.module))
        self.assertIsNotNone(drill.don.load_json(self.paths, drill.state_name(self.module))["open"])

    def test_syntax_error_and_exception_are_reported_not_raised(self):
        self.set("complete")
        drill.check(self.paths, self.module, "def trapezoid(:\n", say=self.out.append)
        self.assertIn("did not run", self.out[0])
        drill.check(self.paths, self.module, "def trapezoid(ys, h):\n    return 1 / 0\n", say=self.out.append)
        self.assertTrue(any("ZeroDivisionError" in line for line in self.out))

    def test_infinite_loop_times_out(self):
        self.set("complete")
        old = drill._D["timeout_s"]
        drill._D["timeout_s"] = 2
        self.addCleanup(drill._D.__setitem__, "timeout_s", old)
        drill.check(self.paths, self.module, "def trapezoid(ys, h):\n    while True:\n        pass\n", say=self.out.append)
        self.assertIn("did not finish", self.out[0])

    def test_runs_only_in_a_temp_folder_and_cannot_write_or_spawn_outside(self):
        self.set("complete")
        marker = os.path.join(self.tmp, "escaped.txt")
        evil = (f"import os, subprocess\n"
                f"open({marker!r}, 'w').write('x')\n"
                f"def trapezoid(ys, h):\n    return 0\n")
        cwd = os.getcwd()
        # The sandboxes go in a temp folder of this test's own: the system one is shared with every
        # other gate running on the machine (parallel lanes, the runner's integration gate), and on
        # 16 Dec 2026 another run's live don-drill- folder failed this check in a combined tree.
        sandboxes = os.path.join(self.tmp, "sandboxes")
        os.mkdir(sandboxes)
        old_tempdir = tempfile.tempdir
        tempfile.tempdir = sandboxes
        self.addCleanup(setattr, tempfile, "tempdir", old_tempdir)
        drill.check(self.paths, self.module, evil, say=self.out.append)
        self.assertFalse(os.path.exists(marker))
        self.assertIn("blocked", "\n".join(self.out))
        spawn = "import subprocess\nsubprocess.run(['cmd', '/c', 'echo hi'])\ndef trapezoid(ys, h):\n    return 0\n"
        self.out.clear()
        drill.check(self.paths, self.module, spawn, say=self.out.append)
        self.assertIn("blocked", "\n".join(self.out))
        self.assertEqual(os.getcwd(), cwd)
        self.assertFalse([d for d in os.listdir(sandboxes) if d.startswith("don-drill-")])

    def test_no_open_drill_is_said(self):
        with self.assertRaises(drill.DrillError):
            drill.check(self.paths, self.module, "x = 1", say=self.out.append)


if __name__ == "__main__":
    unittest.main()
