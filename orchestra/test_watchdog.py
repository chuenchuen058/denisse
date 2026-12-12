"""Watchdog: an idle, paused or game-mode Orchestra is noticed once it lasts past its limit (12 Dec 2026).

The case it exists for: no runnable work from 17 Nov to 11 Dec and game mode left on for a day, both silent."""
from __future__ import annotations

import datetime as dt
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import watchdog  # noqa: E402

CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))["watchdog"]
T0 = dt.datetime(2026, 11, 17, 9, 0, tzinfo=dt.timezone.utc)


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.logs = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def step(self, at, **kw):
        args = {"no_work": False, "paused_since": None, "game_mode_since": None}
        args.update(kw)
        return watchdog.step(self.tmp, CFG, at, log=self.logs.append, **args)

    def test_quiet_queue_is_reported_after_its_limit_and_not_before(self):
        limit = CFG["limits_hours"]["no_work"]
        self.assertEqual(self.step(T0, no_work=True), [])
        self.assertEqual(self.step(T0 + dt.timedelta(hours=limit - 1), no_work=True), [])
        lines = self.step(T0 + dt.timedelta(hours=limit + 1), no_work=True)
        self.assertEqual(len(lines), 1)
        self.assertIn(str(limit + 1), lines[0])  # says how long
        self.assertTrue(any(l.startswith(CFG["log_prefix"]) for l in self.logs))
        self.assertEqual(watchdog.current(self.tmp, CFG), lines)  # what hot.md gets

    def test_three_and_a_half_weeks_of_silence_cannot_happen_again(self):
        t = T0
        for _ in range(25 * 24):  # hourly ticks, 17 Nov -> 11 Dec
            self.step(t, no_work=True)
            t += dt.timedelta(hours=1)
        alerts = [l for l in self.logs if l.startswith(CFG["log_prefix"])]
        expected = (25 * 24 - CFG["limits_hours"]["no_work"]) / CFG["repeat_log_hours"]
        self.assertGreaterEqual(len(alerts), int(expected) - 1)  # repeated, not logged once and forgotten
        self.assertLessEqual(len(alerts), int(expected) + 2)  # but not every tick

    def test_work_again_clears_it(self):
        limit = CFG["limits_hours"]["no_work"]
        self.step(T0, no_work=True)
        self.assertTrue(self.step(T0 + dt.timedelta(hours=limit + 1), no_work=True))
        self.assertEqual(self.step(T0 + dt.timedelta(hours=limit + 2), no_work=False), [])
        self.assertIn(CFG["clear_word"], self.logs[-1])
        self.assertEqual(watchdog.current(self.tmp, CFG), [])

    def test_game_mode_left_on_is_reported_even_without_reading_the_queue(self):
        since = "2026-12-09T18:06:41Z"
        at = dt.datetime(2026, 12, 10, 21, 0, tzinfo=dt.timezone.utc)
        lines = self.step(at, no_work=None, game_mode_since=since)
        self.assertEqual(len(lines), 1)
        self.assertIn("Game mode", lines[0])

    def test_pause_uses_its_own_start_time(self):
        lines = self.step(dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc), paused_since="2026-11-28T01:03:38Z")
        self.assertEqual(len(lines), 1)
        self.assertIn("paused", lines[0])

    def test_unknown_no_work_keeps_the_earlier_record(self):
        self.step(T0, no_work=True)
        self.step(T0 + dt.timedelta(hours=1), no_work=None)  # game mode tick: queue not read
        self.assertIn("no_work", watchdog.load(self.tmp, CFG)["since"])

    def test_a_broken_state_file_never_breaks_a_tick(self):
        (self.tmp / CFG["file"]).write_text("{not json", encoding="utf-8")
        self.assertEqual(self.step(T0, no_work=True), [])  # read as empty, rewritten
        self.assertIn("no_work", watchdog.load(self.tmp, CFG)["since"])

    def test_config_and_defaults_match(self):
        d = json.loads((HERE / "config_defaults.json").read_text(encoding="utf-8"))["watchdog"]
        self.assertEqual(d, CFG)
        self.assertEqual(set(k for k in CFG["limits_hours"] if not k.startswith("_")), set(CFG["lines"]))


if __name__ == "__main__":
    unittest.main()
