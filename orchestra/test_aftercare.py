"""Tests for aftercare.py: the vault note, the vault lock and the push's privacy check. Temp dirs only."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parents[1]))  # testing_git; appended, never shadows
import aftercare  # noqa: E402
import testing_git  # noqa: E402
import vaultlock  # noqa: E402

REPORT = """RESULT: PASS
GATE: tests -> OK
HUMAN: none
PREMISE: right
DONE:
- changed a.py
NOT DONE:
- none
ODD:
- b.py looked unused
COMMITS: abc123
"""
TASK = "# Fix the thing\nQueue: auto\nLane: codex\n\nMake a.py do X.\nKeep b.py.\n\n## Gate\n```\nx\n```\n"


def g(repo, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo,
                          check=True, capture_output=True, text=True)


class TestAftercare(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        self.tmp = Path(tempfile.mkdtemp())
        p = mock.patch.object(vaultlock, "REPO", self.tmp)  # the vault lock goes in the temp dir too
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_vault_note_appends_and_commits(self):
        v = self.tmp / "vault"
        v.mkdir()
        g(v, "init", "-q")
        # CI runners have no global git identity; vault_note's own commit needs one (3 Nov 2026:
        # every push failed "Offline regression checks" on this assert)
        g(v, "config", "user.name", "t")
        g(v, "config", "user.email", "t@t")
        for i in (1, 2):
            note = aftercare.vault_note(v, slug=f"s{i}", title="Fix the thing", result="PASS", lane="codex",
                                        seconds=600, spent="$0.00", merge="merged", pushed="pushed 1 commit(s)",
                                        task_text=TASK, report_text=REPORT, report_path="r.md")
        t = note.read_text(encoding="utf-8")
        self.assertTrue(t.startswith("---\nname: Orchestra "))
        self.assertEqual(t.count("## "), 2)
        self.assertIn("**PASS, merged, pushed 1 commit(s)** · lane codex · 10 min", t)
        self.assertIn("Asked: Make a.py do X. Keep b.py.", t)
        self.assertIn("- changed a.py", t)
        self.assertNotIn("Not done", t)  # "none" is left out
        self.assertIn("b.py looked unused", t)
        log = subprocess.run(["git", "log", "--oneline"], cwd=v, capture_output=True, text=True).stdout
        self.assertEqual(len(log.splitlines()), 2)

    def test_privacy_check(self):
        r = self.tmp / "repo"
        r.mkdir()
        g(r, "init", "-q")
        (r / "a.py").write_text("x = 1\n")
        g(r, "add", "a.py")
        g(r, "commit", "-qm", "base")
        g(r, "branch", "up")
        self.assertEqual(aftercare.privacy_problems(r, "up"), [])
        (r / ".env.example").write_text("KEY=\n")
        (r / "memory").mkdir()
        (r / "memory" / ".gitkeep").write_text("")
        g(r, "add", ".")
        g(r, "commit", "-qm", "ok")
        self.assertEqual(aftercare.privacy_problems(r, "up"), [])
        (r / "test_fixture.py").write_text('X = ["-----BEGIN RSA PRIVATE KEY-----\\nabc"]\n')
        g(r, "add", ".")
        g(r, "commit", "-qm", "fixture")
        self.assertEqual(aftercare.privacy_problems(r, "up"), [])  # a bare PEM header isn't a key
        (r / "Atlas").mkdir()
        (r / "Atlas" / "Settled.md").write_text("private\n")
        (r / "b.py").write_text("K = 'sk-" + "a" * 30 + "'\n")
        g(r, "add", ".")
        g(r, "commit", "-qm", "bad")
        p = " ".join(aftercare.privacy_problems(r, "up"))
        self.assertIn("Atlas/Settled.md", p)
        self.assertIn("key or token", p)


class SecretTextTest(unittest.TestCase):
    def test_a_word_that_merely_contains_sk_dash_is_not_a_key(self):
        for text in ("wt/2026-11-09T1357-one-task-battery-override-on-request/atrium",
                     "see docs/risk-register-for-the-autumn-term-2026.md",
                     "+# the desk-lamp-and-monitor-arm-shopping-list note"):
            with self.subTest(text=text):
                self.assertIsNone(aftercare.SECRET_TEXT.search(text))

    def test_a_key_is_still_a_key_wherever_it_starts(self):
        key = "sk-" + "a1B2" * 8
        for text in (key, f"api_key={key}", f'K = "{key}"', f"+token: {key}", f"({key})", f"x_{key}"):
            with self.subTest(text=text):
                self.assertIsNotNone(aftercare.SECRET_TEXT.search(text))


HOT = ("---\r\nname: hot\r\n---\r\n# hot\r\n\r\n## Now\r\n- Chuen's line — é\r\n\r\n"
       "## Waiting on Chuen\r\n- Night review wrote this.\r\n- And this.\r\n\r\n## Open hazards\r\n- careful\r\n")


class TestWaitingList(unittest.TestCase):
    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        self.tmp = Path(tempfile.mkdtemp())
        p = mock.patch.object(vaultlock, "REPO", self.tmp)  # the vault lock goes in the temp dir too
        p.start()
        self.addCleanup(p.stop)
        self.v = self.tmp / "vault"
        self.v.mkdir()
        g(self.v, "init", "-q")
        g(self.v, "config", "user.name", "t")
        g(self.v, "config", "user.email", "t@t")
        (self.v / "hot.md").write_bytes(HOT.encode("utf-8"))
        g(self.v, "add", "hot.md")
        g(self.v, "commit", "-qm", "base")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def commits(self):
        return subprocess.run(["git", "log", "--format=%s"], cwd=self.v, capture_output=True,
                              text=True).stdout.splitlines()

    def outside(self, raw: bytes) -> bytes:
        a = raw.index(aftercare.WAIT_OPEN.encode())
        b = raw.index(aftercare.WAIT_CLOSE.encode()) + len(aftercare.WAIT_CLOSE)
        return raw[:a] + raw[b:]

    def test_created_updated_emptied_and_surroundings_untouched(self):
        self.assertTrue(aftercare.update_waiting(self.v, ["- one"]))
        raw = (self.v / "hot.md").read_bytes()
        self.assertIn(b"## Waiting on Chuen\r\n<!-- orchestra:waiting -->\r\n- one\r\n"
                      b"<!-- /orchestra:waiting -->\r\n- Night review wrote this.\r\n", raw)
        # everything outside the block, minus the one inserted line break, is the original
        self.assertEqual(self.outside(raw).replace(b"Chuen\r\n\r\n", b"Chuen\r\n", 1), HOT.encode("utf-8"))
        first_outside = self.outside(raw)
        self.assertEqual(self.commits()[0], "Orchestra: waiting list")

        # Chuen edits elsewhere; an update changes only the block
        (self.v / "hot.md").write_bytes(raw.replace(b"- careful\r\n", b"- careful\r\n- new by hand\r\n"))
        self.assertTrue(aftercare.update_waiting(self.v, ["- two", "- three"]))
        raw2 = (self.v / "hot.md").read_bytes()
        self.assertIn(b"<!-- orchestra:waiting -->\r\n- two\r\n- three\r\n<!-- /orchestra:waiting -->", raw2)
        self.assertNotIn(b"- one\r\n", raw2)
        self.assertEqual(self.outside(raw2), first_outside.replace(b"- careful\r\n", b"- careful\r\n- new by hand\r\n"))
        self.assertEqual(raw2.count(aftercare.WAIT_OPEN.encode()), 1)

        n = len(self.commits())
        self.assertFalse(aftercare.update_waiting(self.v, ["- two", "- three"]))  # unchanged: no commit
        self.assertEqual(len(self.commits()), n)

        self.assertTrue(aftercare.update_waiting(self.v, []))  # emptied
        raw3 = (self.v / "hot.md").read_bytes()
        self.assertIn(b"<!-- orchestra:waiting -->\r\n<!-- /orchestra:waiting -->", raw3)
        self.assertEqual(self.outside(raw3), self.outside(raw2))
        self.assertEqual(len(self.commits()), n + 1)
        changed = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=self.v,
                                 capture_output=True, text=True).stdout.split()
        self.assertEqual(changed, ["hot.md"])

    def test_only_hot_md_is_committed(self):
        (self.v / "other.md").write_text("Chuen's uncommitted note\n")
        g(self.v, "add", "other.md")  # staged by someone else: must stay staged, not committed
        aftercare.update_waiting(self.v, ["- x"])
        changed = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=self.v,
                                 capture_output=True, text=True).stdout.split()
        self.assertEqual(changed, ["hot.md"])
        staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=self.v,
                                capture_output=True, text=True).stdout.split()
        self.assertEqual(staged, ["other.md"])

    def test_no_heading_and_no_file(self):
        self.assertEqual(aftercare._render_hot("# hot\n- a", ["- x"]),
                         "# hot\n- a\n\n## Waiting on Chuen\n<!-- orchestra:waiting -->\n- x\n<!-- /orchestra:waiting -->\n")
        self.assertEqual(aftercare._render_hot("", []),
                         "## Waiting on Chuen\n<!-- orchestra:waiting -->\n<!-- /orchestra:waiting -->\n")

    def test_waiting_lines(self):
        import datetime as dt
        q, p = self.tmp / "queue", self.tmp / "parked"
        q.mkdir()
        p.mkdir()
        (q / "d1.md").write_text("# Draft one\nQueue: draft\nLane: claude\n", encoding="utf-8")
        (q / "a1.md").write_text("# Auto one\nQueue: auto\n", encoding="utf-8")
        (p / "k1.md").write_text("# Parked one\nQueue: auto\n", encoding="utf-8")
        (p / "k1.why.txt").write_text("2026-11-02T23:40:00 waiting on Chuen: sign in?\nTo run it again: ...\n",
                                      encoding="utf-8")
        state = {"tasks": {"m1": {"merge": "merge conflict; merge by hand"}, "m2": {"merge": "merged"}},
                 "lanes": {"claude": {"limited_until": "2026-11-03T00:20:00"},
                           "codex": {"limited_until": "2026-11-02T10:00:00"}}}
        out = aftercare.waiting_lines(queue_dir=q, parked_dir=p, state=state, now=dt.datetime(2026, 11, 2, 23, 50))
        self.assertEqual(len(out), 4, out)
        self.assertIn("Draft one", out[0])
        self.assertIn("`Queue: draft` → `Queue: auto`", out[0])
        self.assertIn(str(q / "d1.md"), out[0])
        self.assertIn("Parked one", out[1])
        self.assertIn("waiting on Chuen: sign in?", out[1])
        self.assertNotIn("To run it again", out[1])
        self.assertIn("`review/m1` — merge conflict; merge by hand", out[2])
        self.assertEqual(out[3], "- Lane claude limited until 2026-11-03 00:20")
        self.assertEqual(aftercare.waiting_lines(queue_dir=self.tmp / "nope", parked_dir=self.tmp / "nope",
                                                 state={}, now=dt.datetime(2026, 11, 2)), [])


class LockedVault(unittest.TestCase):
    """A temp vault and a temp lock dir: no test here touches the repo's own .review/."""
    WAIT = 5.0

    def setUp(self):
        testing_git.hermetic_git(self)
        self.tmp = Path(tempfile.mkdtemp())
        self.v = self.tmp / "vault"
        self.v.mkdir()
        (self.tmp / ".review").mkdir()
        cfg = {"vault_lock_name": "vault.lock", "vault_lock_wait_s": self.WAIT,
               "vault_lock_stale_s": 300, "vault_lock_poll_s": 0.02}
        for p in (mock.patch.object(vaultlock, "REPO", self.tmp),
                  mock.patch.object(vaultlock, "settings", lambda: dict(cfg))):
            p.start()
            self.addCleanup(p.stop)
        self.lock = self.tmp / ".review" / "vault.lock"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def dead_pid(self) -> int:
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        return p.pid

    def held_by(self, pid: int) -> None:
        self.lock.write_text(json.dumps({"pid": pid, "since": time.time()}), encoding="utf-8")


class TestVaultLock(LockedVault):
    def test_config_has_the_lock_keys_in_both_files(self):
        for name in ("config.json", "config_defaults.json"):
            data = json.loads((Path(aftercare.__file__).parent / name).read_text(encoding="utf-8"))
            for k in vaultlock.KEYS:
                self.assertIn(k, data, f"{k} missing from {name}")

    def test_aftercare_imports_without_runner(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import aftercare; "
                "sys.exit(1 if 'runner' in sys.modules else 0)")
        r = subprocess.run([sys.executable, "-c", code, str(Path(aftercare.__file__).parent)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_parallel_writers_lose_no_section(self):
        n = 8
        start = threading.Barrier(n)
        errors = []

        def one(i):
            try:
                start.wait()
                if i % 2:
                    aftercare.exam_note(self.v, f"exam line {i}")
                else:
                    aftercare.vault_note(self.v, slug=f"s{i}", title=f"Task {i}", result="PASS", lane="claude",
                                         seconds=60, spent="$0", report_text=REPORT)
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)
        threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        text = next((self.v / "Calendar" / "Orchestra").glob("*.md")).read_text(encoding="utf-8")
        self.assertEqual(text.count("\n## "), n, text)
        for i in range(n):
            self.assertIn(f"exam line {i}" if i % 2 else f"Task {i}", text)
        self.assertEqual(text.count("---\nname: Orchestra"), 1)
        self.assertFalse(self.lock.exists())

    def test_day_note_is_appended_and_updated_line_fixed_only_when_wrong(self):
        note = aftercare.exam_note(self.v, "first")
        before = note.read_bytes()
        aftercare.exam_note(self.v, "second")
        after = note.read_bytes()
        self.assertTrue(after.startswith(before))  # appended: nothing before it was rewritten
        self.assertIn(b"- second", after[len(before):])
        day = note.stem
        note.write_bytes(after.replace(f"updated: {day}".encode(), b"updated: 2000-01-01"))
        aftercare.exam_note(self.v, "third")
        self.assertIn(f"updated: {day}".encode(), note.read_bytes())
        self.assertNotIn(b"2000-01-01", note.read_bytes())

    def test_day_note_keeps_its_line_ends(self):
        note = aftercare.exam_note(self.v, "first")
        crlf = note.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        note.write_bytes(crlf)
        aftercare.exam_note(self.v, "second")
        raw = note.read_bytes()
        self.assertTrue(raw.startswith(crlf))
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))

    def test_hot_changed_between_read_and_write_is_left_alone(self):
        hot = self.v / "hot.md"
        hot.write_bytes(HOT.encode("utf-8"))
        his = HOT.replace("- careful\r\n", "- careful\r\n- saved in Obsidian just now\r\n").encode("utf-8")
        real = aftercare._render_hot

        def chuen_saves_meanwhile(text, lines):
            hot.write_bytes(his)  # Chuen's save lands after the tick read hot.md
            return real(text, lines)
        with mock.patch.object(aftercare, "_render_hot", chuen_saves_meanwhile):
            self.assertFalse(aftercare.update_waiting(self.v, ["- one"]))
        self.assertEqual(hot.read_bytes(), his)
        self.assertFalse(self.lock.exists())
        # the next tick sees his text and puts the block in around it
        self.assertTrue(aftercare.update_waiting(self.v, ["- one"]))
        raw = hot.read_bytes()
        self.assertIn(b"- saved in Obsidian just now\r\n", raw)
        self.assertIn(b"<!-- orchestra:waiting -->\r\n- one\r\n<!-- /orchestra:waiting -->", raw)

    def test_unchanged_hot_is_updated_crlf_kept_no_temp_left(self):
        hot = self.v / "hot.md"
        hot.write_bytes(HOT.encode("utf-8"))
        self.assertTrue(aftercare.update_waiting(self.v, ["- one", "- two"]))
        raw = hot.read_bytes()
        self.assertIn(b"<!-- orchestra:waiting -->\r\n- one\r\n- two\r\n<!-- /orchestra:waiting -->\r\n", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))  # every line end still CRLF
        self.assertIn("- Chuen's line — é\r\n".encode("utf-8"), raw)
        self.assertEqual(sorted(p.name for p in self.v.iterdir()), ["hot.md"])

    def test_stale_lock_from_dead_pid_is_taken_over(self):
        (self.v / "hot.md").write_bytes(HOT.encode("utf-8"))
        self.held_by(self.dead_pid())
        t0 = time.monotonic()
        self.assertTrue(aftercare.update_waiting(self.v, ["- x"]))
        self.assertLess(time.monotonic() - t0, self.WAIT)
        self.assertFalse(self.lock.exists())
        self.held_by(self.dead_pid())
        aftercare.exam_note(self.v, "after a dead holder")
        self.assertFalse(self.lock.exists())

    def test_live_holder_is_waited_for_then_given_up(self):
        hot = self.v / "hot.md"
        hot.write_bytes(HOT.encode("utf-8"))
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.held_by(holder.pid)
            with mock.patch.object(vaultlock, "settings",
                                   lambda: {"vault_lock_name": "vault.lock", "vault_lock_wait_s": 0.3,
                                            "vault_lock_stale_s": 300, "vault_lock_poll_s": 0.02}):
                self.assertFalse(aftercare.update_waiting(self.v, ["- x"]))
                self.assertEqual(hot.read_bytes(), HOT.encode("utf-8"))
                self.assertTrue(self.lock.exists())  # someone else's lock is never removed
                import state_now
                self.assertFalse(state_now.write_vault(self.v, "## STATE NOW\n"))
                self.assertFalse((self.v / state_now.R.C["vault_state_note"]).exists())
        finally:
            holder.kill()
            holder.wait()

    def test_old_lock_is_stale_even_with_a_live_pid(self):
        (self.v / "hot.md").write_bytes(HOT.encode("utf-8"))
        self.held_by(os.getppid() or 1)
        old = time.time() - 10_000
        os.utime(self.lock, (old, old))
        self.assertTrue(aftercare.update_waiting(self.v, ["- x"]))

    def test_state_now_write_vault(self):
        import state_now
        target = self.v / state_now.R.C["vault_state_note"]  # off the vault root since the 15 Nov tidy
        self.assertTrue(state_now.write_vault(self.v, "---\nname: STATE NOW\n---\n\n## STATE NOW\n- a\n"))
        target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertTrue(state_now.write_vault(self.v, "---\nname: STATE NOW\n---\n\n## STATE NOW\n- b\n"))
        raw = target.read_bytes()
        self.assertIn(b"- b\r\n", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
        self.assertFalse(state_now.write_vault(self.v, "---\nname: STATE NOW\n---\n\n## STATE NOW\n- b\n"))

        def meanwhile(old):
            target.write_bytes(b"someone else's\r\n")
            return "new\n"
        with vaultlock.VaultLock():
            self.assertFalse(vaultlock.replace_if_unchanged(target, meanwhile))
        self.assertEqual(target.read_bytes(), b"someone else's\r\n")
        self.assertEqual([p for p in self.v.rglob("*") if p.is_file()], [target])


class TestParallelState(unittest.TestCase):
    def test_two_lanes_merge_their_changes(self):
        import runner
        base = {"tasks": {"a": {"attempts": 0}}, "done": {}, "durations": {"light": [5], "heavy": []},
                "days": {"d": {"work_s": 100, "cost_usd": 1.0}}}
        other = {"tasks": {"a": {"attempts": 0}, "b": {"attempts": 1}}, "done": {"hb": "t"},
                 "durations": {"light": [5, 7], "heavy": []}, "days": {"d": {"work_s": 160, "cost_usd": 1.5}}}
        mine = {"tasks": {"a": {"attempts": 1}}, "done": {"ha": "t"},
                "durations": {"light": [5], "heavy": [900]}, "days": {"d": {"work_s": 400, "cost_usd": 3.0}}}
        out = runner._merge_into(other, mine, base)
        self.assertEqual(out["tasks"], {"a": {"attempts": 1}, "b": {"attempts": 1}})
        self.assertEqual(out["done"], {"hb": "t", "ha": "t"})
        self.assertEqual(out["durations"], {"light": [5, 7], "heavy": [900]})
        self.assertEqual(out["days"]["d"], {"work_s": 460, "cost_usd": 3.5})


class FakeGh:
    """Stands in for aftercare._gh: records calls, and plays GitHub on a bare 'origin' for pr merge."""
    def __init__(self, bare, fail=()):
        self.bare, self.fail, self.calls = bare, set(fail), []

    def __call__(self, repo, gh, *a, timeout=180):
        self.calls.append(a)
        key = " ".join(a[:2]) if a[0] == "pr" else a[0]
        cp = lambda rc=0, out="", err="": subprocess.CompletedProcess([gh, *a], rc, out, err)  # noqa: E731
        if key in self.fail:
            return cp(1, "", f"{key} boom")
        if key == "pr create":
            return cp(0, "https://github.com/x/y/pull/7\n")
        if key == "pr merge":
            head = a[a.index("--head") + 1] if "--head" in a else self.head
            scratch = Path(tempfile.mkdtemp())
            try:
                g(scratch, "clone", "-q", str(self.bare), "c")
                c = scratch / "c"
                g(c, "merge", "--no-ff", "-q", "-m", "Merge PR 7", f"origin/{self.head}")
                g(c, "push", "-q", "origin", "HEAD")
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
            return cp()
        if key == "pr view":
            return cp(0, "OPEN\n")
        return cp()


class TestPullRequestMode(unittest.TestCase):
    TASK = {"slug": "fix-it", "title": "Fix it", "gate": "pass: ok", "report": ".review/reports/fix-it.md"}

    def setUp(self):
        testing_git.hermetic_git(self)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bare = self.tmp / "bare.git"
        g(self.tmp, "init", "-q", "--bare", "-b", "master", str(self.bare))
        self.repo = self.tmp / "repo"
        g(self.tmp, "clone", "-q", str(self.bare), "repo")
        g(self.repo, "checkout", "-q", "-b", "master")
        (self.repo / "a.py").write_text("x = 1\n")
        g(self.repo, "add", "a.py")
        g(self.repo, "commit", "-qm", "base")
        g(self.repo, "push", "-q", "origin", "master")
        (self.repo / "b.py").write_text("y = 2\n")
        g(self.repo, "add", "b.py")
        g(self.repo, "commit", "-qm", "work\n\nCo-Authored-By: Someone <s@x>")
        self.cfg = {"push_mode": "pr", "default_branch": "master", "pr_merge_method": "merge",
                    "pr_branch_prefix": "orchestra/", "pr_title_format": "{title} [{slug}]",
                    "pr_body_format": "{gate} | {report}", "pr_delete_branch": True,
                    "pr_remote_hosts": ["bare.git"]}
        self.gh = FakeGh(self.bare)
        self.gh.head = "orchestra/fix-it"
        for p in (mock.patch.object(aftercare, "_gh", self.gh),
                  mock.patch.object(aftercare.shutil, "which", lambda c: c)):
            p.start()
            self.addCleanup(p.stop)

    def remote_master(self):
        return g(self.bare, "rev-parse", "master").stdout.strip()

    def local_master(self):
        return g(self.repo, "rev-parse", "master").stdout.strip()

    def test_creates_then_merges_with_the_configured_method_and_follows(self):
        info = {}
        out = aftercare.push(self.repo, self.cfg, self.TASK, info)
        kinds = [c[:2] for c in self.gh.calls]
        self.assertLess(kinds.index(("pr", "create")), kinds.index(("pr", "merge")))
        create = next(c for c in self.gh.calls if c[:2] == ("pr", "create"))
        self.assertIn("Fix it [fix-it]", create)
        self.assertIn("pass: ok | .review/reports/fix-it.md", create)
        self.assertEqual(create[create.index("--head") + 1], "orchestra/fix-it")
        merge = next(c for c in self.gh.calls if c[:2] == ("pr", "merge"))
        self.assertIn("--merge", merge)
        self.assertIn("--delete-branch", merge)
        self.assertIn("PR #7 merged", out)
        self.assertEqual(info, {"pr_url": "https://github.com/x/y/pull/7", "pr_number": 7})
        self.assertEqual(self.local_master(), self.remote_master())  # fast-forwarded, not diverged
        self.assertIn("Co-Authored-By: Someone", g(self.repo, "log", "-3", "--format=%B").stdout)

    def test_squash_method_is_passed_through_and_local_follows(self):
        self.cfg["pr_merge_method"] = "squash"
        aftercare.push(self.repo, self.cfg, self.TASK)
        merge = next(c for c in self.gh.calls if c[:2] == ("pr", "merge"))
        self.assertIn("--squash", merge)
        self.assertNotIn("--merge", merge)

    def test_gh_failure_falls_back_to_one_direct_push(self):
        for failing in ("pr create", "pr merge"):
            with self.subTest(failing=failing):
                self.setUp()
                self.gh.fail = {failing}
                with mock.patch.object(aftercare, "_git", wraps=aftercare._git) as spy:
                    out = aftercare.push(self.repo, self.cfg, self.TASK)
                direct = [c for c in spy.call_args_list if c.args[1:] == ("push", "origin", "HEAD:master")]
                self.assertEqual(len(direct), 1)
                self.assertIn("PR route skipped", out)
                self.assertIn("pushed 1 commit(s)", out)
                self.assertEqual(self.local_master(), self.remote_master())
                branches = g(self.bare, "branch", "--list").stdout
                self.assertNotIn("orchestra/fix-it", branches)  # the PR branch is not left behind

    def test_missing_gh_signed_out_and_non_github_remote_fall_back(self):
        with mock.patch.object(aftercare.shutil, "which", lambda c: None):
            self.assertIn("is not installed", aftercare.push(self.repo, self.cfg, self.TASK))
        self.assertEqual(self.local_master(), self.remote_master())
        self.setUp()
        self.gh.fail = {"auth"}
        self.assertIn("not signed in", aftercare.push(self.repo, self.cfg, self.TASK))
        self.setUp()
        self.cfg["pr_remote_hosts"] = ["github.com"]
        out = aftercare.push(self.repo, self.cfg, self.TASK)
        self.assertIn("is not on github.com", out)
        self.assertEqual(self.local_master(), self.remote_master())
        self.assertFalse(any(c[:2] == ("pr", "create") for c in self.gh.calls))

    def test_direct_mode_never_calls_gh(self):
        self.cfg["push_mode"] = "direct"
        self.assertIn("pushed 1 commit(s)", aftercare.push(self.repo, self.cfg, self.TASK))
        self.assertEqual(self.gh.calls, [])

    def test_private_path_blocks_before_any_push_or_gh_call(self):
        (self.repo / "Atlas").mkdir()
        (self.repo / "Atlas" / "N.md").write_text("private\n")
        g(self.repo, "add", "Atlas/N.md")
        g(self.repo, "commit", "-qm", "oops")
        before = self.remote_master()
        out = aftercare.push(self.repo, self.cfg, self.TASK)
        self.assertIn("not pushed", out)
        self.assertIn("Atlas/N.md", out)
        self.assertEqual(self.gh.calls, [])
        self.assertEqual(self.remote_master(), before)
        self.assertNotIn("orchestra/fix-it", g(self.bare, "branch", "--list").stdout)

    def test_shipped_config_has_the_pr_keys_in_both_files(self):
        here = Path(__file__).resolve().parent
        for name in ("config.json", "config_defaults.json"):
            c = json.loads((here / name).read_text(encoding="utf-8"))
            for k in ("push_mode", "pr_merge_method", "pr_branch_prefix", "pr_title_format",
                      "pr_body_format", "pr_delete_branch"):
                self.assertIn(k, c, f"{k} missing from {name}")
        self.assertEqual(json.loads((here / "config.json").read_text(encoding="utf-8"))["pr_merge_method"], "merge")


# The 2026-12-13T2154 remove-53-unnecessary-worktrees report as it was written (trimmed): the step
# left for Chuen sits in prose, so nothing can be read out of it.
WORKTREES_AS_WRITTEN = """RESULT: PARTIAL
GATE: .venv\\Scripts\\python.exe scripts\\run_checks.py --fast -> exit 0; does not cover: worktree state.
HUMAN: none
PREMISE: wrong in part: 55 worktrees (not 53) are merged and clean.
DONE:
- Wrote the full list to `.review/removal-candidates.txt`.
NOT DONE:
- Nothing was removed. The Orchestra guard hook denied the worktree-remove command ("the runner manages worktrees"). I did not retry or route around it.
- To finish, run `git worktree remove <path>` for each `OK` line, from the main checkout or any worktree.
ODD:
- refused: this ODD line is not a NOT DONE item and is never read
COMMITS: none
"""
# The same report under the review_prompt.md contract: one marked NOT DONE line per refused step.
WORKTREES_MARKED = """RESULT: PARTIAL
GATE: .venv\\Scripts\\python.exe scripts\\run_checks.py --fast -> exit 0; does not cover: worktree state.
HUMAN: none
PREMISE: wrong in part: 55 worktrees (not 53) are merged and clean.
DONE:
- Wrote the full list to `.review/removal-candidates.txt`.
NOT DONE:
- refused: `git worktree remove C:\\wt\\2026-12-01T0100-a`
- refused: git worktree remove C:\\wt\\2026-12-01T0200-b
  (the guard hook: "the runner manages worktrees")
- Refused: `git worktree remove C:\\wt\\2026-12-01T0300-c`
ODD:
- none
COMMITS: none
"""
MARK = "refused:"


class TestGuardFollowups(unittest.TestCase):
    def test_free_text_report_yields_nothing_and_is_not_relabelled(self):
        self.assertEqual(aftercare.refused_followups(WORKTREES_AS_WRITTEN, MARK), [])
        self.assertIsNone(aftercare.guard_blocked(WORKTREES_AS_WRITTEN, MARK))

    def test_marked_worktree_remove_lines_come_out_as_a_list(self):
        self.assertEqual(aftercare.refused_followups(WORKTREES_MARKED, MARK), [
            "git worktree remove C:\\wt\\2026-12-01T0100-a",
            "git worktree remove C:\\wt\\2026-12-01T0200-b",
            "git worktree remove C:\\wt\\2026-12-01T0300-c"])

    def test_guard_only_partial_is_blocked_with_the_exact_manual_command(self):
        report = ("RESULT: PARTIAL\nGATE: run_checks --fast -> exit 0\nHUMAN: none\nPREMISE: right\n"
                  "DONE:\n- fixed it and committed 1a2b3c4\n"
                  "NOT DONE:\n- refused: `git push origin HEAD:master`\nODD:\n- none\nCOMMITS: 1a2b3c4\n")
        got = aftercare.guard_blocked(report, MARK)
        self.assertEqual(got["result"], "BLOCKED")
        self.assertEqual(got["commands"], ["git push origin HEAD:master"])
        self.assertIn("`git push origin HEAD:master`", got["message"])
        self.assertTrue(got["message"].startswith("BLOCKED"))
        self.assertIn("ran none", got["message"])  # printed for Chuen, never run
        self.assertEqual(aftercare.guard_blocked(WORKTREES_MARKED, MARK)["result"], "BLOCKED")

    def test_real_unfinished_work_or_a_fail_is_never_blocked(self):
        mixed = WORKTREES_MARKED.replace("ODD:\n", "- the tests for b.py are not written\nODD:\n")
        self.assertIsNone(aftercare.guard_blocked(mixed, MARK))
        self.assertEqual(len(aftercare.refused_followups(mixed, MARK)), 3)  # still listed
        self.assertIsNone(aftercare.guard_blocked(WORKTREES_MARKED.replace("RESULT: PARTIAL", "RESULT: FAIL"), MARK))
        self.assertIsNone(aftercare.guard_blocked(WORKTREES_MARKED.replace("RESULT: PARTIAL", "RESULT: PASS"), MARK))
        empty = "RESULT: PARTIAL\nHUMAN: none\nNOT DONE:\n- none\nCOMMITS: none\n"
        self.assertIsNone(aftercare.guard_blocked(empty, MARK))
        self.assertIsNone(aftercare.guard_blocked(WORKTREES_MARKED, ""), "an empty mark switches it off")

    def test_a_key_in_a_refused_line_is_withheld(self):
        key = "ghp_" + "A" * 36
        got = aftercare.refused_followups(f"RESULT: PARTIAL\nNOT DONE:\n- refused: gh auth login --with-token {key}\n", MARK)
        self.assertEqual(len(got), 1)
        self.assertNotIn(key, got[0])

    def test_followups_file_keeps_one_entry_per_task_and_drops_it_when_none_are_left(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sub" / "followups.json"
            self.assertEqual(aftercare.read_followups(path), {})
            aftercare.write_followups(path, "t1", ["git push origin HEAD:master"], "2026-12-19T08:00", True)
            aftercare.write_followups(path, "t2", ["git worktree remove x"], "2026-12-19T08:05", False)
            data = aftercare.read_followups(path)
            self.assertEqual(data["t1"], {"when": "2026-12-19T08:00", "blocked": True,
                                          "commands": ["git push origin HEAD:master"]})
            self.assertEqual(sorted(data), ["t1", "t2"])
            aftercare.write_followups(path, "t1", [], "2026-12-19T09:00", False)  # a later clean run
            self.assertEqual(sorted(aftercare.read_followups(path)), ["t2"])
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(aftercare.read_followups(path), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
