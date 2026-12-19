"""scripts/healthcheck.py: all ok -> exit 0, one check failing -> exit 1 and named,
a check raising -> recorded as FAIL with the exception, not a crash.

    .venv\\Scripts\\python.exe scripts\\test_healthcheck.py
Every moving part (git, ollama, tasklist, brain, tools, memory) is faked; nothing real is touched.
"""
import contextlib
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


if __name__ == "__main__":
    unittest.main()
