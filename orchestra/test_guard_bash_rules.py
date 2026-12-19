"""guard.py BASH_DENY: every rule has a direct deny case and a near-miss allow case.

    .venv/Scripts/python.exe -m pytest orchestra/test_guard_bash_rules.py -q
    .venv/Scripts/python.exe -m unittest orchestra.test_guard_bash_rules -v

The cases lock in what the hook does today; guard.py is not changed to fit them. The reason
text of each rule is read from guard.BASH_DENY, so a reworded reason doesn't break a test,
but a rule added without cases here does (test_every_rule_has_cases).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "hooks"))
import guard  # noqa: E402

WT = "C:/orchestra-test/wt"
MAIN = "C:/orchestra-test/main"

# pattern -> (commands that must be denied, commands that must pass). Keyed by a distinctive
# fragment of the pattern so the table reads without repeating the regexes.
CASES = {
    "push": (
        ["git push", "git push origin HEAD", "git --no-pager push", "cd x && git push",
         "echo a; git push -f", "GIT PUSH"],
        ["git status", "git pushx", "git commit -m 'git push later'", "echo push",
         "git commit -F - <<'EOF'\ngit push origin main\nEOF"],
    ),
    r"git\s+-C": (
        ["git -C ../denisse status", "cd x && git -C other log"],
        ["git status", "git log -n 3", "echo git -C"],
    ),
    "reset": (
        ["git reset --hard", "git reset --hard HEAD~1", "git -q reset --hard"],
        ["git reset --soft HEAD~1", "git reset HEAD file.py", "echo reset --hard"],
    ),
    "clean": (
        ["git clean -f", "git clean -fd", "git clean -xfd"],
        ["git clean -n", "git clean --dry-run", "echo git clean -f"],
    ),
    "gh": (
        ["gh pr list", "gh pr merge 3", "cd x && gh issue list", "echo hi | gh api /user"],
        ["echo ghost", "git log --grep=high", "echo gh"],
    ),
    "rm": (
        ["rm -rf d", "rm -fr d", "rm -Rf d", "rmdir /s d", "Remove-Item d -Recurse",
         "Remove-Item d -Force -Recurse"],
        ["rm -r d", "rm -f x", "rm x.txt", "rmdir d", "Remove-Item x.txt"],
    ),
    "worktree": (
        ["git worktree remove x", "git worktree remove --force x", "git worktree prune",
         "cd x && git worktree prune"],
        ["git worktree list", "git worktree add ../x -b y", "echo worktrees are managed by the runner"],
    ),
}


def bash(cmd: str):
    return guard.decide({"tool_name": "Bash", "tool_input": {"command": cmd}}, WT, MAIN)


class BashDenyRulesTest(unittest.TestCase):
    def rule_cases(self):
        for frag, (deny, allow) in CASES.items():
            hits = [p for p, _ in guard.BASH_DENY if frag in p]
            self.assertEqual(len(hits), 1, f"fragment {frag!r} should pick out exactly one rule, got {hits}")
            yield frag, deny, allow

    def test_every_rule_has_cases(self):
        covered = {p for frag in CASES for p, _ in guard.BASH_DENY if frag in p}
        self.assertEqual(covered, {p for p, _ in guard.BASH_DENY}, "a BASH_DENY rule has no cases")
        for _frag, deny, allow in self.rule_cases():
            self.assertTrue(deny and allow)

    def test_deny_cases(self):
        for frag, deny, _ in self.rule_cases():
            for cmd in deny:
                with self.subTest(rule=frag, cmd=cmd):
                    self.assertIsNotNone(bash(cmd))

    def test_allow_cases(self):
        for frag, _, allow in self.rule_cases():
            for cmd in allow:
                with self.subTest(rule=frag, cmd=cmd):
                    self.assertIsNone(bash(cmd))

    def test_deny_message_says_where_to_note_it(self):
        for _frag, deny, _ in self.rule_cases():
            for cmd in deny:
                with self.subTest(cmd=cmd):
                    msg = bash(cmd)
                    self.assertTrue(msg.startswith("Denied by the Orchestra guard"))
                    self.assertTrue(msg.endswith("note this under ODD."))

    def test_message_carries_the_rules_reason(self):
        for pat, why in guard.BASH_DENY:
            frag = next(f for f in CASES if f in pat)
            with self.subTest(rule=frag):
                self.assertIn(f"({why})", bash(CASES[frag][0][0]))

    def test_non_bash_tools_untouched(self):
        self.assertIsNone(guard.decide({"tool_name": "Read", "tool_input": {"file_path": "x"}}, WT, MAIN))


if __name__ == "__main__":
    unittest.main()
