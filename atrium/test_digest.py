"""python -m unittest atrium.test_digest -v

The laptop digest (atrium/digest.py) and the shared chat-note writer (atrium/chatlog.py)
against a temp vault (a git repo), a temp Denisse repo and a fake runner.log. Nothing
here touches the real vault, the real repo's .review, or the scheduler."""
import copy
import datetime as dt
import importlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import testing_git
from atrium import conf
from atrium.test_atrium_config import full_config

SHIPPED = full_config()  # config.json with its layered blocks filled from config_defaults.json
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_CONFIG_NOSYSTEM": "1"}


def w(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def git(cwd, *args, env=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, **(env or {})}).stdout


def commit(cwd, rel, text, msg, when):
    w(cwd, rel, text)
    stamp = when.astimezone().isoformat(timespec="seconds")
    git(cwd, "add", "--", rel)
    git(cwd, "commit", "-q", "-m", msg, env={"GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp})


def stamp(t):
    return t.isoformat(timespec="seconds")


NOW_FILE = "fixture-now.txt"  # beside the template's repos: the time its commits were dated from


def hourly_repos(root):
    """DigestTest's vault and repo: an old and a recent commit in each (testing_git.from_template)."""
    v, r = root / "vault", root / "repo"
    now = dt.datetime.now().replace(microsecond=0)
    recent, old = now - dt.timedelta(minutes=30), now - dt.timedelta(hours=5)
    for d in (v, r):
        d.mkdir()
        git(d, "init", "-q")
    commit(v, "hot.md", "# Hot\n", "vault: an old commit", old)
    commit(v, "Atlas/Academic/SEM 1 Modules/Maths/Maths Week 3.md", "notes\n",
           "Don: Maths week 3 tutor note", recent)
    commit(r, "a.py", "x = 1\n", "an old repo commit", old)
    commit(r, "b.py", "y = 2\n", "tray: fix the mic toggle", recent)
    w(root, NOW_FILE, stamp(now))


def weekly_repos(root):
    """WeeklyDigestTest's vault, Denisse repo and project, with the project's week of commits."""
    v, r, p = root / "vault", root / "denisse", root / "proj"
    start, end = WeeklyDigestTest.START, WeeklyDigestTest.END
    for d in (v, r, p):
        d.mkdir()
        git(d, "init", "-q")
    commit(v, "hot.md", "# Hot\n", "vault: first", start - dt.timedelta(days=30))
    commit(p, "ROADMAP.md", ROADMAP_V1, "roadmap: v1", start - dt.timedelta(hours=12))
    commit(p, "y.py", "y\n", "just before the week", start - dt.timedelta(seconds=1))
    commit(p, "x.py", "x\n", "at the week's first second", start)
    commit(p, "ROADMAP.md", ROADMAP_V2, "roadmap: tick Alpha, add Echo, drop Charlie",
           start + dt.timedelta(days=1))
    commit(p, "ROADMAP.md", ROADMAP_V3, "roadmap: tick Bravo at the next week's start", end)


class DigestTest(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        self.tmp = Path(tempfile.mkdtemp())
        self.v, self.r = self.tmp / "vault", self.tmp / "repo"
        self.cfg_path = self.tmp / "atrium.json"
        self.cfg = copy.deepcopy(SHIPPED)
        self.env = mock.patch.dict(os.environ, {**GIT_ENV, "DENISSE_VAULT": str(self.v),
                                                "ATRIUM_CONFIG": str(self.cfg_path)})
        self.env.start()
        # the two repos and their four commits are made once for the class and copied for each
        # test (ten git processes a test on Windows was most of this class's time); the clock the
        # commits were dated from comes with the copy, so every test's "now" fits them
        testing_git.from_template(self, self.tmp, hourly_repos)
        self.now = dt.datetime.fromisoformat((self.tmp / NOW_FILE).read_text(encoding="utf-8"))
        self.recent, self.old = self.now - dt.timedelta(minutes=30), self.now - dt.timedelta(hours=5)
        self.write_cfg()
        w(self.r, ".review/runner.log", "\n".join([
            f"{stamp(self.old)} PASS old-task after 9s (attempt 1, $9.00) prompt x",
            f"{stamp(self.recent)} START t-one lane=codex weight=heavy",
            f"{stamp(self.recent)} PASS t-one after 289s (attempt 1, $1.21) prompt f0c tokens in 44",
            f"{stamp(self.recent)} PARKED t-two: PARTIAL: a blind re-run won't change it",
            f"{stamp(self.recent)} PARTIAL t-two after 363s (attempt 1, unknown) prompt 782",
            f"{stamp(self.recent)} runner gate t-one: pass: 2 command(s) exited 0",
            f"{stamp(self.recent)} push t-one: pushed 2 commit(s) to origin/master",
            f"{stamp(self.recent)} push t-three: not pushed (behind)",
            f"{stamp(self.recent)} merge review/t-one: merged",
            "not a log line"]) + "\n")
        w(self.r, ".review/queue/q-auto.md", "# Auto task title\nQueue: auto\n")
        w(self.r, ".review/queue/q-draft.md", "# Draft task title\nQueue: draft\n")
        w(self.r, ".review/parked/t-two.md", "# Parked task title\nQueue: auto\n")
        w(self.r, ".review/parked/t-two.report.md", "RESULT: PARTIAL\n")
        page = w(self.v, "Atlas/Academic/Study Progress.md", "progress\n")
        os.utime(page, (self.recent.timestamp(), self.recent.timestamp()))
        stale = w(self.v, "Atlas/Academic/SEM 1 Modules/Maths/Old.md", "old\n")
        os.utime(stale, (self.old.timestamp(), self.old.timestamp()))
        week = self.v / "Atlas/Academic/SEM 1 Modules/Maths/Maths Week 3.md"
        os.utime(week, (self.recent.timestamp(), self.recent.timestamp()))
        w(self.v, "Dev/digest-state.json", json.dumps({"last": stamp(self.now - dt.timedelta(hours=1))}))

    def tearDown(self):
        self.env.stop()
        from atrium import context, handoff, chatlog, digest
        for m in (context, handoff, chatlog, digest):
            importlib.reload(m)

    def write_cfg(self):
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        from atrium import context, handoff, chatlog, digest
        importlib.reload(context); importlib.reload(handoff); importlib.reload(chatlog)
        self.d = importlib.reload(digest)
        self.chatlog = chatlog

    def run_digest(self, **kw):
        return self.d.run(repo=self.r, vault=self.v, now=kw.pop("now", self.now), **kw)

    def note(self):
        d = self.now.date().isoformat()
        return self.v / "Calendar" / "Chats" / d[:7] / f"{d} claude hub.md"  # its month folder

    def handoff(self):
        return self.v / "Calendar" / f"Handoff-{self.now.date().isoformat()}.md"

    # ------------------------------------------------------------------
    def test_digest_collects_every_source_since_the_last_point(self):
        out = self.run_digest()
        self.assertTrue(out.startswith("saved "), out)
        text = self.note().read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: \""))
        self.assertIn("## Laptop digest", text)
        for want in ("- started: t-one", "- passed: t-one", "- parked: t-two", "- partial: t-two",
                     "- pushed: t-one", "- not pushed: t-three", "- merged: t-one",
                     "- spend: $1.21 over 1 run(s)",
                     "tray: fix the mic toggle", "Don: Maths week 3 tutor note",
                     "[[Study Progress]]", "[[Maths Week 3]]",
                     "- waiting: 1 task(s): Auto task title",
                     "approve draft Draft task title", "parked Parked task title"):
            self.assertIn(want, text)
        for gone in ("old-task", "$9.00", "an old repo commit", "vault: an old commit", "[[Old]]",
                     "runner gate", "t-two.report"):
            self.assertNotIn(gone, text)
        order = [text.index(f"### {s['title']}") for s in SHIPPED["digest"]["sections"]]
        self.assertEqual(order, sorted(order))  # the config's section order
        self.assertIn("[atrium] laptop digest saved", self.handoff().read_text(encoding="utf-8"))
        self.assertEqual(json.loads((self.v / "Dev/digest-state.json").read_text())["last"], stamp(self.now))

    def test_only_the_two_notes_are_committed(self):
        w(self.v, "hot.md", "# Hot\nan unsaved edit\n")
        w(self.v, "scratch.md", "untracked\n")
        self.run_digest()
        files = git(self.v, "show", "--name-only", "--format=%s", "HEAD").split("\n")
        self.assertTrue(files[0].startswith("Atrium: laptop digest"))
        self.assertEqual(sorted(f for f in files[1:] if f), sorted([
            f"Calendar/Chats/{self.now.date().isoformat()[:7]}/{self.now.date().isoformat()} claude hub.md",
            f"Calendar/Handoff-{self.now.date().isoformat()}.md"]))
        status = git(self.v, "status", "--porcelain")
        self.assertIn("hot.md", status)
        self.assertIn("scratch.md", status)
        self.assertFalse((self.v / ".obsidian").exists())

    def test_runs_never_repeat_and_quiet_hours_write_nothing(self):
        self.run_digest()
        head = git(self.v, "rev-parse", "HEAD")
        before = self.note().read_text(encoding="utf-8")
        later = self.now + dt.timedelta(minutes=5)
        out = self.run_digest(now=later)  # the queue still has tasks, but that isn't activity
        self.assertIn("nothing written", out)
        self.assertEqual(self.note().read_text(encoding="utf-8"), before)
        self.assertEqual(git(self.v, "rev-parse", "HEAD"), head)  # its own commit isn't news
        self.assertEqual(json.loads((self.v / "Dev/digest-state.json").read_text())["last"], stamp(later))

    def test_dry_run_writes_nothing_and_keeps_the_state(self):
        state = (self.v / "Dev/digest-state.json").read_text()
        out = self.run_digest(dry=True)
        self.assertIn("passed: t-one", out)
        self.assertIn(SHIPPED["digest"]["dry_header"], out)
        self.assertFalse(self.note().exists())
        self.assertFalse(self.handoff().exists())
        self.assertEqual((self.v / "Dev/digest-state.json").read_text(), state)

    def test_since_hours_overrides_the_state(self):
        out = self.run_digest(dry=True, since_hours=6)
        self.assertIn("old-task", out)
        self.assertIn("an old repo commit", out)

    def test_first_run_without_state_uses_the_configured_window(self):
        (self.v / "Dev/digest-state.json").unlink()
        self.cfg["digest"]["first_run_hours"] = 0.1  # six minutes: misses everything from 30 min ago
        self.write_cfg()
        self.assertIn("nothing", self.run_digest(dry=True))

    def test_wording_order_and_limits_come_from_data(self):
        c = self.cfg["digest"]
        c["section_max_lines"] = 2
        c["more"] = "- and {n} others"
        c["section_heading"] = "#### {title}!"
        c["sections"][0]["title"] = "Runner"
        c["sections"] = [c["sections"][1], c["sections"][0]]
        self.write_cfg()
        out = self.run_digest(dry=True)
        self.assertIn("#### Runner!", out)
        self.assertLess(out.index("#### Denisse repo!"), out.index("#### Runner!"))
        self.assertIn("- and 6 others", out)  # 8 runner lines (7 labels + spend), 2 shown
        c["max_lines"] = 1
        self.write_cfg()
        self.assertNotIn("#### Runner!", self.run_digest(dry=True))

    def test_hub_and_laptop_digests_share_the_note_under_their_own_headings(self):
        at = self.now.replace(hour=10, minute=0)
        self.chatlog.save("hub", "hub said this", vault=self.v, now=at)
        self.chatlog.save("atrium", "laptop did that", vault=self.v, now=at.replace(minute=5),
                          since="x", lines=1, sections="Orchestra")
        self.chatlog.save("hub", "hub said more", vault=self.v, now=at.replace(minute=9))
        text = (self.v / "Calendar" / "Chats" / at.date().isoformat()[:7] / f"{at.date().isoformat()} claude hub.md").read_text(encoding="utf-8")
        self.assertIn("## Saved 10:00\n\nhub said this\n\n## Laptop digest 10:05", text)
        self.assertIn("laptop did that\n\n## Saved 10:09\n\nhub said more\n", text)
        h = self.handoff().read_text(encoding="utf-8")
        self.assertIn("10:00 [claude] hub chat digest saved", h)
        self.assertIn("10:05 [atrium] laptop digest saved (1 line(s): Orchestra)", h)
        self.assertEqual(len(git(self.v, "log", "--format=%s").splitlines()), 5)

    def test_hub_save_cli(self):
        from atrium import __main__ as cli
        md = w(self.tmp, "digest.md", "## what we decided\n- a thing\n")
        with mock.patch("atrium.handoff.VAULT", self.v), mock.patch("builtins.print"):
            self.assertEqual(cli.main(["hub-save", str(md)]), 0)
        self.assertIn("- a thing", self.note().read_text(encoding="utf-8"))

    def test_never_writes_obsidian(self):
        self.cfg["chatlog"]["note"] = ".obsidian/{date}.md"
        self.write_cfg()
        with self.assertRaises(ValueError):
            self.run_digest()
        self.assertFalse((self.v / ".obsidian").exists())

    def test_vault_without_git_still_gets_the_notes(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        w(plain, "Dev/digest-state.json", json.dumps({"last": stamp(self.now - dt.timedelta(hours=1))}))
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.tmp)}):
            out = self.d.run(repo=self.r, vault=plain, now=self.now)
        self.assertIn("not committed", out)
        self.assertTrue((plain / "Calendar" / "Chats").is_dir())


ROADMAP_V1 = ("# Roadmap\n\n- [ ] Alpha item: first\n- [ ] Bravo item: second\n- [ ] Charlie item: third\n"
              "- [!] Delta item: waits on Chuen\n")
ROADMAP_V2 = ("# Roadmap\n\n- [x] Alpha item: first (commit abc1234)\n- [ ] Bravo item: second\n"
              "- [!] Delta item: waits on Chuen\n- [ ] Echo item: new scope\n")
ROADMAP_V3 = ROADMAP_V2.replace("- [ ] Bravo", "- [x] Bravo")


class WeeklyDigestTest(unittest.TestCase):
    """digest.weekly: one entry per project and finished week (Mon 16 - Mon 23 Nov 2026 here)."""
    START = dt.datetime(2026, 11, 16)
    END = dt.datetime(2026, 11, 23)

    def setUp(self):
        testing_git.hermetic_git(self)
        self.tmp = Path(tempfile.mkdtemp())
        self.v, self.r, self.p = self.tmp / "vault", self.tmp / "denisse", self.tmp / "proj"
        self.cfg_path = self.tmp / "atrium.json"
        self.env = mock.patch.dict(os.environ, {**GIT_ENV, "DENISSE_VAULT": str(self.v),
                                                "ATRIUM_CONFIG": str(self.cfg_path)})
        self.env.start()
        testing_git.from_template(self, self.tmp, weekly_repos)  # built once for the class, copied here
        self.v2 = git(self.p, "log", "--format=%h", "-n1", "--grep=tick Alpha").strip()[:7]
        w(self.p, ".claude-loop/loop.log", "\n".join([
            "2026-11-14 09:00:00 session 9 (opus): Old item before the week",
            "2026-11-14 10:00:00 session 9 ended rc=0; item done",
            "2026-11-17 09:00:00 loop started",
            "2026-11-17 09:00:01 session 1 (opus): Alpha item: first",
            "2026-11-17 10:00:00 session 1 ended rc=0; item done",
            "2026-11-17 10:00:01 session 2 (opus): Bravo item: second",
            "2026-11-17 11:00:00 usage limit reached; sleeping 60 min",
            "2026-11-23 00:00:00 session 3 (opus): Bravo item: second"]) + "\n")
        w(self.r, ".review/runner.log", "\n".join([
            "2026-11-18T10:00:00 PASS 2026-11-18T0900-proj-thing after 9s (attempt 1, $1.50) prompt x",
            "2026-11-18T11:00:00 PASS 2026-11-18T1000-other-work after 9s (attempt 1, $2.00) prompt x",
            "2026-11-25T11:00:00 PASS 2026-11-25T1000-proj-later after 9s (attempt 1, $2.00) prompt x"]) + "\n")
        self.cfg = copy.deepcopy(SHIPPED)
        b = self.cfg["live"]["board"]
        b["roadmaps"]["projects"] = [{"key": "p1", "name": "Proj", "roadmap": str(self.p / "ROADMAP.md"),
                                      "repo": str(self.p), "loop": "p1"}]
        b["loop"]["projects"] = [{"key": "p1", "name": "Proj", "repo": str(self.p)}]
        self.cfg["digest"]["weekly"]["projects"] = {"p1": {"orchestra_tasks": "proj-"}}
        self.now = dt.datetime(2026, 11, 25, 10, 0)
        self.write_cfg()

    def tearDown(self):
        self.env.stop()
        from atrium import handoff, chatlog, digest
        for m in (handoff, chatlog, digest):
            importlib.reload(m)

    def write_cfg(self):
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        from atrium import handoff, chatlog, digest
        importlib.reload(handoff); importlib.reload(chatlog)
        self.d = importlib.reload(digest)

    def weekly(self, **kw):
        return self.d.weekly(repo=self.r, vault=self.v, now=kw.pop("now", self.now), **kw)

    def note(self, now=None):
        d = (now or self.now).date().isoformat()
        return self.v / "Calendar" / "Chats" / d[:7] / f"{d} claude hub.md"

    def state(self):
        return json.loads((self.v / self.cfg["digest"]["weekly"]["state_file"]).read_text(encoding="utf-8"))

    def section(self, text, title):
        """The lines under one ### heading of the entry."""
        head = f"### {title}\n\n"
        self.assertIn(head, text)
        return text.split(head, 1)[1].split("\n\n", 1)[0].splitlines()

    # ------------------------------------------------------------------
    def test_entry_reports_the_week_with_evidence(self):
        out = self.weekly()
        self.assertTrue(out.startswith("weekly digest for Proj (week of 16 Nov 2026): saved"), out)
        text = self.note().read_text(encoding="utf-8")
        self.assertIn("## Weekly digest 10:00: Proj, week of 16 Nov 2026", text)
        self.assertIn("%% atrium-weekly p1 2026-11-16 %%", text)
        self.assertEqual(self.section(text, "Completed"),
                         [f"- Alpha item · work `abc1234`, ticked in `{self.v2}`"])
        self.assertEqual(self.section(text, "Added scope"), [f"- Echo item · added in `{self.v2}`"])
        self.assertEqual(self.section(text, "Dropped from the roadmap"), [f"- Charlie item · dropped in `{self.v2}`"])
        self.assertEqual(self.section(text, "Unresolved blockers"), ["- Delta item"])
        self.assertEqual(self.section(text, "Next unchecked item"), ["- Bravo item"])  # Bravo was ticked after the week
        commits = self.section(text, "Commits")
        self.assertEqual(commits[0], "- 2 commit(s)")  # the week's first second in, the one before and the end out
        self.assertIn("at the week's first second", commits[1])
        self.assertNotIn("just before the week", text)
        self.assertNotIn("at the next week's start", text)
        self.assertEqual(self.section(text, "Claude Code loop"),
                         ["- 2 session(s) on 2 item(s)", "- items done: 1", "- sleeps for the usage reset: 1"])
        orch = self.section(text, "Orchestra")
        self.assertIn("- passed: 2026-11-18T0900-proj-thing", orch)
        self.assertNotIn("other-work", text)
        self.assertNotIn("proj-later", text)
        ev = self.section(text, "Evidence")
        self.assertTrue(any(l.startswith("- roadmap: [") and (self.p / "ROADMAP.md").as_uri() in l for l in ev), ev)
        self.assertTrue(any("loop log" in l and "loop.log" in l for l in ev))
        self.assertTrue(any("runner log" in l for l in ev))
        files = git(self.v, "show", "--name-only", "--format=%s", "HEAD").split("\n")
        self.assertEqual(files[0], "Atrium: weekly digest Proj 2026-11-16")
        self.assertEqual(len([f for f in files[1:] if f]), 2)  # the chat note and the handoff note only
        self.assertIn("weekly digest for Proj (week of 16 Nov 2026) saved",
                      (self.v / "Calendar" / "Handoff-2026-11-25.md").read_text(encoding="utf-8"))
        self.assertEqual(self.state()["done"]["p1"], {"2026-11-16": "written"})

    def test_commit_links_when_the_project_has_a_commit_url(self):
        self.cfg["digest"]["weekly"]["projects"]["p1"]["commit_url"] = "https://example.invalid/c/{hash}"
        self.write_cfg()
        out = self.weekly(dry=True)
        self.assertIn("work [`abc1234`](https://example.invalid/c/abc1234)", out)

    def test_duplicate_execution_writes_one_entry(self):
        self.weekly()
        head = git(self.v, "rev-parse", "HEAD")
        out = self.weekly(now=self.now + dt.timedelta(hours=1))
        self.assertIn("nothing due", out)
        self.assertEqual(git(self.v, "rev-parse", "HEAD"), head)
        (self.v / self.cfg["digest"]["weekly"]["state_file"]).unlink()  # the state lost: the marker still holds
        out = self.weekly(now=self.now + dt.timedelta(hours=2))
        self.assertIn("already in the chat note of 2026-11-25", out)
        self.assertEqual(self.note().read_text(encoding="utf-8").count("atrium-weekly p1 2026-11-16"), 1)
        self.assertEqual(git(self.v, "rev-parse", "HEAD"), head)
        self.assertEqual(self.state()["done"]["p1"], {"2026-11-16": "written"})

    def test_a_lost_state_the_next_day_still_finds_the_entry(self):
        late = self.now.replace(hour=23, minute=50)
        self.assertIn("saved", self.weekly(now=late))
        head = git(self.v, "rev-parse", "HEAD")
        sp = self.v / self.cfg["digest"]["weekly"]["state_file"]
        for bad in (None, "{not json"):  # the state gone, then unreadable
            with self.subTest(state=bad):
                sp.unlink(missing_ok=True)
                if bad is not None:
                    sp.write_text(bad, encoding="utf-8")
                after = late + dt.timedelta(minutes=20)  # past midnight: a new day's note, the week still due
                out = self.weekly(now=after)
                self.assertIn("already in the chat note of 2026-11-25", out)
                self.assertFalse(self.note(after).exists())
                self.assertEqual(git(self.v, "rev-parse", "HEAD"), head)
                self.assertEqual(self.state()["done"]["p1"], {"2026-11-16": "written"})
        sp.unlink()
        out = self.weekly(now=dt.datetime(2026, 11, 29, 22, 0))  # the week's last due day, days later
        self.assertIn("already in the chat note of 2026-11-25", out)
        self.assertEqual(git(self.v, "rev-parse", "HEAD"), head)

    def test_the_search_reads_only_the_chat_notes_of_the_weeks_days(self):
        start = dt.datetime(2026, 11, 16)
        self.assertEqual(self.d._note_days(start, dt.datetime(2026, 11, 26, 0, 10), False),
                         [f"2026-11-{d:02d}" for d in range(26, 15, -1)])
        self.assertEqual(self.d._note_days(start, dt.datetime(2026, 11, 26, 0, 10), True), ["2026-11-26"])
        self.weekly()
        sp = self.v / self.cfg["digest"]["weekly"]["state_file"]
        sp.unlink()
        read = []
        real = self.d.chatlog.note_path
        with mock.patch.object(self.d.chatlog, "note_path", side_effect=lambda v, d: read.append(d) or real(v, d)):
            out = self.weekly(now=dt.datetime(2026, 11, 26, 9, 0))
        self.assertIn("already in the chat note of 2026-11-25", out)
        self.assertEqual(read, ["2026-11-26", "2026-11-25"])  # newest first, stopping where it is found

    def test_the_lock_is_tried_the_configured_number_of_times(self):
        c = self.cfg["digest"]["weekly"]
        c["lock_attempts"] = 1  # one try: a stale lock is removed but not taken in that run
        self.write_cfg()
        lock = (self.v / c["state_file"]).with_suffix(c["lock_suffix"])
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("123")
        old = time_now() - c["lock_stale_s"] - 5
        os.utime(lock, (old, old))
        self.assertEqual(self.weekly(), c["words"]["busy"])
        self.assertIn("saved", self.weekly())

    def test_a_second_run_at_once_leaves_and_a_dead_ones_lock_is_taken_over(self):
        c = self.cfg["digest"]["weekly"]
        lock = (self.v / c["state_file"]).with_suffix(c["lock_suffix"])
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("123")
        self.assertEqual(self.weekly(), c["words"]["busy"])
        self.assertFalse(self.note().exists())
        old = time_now() - c["lock_stale_s"] - 5
        os.utime(lock, (old, old))
        self.assertIn("saved", self.weekly())
        self.assertFalse(lock.exists())  # released after the run

    def test_idle_week_is_recorded_and_written_only_when_asked(self):
        later = dt.datetime(2026, 12, 9, 10, 0)  # due: 30 Nov - 7 Dec, nothing happened
        head = git(self.v, "rev-parse", "HEAD")
        out = self.weekly(now=later)
        self.assertIn("idle week, nothing written", out)
        self.assertEqual(git(self.v, "rev-parse", "HEAD"), head)
        self.assertEqual(self.state()["done"]["p1"], {"2026-11-30": "idle"})
        self.assertIn("nothing due", self.weekly(now=later))
        self.cfg["digest"]["weekly"]["write_idle"] = True
        self.write_cfg()
        out = self.weekly(now=later, week=dt.date(2026, 12, 2))  # that week again, on purpose
        self.assertIn("saved", out)
        text = self.note(later).read_text(encoding="utf-8")
        self.assertIn("### Idle week", text)
        self.assertEqual(self.section(text, "Unresolved blockers"), ["- Delta item"])
        self.assertIn("### Next unchecked item\n\n- Echo item", text)  # Bravo ticked in the week before
        for gone in ("### Completed", "### Commits", "### Claude Code loop", "### Orchestra"):
            self.assertNotIn(gone, text)

    def test_the_week_the_next_tick_falls_in(self):
        out = self.weekly(dry=True, week=dt.date(2026, 11, 29))
        self.assertIn("## Proj, week of 23 Nov 2026", out)
        self.assertIn("- Bravo item · ticked in", out)  # its tick at 00:00 on the 23rd is this week's
        self.assertNotIn("Alpha item ·", out)
        self.assertIn("- 1 session(s) on 1 item(s)", out)

    def test_week_boundaries(self):
        c = dict(self.cfg["digest"]["weekly"])
        ws = self.d.week_start
        self.assertEqual(ws(dt.datetime(2026, 11, 23, 0, 0), c), dt.datetime(2026, 11, 23))
        self.assertEqual(ws(dt.datetime(2026, 11, 22, 23, 59, 59), c), dt.datetime(2026, 11, 16))
        c["day_start_hour"] = 6
        self.assertEqual(ws(dt.datetime(2026, 11, 23, 5, 0), c), dt.datetime(2026, 11, 16, 6))
        self.assertEqual(ws(dt.datetime(2026, 11, 23, 6, 0), c), dt.datetime(2026, 11, 23, 6))
        c["week_start_weekday"], c["day_start_hour"] = 6, 0  # weeks from Sunday
        self.assertEqual(ws(dt.datetime(2026, 11, 25), c), dt.datetime(2026, 11, 22))
        c["catch_up_weeks"] = 3
        self.assertEqual(self.d.due_weeks(dt.datetime(2026, 11, 25), c),
                         [dt.datetime(2026, 11, 1), dt.datetime(2026, 11, 8), dt.datetime(2026, 11, 15)])

    def test_catch_up_writes_missed_weeks_oldest_first(self):
        self.cfg["digest"]["weekly"]["catch_up_weeks"] = 2
        self.write_cfg()
        out = self.weekly(now=dt.datetime(2026, 12, 2, 9, 0)).splitlines()
        self.assertIn("week of 16 Nov 2026", out[0])
        self.assertIn("week of 23 Nov 2026", out[1])
        self.assertEqual(sorted(self.state()["done"]["p1"]), ["2026-11-16", "2026-11-23"])

    def test_dry_run_writes_nothing(self):
        out = self.weekly(dry=True)
        self.assertIn(self.cfg["digest"]["weekly"]["words"]["dry_header"], out)
        self.assertIn("Alpha item", out)
        self.assertFalse(self.note().exists())
        self.assertFalse((self.v / self.cfg["digest"]["weekly"]["state_file"]).exists())

    def test_an_uncommitted_roadmap_still_tells_blockers_and_next(self):
        other = self.tmp / "other"
        other.mkdir()
        git(other, "init", "-q")
        w(other, "ROADMAP.md", ROADMAP_V1)
        self.cfg["live"]["board"]["roadmaps"]["projects"].append(
            {"key": "o", "name": "Other", "roadmap": str(other / "ROADMAP.md"), "repo": str(other)})
        self.cfg["digest"]["weekly"]["write_idle"] = True
        self.write_cfg()
        out = self.weekly(dry=True)
        part = out.split("## Other, week of", 1)[1]
        self.assertIn("roadmap history unavailable (the roadmap was never committed)", part)
        self.assertIn("### Unresolved blockers\n\n- Delta item", part)
        self.assertIn("### Next unchecked item\n\n- Alpha item", part)

    def test_one_failing_project_does_not_stop_the_others(self):
        self.cfg["live"]["board"]["roadmaps"]["projects"].insert(
            0, {"key": "bad", "name": "Bad", "roadmap": str(self.p / "ROADMAP.md"), "repo": str(self.p)})
        self.write_cfg()
        real = self.d._commit_lines
        calls = iter([RuntimeError("boom"), None])

        def flaky(*a, **k):
            exc = next(calls)
            if exc:
                raise exc
            return real(*a, **k)
        with mock.patch.object(self.d, "_commit_lines", flaky):
            out = self.weekly()
        self.assertIn("weekly digest for Bad (week of 16 Nov 2026) failed: RuntimeError: boom", out)
        self.assertIn("weekly digest for Proj (week of 16 Nov 2026): saved", out)
        self.assertNotIn("bad", self.state()["done"])  # tried again next hour
        self.assertIn("p1", self.state()["done"])

    def test_a_git_failure_is_not_an_idle_week_and_the_week_is_retried(self):
        # git really fails (exit code, through _wgit), not an injected exception; with no loop
        # and no Orchestra tasks the roadmap and commits are the week's only sources
        del self.cfg["live"]["board"]["roadmaps"]["projects"][0]["loop"]
        self.cfg["digest"]["weekly"]["projects"] = {}
        g = self.cfg["digest"]["weekly"]["git"]
        good = list(g["argv"])
        g["argv"] = [*good, "--no-such-option"]
        for write_idle in (False, True):  # not idle, so not written as idle either
            self.cfg["digest"]["weekly"]["write_idle"] = write_idle
            self.write_cfg()
            out = self.weekly()
            self.assertIn("not known to be idle", out)
            self.assertNotIn("idle week", out)
            self.assertFalse(self.note().exists())
            sp = self.v / self.cfg["digest"]["weekly"]["state_file"]
            self.assertFalse(sp.exists() and "p1" in self.state()["done"])
        self.cfg["digest"]["weekly"]["write_idle"] = False
        g["argv"] = good
        self.write_cfg()
        later = self.now + dt.timedelta(hours=1)
        out = self.weekly(now=later)  # git back: the week is found active and written
        self.assertIn("weekly digest for Proj (week of 16 Nov 2026): saved", out)
        text = self.note().read_text(encoding="utf-8")
        self.assertEqual(self.section(text, "Completed"),
                         [f"- Alpha item · work `abc1234`, ticked in `{self.v2}`"])
        self.assertEqual(self.section(text, "Commits")[0], "- 2 commit(s)")
        self.assertNotIn("Not known", text)
        self.assertEqual(self.state()["done"]["p1"], {"2026-11-16": "written"})

    def test_an_unretried_history_reason_still_counts_as_idle(self):
        other = self.tmp / "other"
        other.mkdir()
        git(other, "init", "-q")
        w(other, "ROADMAP.md", ROADMAP_V1)  # never committed: known, not a failure
        self.cfg["live"]["board"]["roadmaps"]["projects"].append(
            {"key": "o", "name": "Other", "roadmap": str(other / "ROADMAP.md"), "repo": str(other)})
        self.write_cfg()
        out = self.weekly()
        self.assertIn("weekly digest for Other (week of 16 Nov 2026): idle week, nothing written", out)
        self.assertEqual(self.state()["done"]["o"], {"2026-11-16": "idle"})

    def test_off_and_an_older_config_without_the_block(self):
        self.cfg["digest"]["weekly"]["on"] = False
        self.write_cfg()
        self.assertEqual(self.weekly(), self.cfg["digest"]["weekly"]["words"]["off"])
        del self.cfg["digest"]["weekly"]
        self.write_cfg()
        self.assertIn("off", self.weekly())
        self.assertFalse((self.v / "Calendar").exists())

    def test_the_hourly_digest_does_not_report_the_weekly_commit(self):
        self.weekly()
        out = self.d.run(repo=self.r, vault=self.v, now=self.now + dt.timedelta(minutes=5), since_hours=1, dry=True)
        self.assertNotIn("Atrium: weekly digest", out)

    def test_never_writes_obsidian(self):
        self.cfg["chatlog"]["note"] = ".obsidian/{date}.md"
        self.write_cfg()
        with self.assertRaises(ValueError):
            self.weekly()
        self.assertFalse((self.v / ".obsidian").exists())


def time_now():
    import time
    return time.time()


class InstallDigestTest(unittest.TestCase):
    def test_the_hourly_task_runs_the_digest_then_the_weekly_digests(self):
        from atrium import digest_task
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(digest_task, "game_mode", return_value=None), \
                mock.patch("atrium.handoff.VAULT", tmp), mock.patch("builtins.print"), \
                mock.patch("atrium.digest.run", side_effect=RuntimeError("hourly broke")), \
                mock.patch("atrium.digest.weekly", return_value="weekly digests: nothing due") as weekly, \
                mock.patch("atrium.results.run", return_value="results digest: nothing due") as res:
            self.assertEqual(digest_task.main(), 1)  # the hourly one failed, the weekly one still ran
        weekly.assert_called_once()
        res.assert_called_once()  # the weekly results digest (atrium/results.py) runs after them
        log = (tmp / SHIPPED["install_digest"]["log_file"]).read_text(encoding="utf-8")
        self.assertIn("hourly broke", log)
        self.assertIn(SHIPPED["install_digest"]["log_join"] + "weekly digests: nothing due", log)

    def test_prints_the_hourly_task_and_registers_only_when_asked(self):
        from atrium import install_digest as inst
        cmd = inst.command(Path("C:/repo"))
        c = SHIPPED["install_digest"]
        self.assertEqual(cmd[cmd.index("/TN") + 1], c["task_name"])
        self.assertIn("HOURLY", cmd)
        self.assertIn(str(Path("C:/repo") / c["script"]), cmd[cmd.index("/TR") + 1])
        with mock.patch("subprocess.run") as run, mock.patch("builtins.print"):
            self.assertEqual(inst.main([]), 0)
            run.assert_not_called()
            run.return_value.returncode = 0
            inst.main(["--register"])
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
