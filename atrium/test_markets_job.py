"""python -m unittest atrium.test_markets_job -v

The Markets card fills itself (atrium/ROADMAP.md, Chuen 25 Nov 2026): the hub runs
`python -m markets snapshot` on its own interval (atrium/markets_job.py) and the card says when it
last ran, why it failed, and flags a stale file. Temp .review, a fixed clock (noon, 15 Jun 2026),
a fake subprocess.run: no network, no real snapshot, no window.
"""
import datetime as dt
import html
import json
import os
import subprocess
import threading
import time
from unittest import mock

from atrium import markets_job
from atrium.test_board import BOARD, BoardBase, section
from atrium.test_live import SHIPPED, w

FILE = SHIPPED["live"]["markets_file"]
M = BOARD["markets"]


def text(s: str) -> str:
    return html.unescape(s)


class Base(BoardBase):
    def setUp(self):
        super().setUp()
        w(self.review, "state.json", json.dumps({"tasks": {}, "days": {}, "lanes": {}}))
        self.c = markets_job.cfg()
        self.W = self.c["words"]
        # the scheduler thread is per process: none taken over from a test that ran before this
        # one, and none this test starts left for the next
        p = mock.patch.dict(markets_job._STARTED, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def data(self):
        return self.review / "hub" / FILE

    def writes(self, body=None, code=0, stderr=""):
        """A fake subprocess.run: writes markets.json like the real snapshot (unless body is None)."""
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            if body is not None:
                w(self.review, f"hub/{FILE}", json.dumps(body))
            return subprocess.CompletedProcess(argv, code, "", stderr)
        run.calls = calls
        return run

    def card(self):
        return text(section(self.page(), "markets"))

    def fmt(self, t):
        return t.strftime(self.c["time_today"] if t.date() == self.now.date() else self.c["time_other"])


class ScheduleTest(Base):
    def test_due_when_never_run_then_after_the_interval_and_sooner_after_a_failure(self):
        self.assertTrue(markets_job.due({}, self.now, self.c))
        st = {"started": self.now.isoformat(), "ended": self.now.isoformat(), "ok": True}
        self.assertFalse(markets_job.due(st, self.now + dt.timedelta(minutes=self.c["interval_min"] - 1), self.c))
        self.assertTrue(markets_job.due(st, self.now + dt.timedelta(minutes=self.c["interval_min"]), self.c))
        st["ok"] = False
        self.assertTrue(markets_job.due(st, self.now + dt.timedelta(minutes=self.c["retry_min"]), self.c))

    def test_a_run_under_way_is_not_started_again_but_a_dead_one_is(self):
        st = {"started": self.now.isoformat(), "ended": None, "ok": None}
        self.assertFalse(markets_job.due(st, self.now + dt.timedelta(seconds=5), self.c))
        late = self.now + dt.timedelta(seconds=self.c["timeout_s"] + self.c["stale_run_grace_s"] + 1,
                                       minutes=self.c["interval_min"])
        self.assertTrue(markets_job.due(st, late, self.c))

    def test_tick_runs_on_schedule_with_a_fake_clock(self):
        run = self.writes({"tickers": []})
        self.assertIsNotNone(markets_job.tick(self.now, run))
        self.assertIsNone(markets_job.tick(self.now + dt.timedelta(minutes=1), run))
        self.assertEqual(len(run.calls), 1)
        self.assertIsNotNone(markets_job.tick(self.now + dt.timedelta(minutes=self.c["interval_min"]), run))
        self.assertEqual(len(run.calls), 2)
        argv, kw = run.calls[0]
        self.assertEqual(argv[1:], self.c["argv"][1:])  # python -m markets snapshot: read-only data
        self.assertEqual(kw["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(kw["timeout"], float(self.c["timeout_s"]))

    def test_off_runs_nothing(self):
        self.edit(lambda live: live["markets_job"].update(on=False))
        run = self.writes({"tickers": []})
        self.assertIsNone(markets_job.tick(self.now, run))
        self.assertEqual(run.calls, [])
        self.assertIsNone(markets_job.start())

    def test_a_second_run_while_one_holds_the_lock_is_refused(self):
        run = self.writes({"tickers": []})
        markets_job._LOCK.acquire()
        try:
            markets_job.run_once(self.now, run)
        finally:
            markets_job._LOCK.release()
        self.assertEqual(run.calls, [])


class CardTest(Base):
    def test_fresh_snapshot_fills_the_card_and_says_when_it_ran(self):
        rows = {"tickers": [{"ticker": "KSTR", "last_price": 12.5, "day_change_pct": 1.2}], "scope": "live"}
        st = markets_job.run_once(self.now, self.writes(rows))
        self.assertTrue(st["ok"])
        card = self.card()
        self.assertIn("KSTR", card)
        self.assertIn("12.5", card)  # markets/ writes last_price: the card shows it
        nxt = self.now + dt.timedelta(minutes=self.c["interval_min"])
        self.assertIn(self.W["ok"].format(time=self.fmt(self.now), next=self.fmt(nxt)), card)
        self.assertNotIn(M["stale"].split("{")[0], card)
        self.assertNotIn(self.W["sample"].split("(")[0], card)

    def test_sample_prices_say_so(self):
        scope = self.c["sample_scopes"][0]
        markets_job.run_once(self.now, self.writes({"tickers": [{"ticker": "KSTR", "last_price": 1}], "scope": scope}))
        self.assertIn(self.W["sample"].format(scope=scope), self.card())

    def test_failed_snapshot_is_shown_with_its_reason(self):
        st = markets_job.run_once(self.now, self.writes(None, code=1, stderr="Traceback\nValueError: kestrel feed down\n"))
        self.assertFalse(st["ok"])
        why = self.W["why_exit"].format(code=1, said="ValueError: kestrel feed down")
        nxt = self.now + dt.timedelta(minutes=self.c["retry_min"])
        card = self.card()
        self.assertIn(self.W["failed"].format(time=self.fmt(self.now), why=why, next=self.fmt(nxt)), card)
        self.assertIn(self.W["none_missing"].format(file=FILE), card)

    def test_timeout_launch_failure_and_no_file_each_have_their_reason(self):
        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw["timeout"])

        def gone(argv, **kw):
            raise FileNotFoundError("no python")
        cases = [(slow, self.W["why_timeout"].format(s=self.c["timeout_s"])),
                 (gone, self.W["why_launch"].format(why="FileNotFoundError: no python")),
                 (self.writes(None), self.W["why_not_written"].format(file=FILE))]
        for run, why in cases:
            st = markets_job.run_once(self.now, run)
            self.assertEqual((st["ok"], st["why"]), (False, why))
            self.assertIn(why, self.card())

    def test_an_unchanged_file_is_not_taken_as_written(self):
        p = w(self.review, f"hub/{FILE}", json.dumps({"tickers": []}))
        stamp = (self.now - dt.timedelta(days=2)).timestamp()
        os.utime(p, (stamp, stamp))
        st = markets_job.run_once(self.now, self.writes(None))
        self.assertEqual(st["why"], self.W["why_not_written"].format(file=FILE))

    def test_stale_file_is_flagged_even_after_a_failed_run(self):
        rows = {"tickers": [{"ticker": "KSTR", "last_price": 12.5, "day_change_pct": 1.2}]}
        p = w(self.review, f"hub/{FILE}", json.dumps(rows))
        old = self.now - dt.timedelta(hours=M["stale_hours"] + 30)
        os.utime(p, (old.timestamp(), old.timestamp()))
        markets_job.run_once(self.now, self.writes(None, code=2, stderr="boom"))
        card = self.card()
        self.assertIn("KSTR", card)
        self.assertIn(M["stale"].format(time=old.strftime(M["time_other"])), card)
        self.assertIn(self.W["why_exit"].format(code=2, said="boom"), card)

    def test_never_run_and_running_and_ended(self):
        self.assertIn(self.W["never"], self.card())
        markets_job._write_state({"started": self.now.isoformat(), "ended": None, "ok": None}, self.c)
        self.assertIn(self.W["running"].format(time=self.fmt(self.now)), self.card())
        long_ago = self.now - dt.timedelta(seconds=self.c["timeout_s"] + self.c["stale_run_grace_s"] + 60)
        markets_job._write_state({"started": long_ago.isoformat(), "ended": None, "ok": None}, self.c)
        self.assertIn(self.W["ended"].split("{")[0], self.card())

    def test_a_broken_state_file_costs_only_the_line(self):
        w(self.review, f"hub/{self.c['state_file']}", "{half")
        self.assertIn(self.W["never"], self.card())


class ThreadTest(Base):
    def test_the_scheduler_thread_ticks_and_stops(self):
        self.edit(lambda live: live["markets_job"].update(first_delay_s=0, check_s=0.01))
        ticked = threading.Event()
        stop = threading.Event()
        with mock.patch.object(markets_job, "tick", side_effect=lambda: ticked.set()), \
                mock.patch.dict(markets_job._STARTED, clear=True):
            t = markets_job.start(stop)
            self.assertTrue(ticked.wait(5))
            stop.set()
            t.join(5)
            self.assertFalse(t.is_alive())

    def test_an_unreadable_config_waits_the_defaults_files_check(self):
        """config.json half-written at the moment the loop reads it: the thread lives on and waits
        the defaults file's check_s (no number of its own in the code)."""
        from atrium import conf
        self.edit(lambda live: live["markets_job"].update(first_delay_s=0))
        real, n = markets_job.cfg, []

        def flaky():
            n.append(1)
            if len(n) > 2:  # start() asks whether it is on, the loop reads first_delay_s: then broken
                raise ValueError("half-written")
            return real()

        class Stop(threading.Event):
            waits: list = []

            def wait(self, timeout=None):
                self.waits.append(timeout)
                return super().wait(timeout)

        stop, ticked = Stop(), threading.Event()
        with mock.patch.object(markets_job, "tick", side_effect=lambda: ticked.set()), \
                mock.patch.object(markets_job, "cfg", flaky):
            t = markets_job.start(stop)
            self.addCleanup(stop.set)
            self.assertTrue(ticked.wait(5))
            for _ in range(100):
                if len(stop.waits) > 1:
                    break
                time.sleep(0.05)
            self.assertTrue(t.is_alive())
            self.assertEqual(stop.waits[1], float(conf.defaults()["live"]["markets_job"]["check_s"]))
            stop.set()
            t.join(5)
            self.assertFalse(t.is_alive())

    def test_a_stopped_thread_is_not_taken_as_started(self):
        """The leak behind the order-dependent test_off_runs_nothing (26 Nov 2026): a hub that had
        stopped left its thread on record, so start() handed it back even with the job off."""
        self.edit(lambda live: live["markets_job"].update(first_delay_s=3600))
        one_stop, two_stop = threading.Event(), threading.Event()
        with mock.patch.object(markets_job, "tick"):
            one = markets_job.start(one_stop)
            self.assertIs(markets_job.start(), one)  # running: once per process
            one_stop.set()  # asked to stop: no longer the job, even before the thread has ended
            two = markets_job.start(two_stop)
            self.addCleanup(two_stop.set)
            self.assertIsNot(two, one)
            one.join(5)
            self.assertFalse(one.is_alive())
            two_stop.set()
            two.join(5)
            self.edit(lambda live: live["markets_job"].update(on=False))
            self.assertIsNone(markets_job.start())  # off, after one that ran: still nothing

    def test_the_hub_stops_its_job_when_it_stops_serving(self):
        self.edit(lambda live: live["markets_job"].update(first_delay_s=3600))
        srv = self.live.make_server()
        with mock.patch.object(markets_job, "tick"), \
                mock.patch.object(self.live, "make_server", return_value=srv), \
                mock.patch.object(self.live.usage_ledger, "background"), \
                mock.patch.object(self.live.cursors, "background"), \
                mock.patch.object(self.live.upkeep.Upkeep, "start", lambda up: up), \
                mock.patch("builtins.print"):
            # A thread an earlier test left on record (dead, or stopping) must not be mistaken for
            # this hub's job: CI failed here 3 times on 17 Dec when the loop below found the old one.
            markets_job._STARTED.clear()
            t = threading.Thread(target=self.live.serve, daemon=True)
            t.start()
            deadline = time.monotonic() + 30  # a slow CI runner can take seconds to build the hub
            while time.monotonic() < deadline:
                job = markets_job._STARTED.get("thread")
                if job is not None and job.is_alive():
                    break
                time.sleep(0.05)
            job = markets_job._STARTED["thread"]
            self.assertTrue(job.is_alive())
            srv.shutdown()
            t.join(10)
            job.join(10)
            self.assertFalse(t.is_alive())
            self.assertFalse(job.is_alive())


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
