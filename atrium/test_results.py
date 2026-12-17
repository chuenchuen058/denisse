"""python -m unittest atrium.test_results -v

The weekly results digest (atrium/results.py) against a temp vault (a git repo) and a temp
Orchestra archive. Nothing here touches the real vault, the real .review or the scheduler."""
import copy
import datetime as dt
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import testing_git
from atrium import results
from atrium.test_atrium_config import full_config

SHIPPED = full_config()

# A finished week Mon 7 - Mon 14 Dec 2026; "now" falls in the week after.
NOW = dt.datetime(2026, 12, 16, 10, 0)
WEEK = dt.datetime(2026, 12, 7)

REPORT = """RESULT: {result}
GATE: run_checks --fast -> exit 0 (210 pass); does not cover: hardware
HUMAN: none
PREMISE: right
DONE:
- {done1}
- a line with no figure
- {done2}
NOT DONE:
- validation on 3 more patients
ODD:
- none
COMMITS: {commits}
"""

TASK = """# {title}
Queue: auto
Goal: {goal}

## Gate
"""


def w(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class ResultsDigestTest(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        self.tmp = Path(tempfile.mkdtemp())
        self.v, self.r = self.tmp / "vault", self.tmp / "repo"
        self.v.mkdir()
        self.cfg = copy.deepcopy(SHIPPED)
        self.cfg_path = self.tmp / "atrium.json"
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        env = mock.patch.dict(os.environ, {"DENISSE_VAULT": str(self.v), "ATRIUM_CONFIG": str(self.cfg_path)})
        env.start()
        self.addCleanup(env.stop)
        self.c = self.cfg["digest"]["results"]
        self.page = self.v / self.c["page"]

    def task(self, day, slug, title, goal, result="PASS", done1="Dice 0.91 on 20 IRCAD cases",
             done2="runtime 42 s per case", commits="ce9dc0a, 1234abcd"):
        d = f".review/archive/{day}"
        w(self.r, f"{d}/{slug}.md", TASK.format(title=title, goal=goal))
        w(self.r, f"{d}/{slug}.report.md", REPORT.format(result=result, done1=done1, done2=done2, commits=commits))

    def run_it(self, **kw):
        return results.run(repo=self.r, vault=self.v, now=NOW, commit=False, **kw)

    def test_the_week_is_the_one_digest_weekly_reports(self):
        from atrium import digest
        self.assertEqual(digest.due_weeks(NOW, digest._wc()), [WEEK])

    def test_passed_tasks_are_grouped_by_project_with_their_numbers(self):
        self.task("2026-12-08", "a-mmia", "MMIA: hepatic vein split", "split veins")
        self.task("2026-12-09", "b-tail", "Question for Chuen: what model to use", "simulate the tendon tail",
                  done1="best design: 5 segments, 250 mm", done2="8 tests")
        self.task("2026-12-10", "c-misc", "Something new", "do a thing", done1="3 files", done2="x 1")
        found = results.tasks(self.r / ".review", WEEK, WEEK + dt.timedelta(days=7), self.c)
        self.assertEqual([t["project"] for t in found], ["MMIA", "Robotic tail", self.c["unmatched"]])
        self.assertEqual(found[0]["numbers"], ["Dice 0.91 on 20 IRCAD cases", "runtime 42 s per case"])
        self.assertEqual(found[0]["commits"], ["ce9dc0a", "1234abcd"])
        # the NOT DONE line has a number but is not a result
        self.assertNotIn("validation on 3 more patients", found[0]["numbers"])

    def test_only_passed_reports_in_the_week_count(self):
        self.task("2026-12-08", "a-mmia", "MMIA: one", "x", result="PARTIAL")
        self.task("2026-12-06", "b-mmia", "MMIA: before the week", "x")
        self.task("2026-12-14", "c-mmia", "MMIA: after the week", "x")
        w(self.r, ".review/archive/closed-2026-12-08/d.report.md", "RESULT: PASS\nDONE:\n- 1\n")
        self.assertEqual(results.tasks(self.r / ".review", WEEK, WEEK + dt.timedelta(days=7), self.c), [])
        self.assertIn("nothing written", self.run_it())
        self.assertFalse(self.page.exists())

    def test_a_week_is_written_once_on_the_page(self):
        self.task("2026-12-08", "a-mmia", "MMIA: hepatic vein split", "x")
        msg = self.run_it()
        self.assertIn("1 task(s) in 1 project(s)", msg)
        text = self.page.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(self.c["new_page"]))
        self.assertIn("## Week of 07 Dec 2026", text)
        self.assertIn("### MMIA", text)
        self.assertIn("- **MMIA: hepatic vein split** (2026-12-08) · `ce9dc0a`, `1234abc`", text)
        self.assertIn("    - Dice 0.91 on 20 IRCAD cases", text)
        self.assertNotIn("a line with no figure", text)
        self.assertIn("already", self.run_it())
        self.assertEqual(self.page.read_text(encoding="utf-8"), text)

    def test_dry_run_writes_nothing(self):
        self.task("2026-12-08", "a-mmia", "MMIA: hepatic vein split", "x")
        out = self.run_it(dry=True)
        self.assertIn("### MMIA", out)
        self.assertFalse(self.page.exists())

    def test_explicit_week(self):
        self.task("2026-11-25", "a-tail", "Robotic tail firmware tests", "x")
        self.run_it(week=dt.date(2026, 11, 26))
        self.assertIn("## Week of 23 Nov 2026", self.page.read_text(encoding="utf-8"))

    def test_a_report_without_numbers_says_so(self):
        self.task("2026-12-08", "a-mmia", "MMIA: tidy", "x", done1="renamed things", done2="moved files")
        self.run_it()
        self.assertIn(self.c["no_numbers"], self.page.read_text(encoding="utf-8"))

    def test_off(self):
        self.c["on"] = False
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.assertEqual(self.run_it(), self.c["words"]["off"])

    def test_only_the_page_is_committed(self):
        testing_git.init_repo(self.v)
        w(self.v, "other.md", "untracked, left alone")
        self.task("2026-12-08", "a-mmia", "MMIA: hepatic vein split", "x")
        msg = results.run(repo=self.r, vault=self.v, now=NOW, commit=True)
        self.assertNotIn("not committed", msg)
        files = subprocess.run(["git", "show", "--name-only", "--format=%s", "HEAD"], cwd=self.v,
                               capture_output=True, text=True, check=True).stdout.split("\n")
        self.assertEqual(files[0], self.c["commit"].format(week_id="2026-12-07"))
        self.assertEqual([f for f in files[1:] if f], [self.c["page"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
