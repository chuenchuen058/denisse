"""Tests for vaultlock.py: the lock, stale/dead-owner takeover, atomic writes and
replace_if_unchanged. Temp dirs only; the real vault and .review/ are never touched."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vaultlock  # noqa: E402
from vaultlock import VaultLock, pid_alive, replace_if_unchanged, write_atomic  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.lock_path = self.dir / "test.lock"

    def lock(self, **kw):
        kw.setdefault("wait", 0.3)
        kw.setdefault("stale", 300)
        kw.setdefault("poll", 0.01)
        return VaultLock(self.lock_path, **kw)


class LockTests(Base):
    def test_creates_and_releases(self):
        with self.lock():
            self.assertTrue(self.lock_path.exists())
            self.assertEqual(json.loads(self.lock_path.read_text())["pid"], os.getpid())
        self.assertFalse(self.lock_path.exists())

    def test_second_lock_blocked_while_held(self):
        with self.lock():
            with self.assertRaises(TimeoutError):
                with self.lock(wait=0.1):
                    self.fail("second lock should not be acquired")
            self.assertTrue(self.lock_path.exists())  # the failed waiter did not steal it
        with self.lock():  # free again afterwards
            pass

    def test_released_after_exception(self):
        with self.assertRaises(ValueError):
            with self.lock():
                raise ValueError("boom")
        self.assertFalse(self.lock_path.exists())

    def test_dead_pid_lock_taken_over(self):
        self.lock_path.write_text(json.dumps({"pid": 99999999, "since": time.time()}))
        with mock.patch.object(vaultlock, "pid_alive", return_value=False):
            with self.lock() as lk:
                self.assertTrue(lk.mine)
                self.assertEqual(json.loads(self.lock_path.read_text())["pid"], os.getpid())

    def test_stale_lock_taken_over_even_if_owner_alive(self):
        self.lock_path.write_text(json.dumps({"pid": os.getpid(), "since": 0}))
        old = time.time() - 1000
        os.utime(self.lock_path, (old, old))
        with self.lock(stale=10) as lk:
            self.assertTrue(lk.mine)

    def test_unparseable_fresh_lock_is_respected(self):
        self.lock_path.write_text("not json")
        with self.assertRaises(TimeoutError):
            with self.lock(wait=0.1):
                pass
        self.assertTrue(self.lock_path.exists())

    def test_exit_without_acquire_leaves_foreign_lock(self):
        self.lock_path.write_text(json.dumps({"pid": os.getpid()}))
        lk = self.lock()
        lk.__exit__(None, None, None)  # never entered: must not delete someone else's lock
        self.assertTrue(self.lock_path.exists())

    def test_creates_parent_dir(self):
        p = self.dir / "sub" / "dir" / "x.lock"
        with VaultLock(p, wait=0.1, stale=300, poll=0.01):
            self.assertTrue(p.exists())

    def test_defaults_come_from_settings(self):
        cfg = {"vault_lock_name": "n.lock", "vault_lock_wait_s": 7,
               "vault_lock_stale_s": 8, "vault_lock_poll_s": 0.5}
        with mock.patch.object(vaultlock, "settings", return_value=cfg), \
                mock.patch.object(vaultlock, "REPO", self.dir):
            lk = VaultLock()
        self.assertEqual((lk.wait, lk.stale, lk.poll), (7, 8, 0.5))
        self.assertEqual(lk.path, self.dir / ".review" / "n.lock")


class SettingsTests(unittest.TestCase):
    def test_real_settings_have_all_keys(self):
        cfg = vaultlock.settings()
        for k in vaultlock.KEYS:
            self.assertIn(k, cfg)


class PidAliveTests(unittest.TestCase):
    def test_own_pid_alive(self):
        self.assertTrue(pid_alive(os.getpid()))

    def test_nonexistent_pid_dead(self):
        self.assertFalse(pid_alive(2 ** 22 + 12345))

    def test_bad_values_dead(self):
        for bad in (None, "abc", 0, -5):
            self.assertFalse(pid_alive(bad), bad)


class WriteAtomicTests(Base):
    def test_writes_bytes_and_replaces(self):
        p = self.dir / "n.md"
        p.write_bytes(b"old")
        write_atomic(p, b"new")
        self.assertEqual(p.read_bytes(), b"new")
        self.assertEqual([x.name for x in self.dir.iterdir()], ["n.md"])

    def test_failure_leaves_original_and_no_temp(self):
        p = self.dir / "n.md"
        p.write_bytes(b"old")
        with mock.patch.object(vaultlock.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                write_atomic(p, b"new")
        self.assertEqual(p.read_bytes(), b"old")
        self.assertEqual([x.name for x in self.dir.iterdir()], ["n.md"])


class RetryTests(unittest.TestCase):
    def test_gives_up_after_tries(self):
        calls = []

        def fn():
            calls.append(1)
            raise PermissionError("in use")
        with mock.patch.object(vaultlock.time, "sleep"):
            with self.assertRaises(PermissionError):
                vaultlock._retry(fn, tries=4, pause=0)
        self.assertEqual(len(calls), 4)

    def test_succeeds_after_transient_failure(self):
        calls = []

        def fn():
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")
            return "ok"
        with mock.patch.object(vaultlock.time, "sleep"):
            self.assertEqual(vaultlock._retry(fn, tries=5, pause=0), "ok")
        self.assertEqual(len(calls), 3)


class ReplaceIfUnchangedTests(Base):
    def test_unchanged_writes_and_returns_true(self):
        p = self.dir / "n.md"
        p.write_text("a", encoding="utf-8")
        self.assertTrue(replace_if_unchanged(p, lambda t: t + "b"))
        self.assertEqual(p.read_text(encoding="utf-8"), "ab")

    def test_missing_file_is_created_from_empty(self):
        p = self.dir / "new.md"
        seen = []
        self.assertTrue(replace_if_unchanged(p, lambda t: (seen.append(t), "hi")[1]))
        self.assertEqual(seen, [""])
        self.assertEqual(p.read_text(encoding="utf-8"), "hi")

    def test_no_change_returns_false_without_writing(self):
        p = self.dir / "n.md"
        p.write_text("same", encoding="utf-8")
        with mock.patch.object(vaultlock, "write_atomic") as w:
            self.assertFalse(replace_if_unchanged(p, lambda t: t))
        w.assert_not_called()

    def test_changed_between_snapshot_and_write_returns_false(self):
        p = self.dir / "n.md"
        p.write_text("orig", encoding="utf-8")

        def render(old):  # Chuen saves in Obsidian while the tick is rendering
            p.write_text("edited by chuen", encoding="utf-8")
            return old + " tick"
        self.assertFalse(replace_if_unchanged(p, render))
        self.assertEqual(p.read_text(encoding="utf-8"), "edited by chuen")

    def test_file_appearing_during_render_returns_false(self):
        p = self.dir / "n.md"

        def render(old):
            p.write_text("appeared", encoding="utf-8")
            return "tick"
        self.assertFalse(replace_if_unchanged(p, render))
        self.assertEqual(p.read_text(encoding="utf-8"), "appeared")


if __name__ == "__main__":
    unittest.main()
