"""guard.py main(): the hook as Claude Code runs it, a JSON event on stdin and the decision on stdout.

    .venv/Scripts/python.exe -m unittest orchestra.test_guard_main -v

decide() is covered by test_guard_bash_rules and test_guard_extra_roots; here it is the wrapper:
a refusal must reach stdout whatever happens to hook.log, and the event is UTF-8 whatever the
console code page is.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "hooks" / "guard.py"
sys.path.insert(0, str(HOOK.parent))
import guard  # noqa: E402


class GuardMainTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def worktree(self, name: str = "wt", review: bool = True) -> Path:
        wt = self.base / name
        (wt / ".review").mkdir(parents=True) if review else wt.mkdir(parents=True)
        return wt

    def hook(self, wt: Path, event: bytes) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        env.update(ORCHESTRA_WORKTREE=str(wt), ORCHESTRA_MAIN=str(self.base / "main"))
        return subprocess.run([sys.executable, str(HOOK)], input=event, capture_output=True, env=env, timeout=60)

    @staticmethod
    def event(tool: str, **inp) -> bytes:
        return json.dumps({"tool_name": tool, "tool_input": inp}, ensure_ascii=False).encode("utf-8")

    def denied(self, r: subprocess.CompletedProcess) -> str:
        out = r.stdout.decode("utf-8").strip()
        return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""

    def test_refusal_is_printed_and_logged(self):
        wt = self.worktree()
        r = self.hook(wt, self.event("Bash", command="git push"))
        self.assertEqual(r.returncode, 0)
        self.assertIn("pushing", self.denied(r))
        self.assertIn("Bash DENY", (wt / ".review" / "hook.log").read_text(encoding="utf-8"))

    def test_refusal_is_printed_when_the_log_cannot_be_written(self):
        wt = self.worktree(review=False)  # no .review folder: hook.log can't be opened
        r = self.hook(wt, self.event("Bash", command="git push"))
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("pushing", self.denied(r))

    def test_allowed_call_prints_nothing(self):
        wt = self.worktree()
        r = self.hook(wt, self.event("Bash", command="git status"))
        self.assertEqual((r.returncode, r.stdout), (0, b""))
        self.assertIn("Bash ok", (wt / ".review" / "hook.log").read_text(encoding="utf-8"))

    def test_event_is_read_as_utf8(self):
        wt = self.worktree("wt-\u00e9t\u00e9")  # the path in the event must match the one in the environment
        r = self.hook(wt, self.event("Write", file_path=str(wt / "notes" / "caf\u00e9.md"), content="x"))
        self.assertEqual(self.denied(r), "")
        r = self.hook(wt, self.event("Write", file_path=str(self.base / "elsewhere" / "caf\u00e9.md"), content="x"))
        self.assertIn("caf\u00e9.md", self.denied(r))

    def test_a_broken_event_fails_open_and_is_logged(self):
        wt = self.worktree()
        r = self.hook(wt, b"not json")
        self.assertEqual((r.returncode, r.stdout), (0, b""))
        self.assertIn("guard error", (wt / ".review" / "hook.log").read_text(encoding="utf-8"))

    def test_no_main_checkout_named_means_no_main_checkout_rule(self):
        here = os.getcwd().replace("\\", "/")
        event = {"tool_name": "Bash", "tool_input": {"command": f'ls "{here}/sub"'}}
        self.assertIsNone(guard.decide(event, "C:/orchestra-test/wt", ""))
        self.assertIsNotNone(guard.decide(event, "C:/orchestra-test/wt", here))


if __name__ == "__main__":
    unittest.main()
