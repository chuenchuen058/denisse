"""python -m unittest atrium.test_lane_limits -v

The Limits card, the lane cards and the header verdict agree on whether a lane is limited
(Chuen, 25 Nov 2026: the Limits card said "Codex not limited" and the Codex lane "Free" while
the allowance line under it said "5 h 1% left, resets 20:55"). One source, live._collect's
agents: the runner's record, a provider's limit message with its reset (snapshot._usage), or the
allowance the provider reports at or below allowance.limit_left_pct (board.allowance_limits).
Temp .review, a fixed clock, the provider's allowance faked; no real logs, no network."""
import datetime as dt
import html
import json
import os
import re
from unittest import mock

from atrium import board, usage_ledger as tokens
from atrium.test_board import BOARD, BoardBase, section
from atrium.test_live import w

WORDS = BOARD["words"]


class LaneLimitBase(BoardBase):
    def setUp(self):
        super().setUp()
        self.state = {"tasks": {}, "days": {}, "lanes": {}}
        self.quota = {}
        p = mock.patch.object(tokens, "update", side_effect=lambda state, now, save=False: {"quota": self.quota})
        p.start()
        self.addCleanup(p.stop)

    def allowance(self, left: float, reset: dt.datetime, minutes: int = 300, agent: str = "codex"):
        """The provider's window as usage_ledger keeps it: one sighting a few minutes ago."""
        seen = (self.now - dt.timedelta(minutes=5)).timestamp()
        self.quota[f"{agent}/{agent}/primary"] = {"agent": agent, "limit": agent, "window": "primary",
                                                  "samples": [[seen, 100.0 - left, minutes, int(reset.timestamp())]],
                                                  "at": seen}

    def message(self, text: str, written: dt.datetime, lane: str = "codex", slug: str = "t-cx"):
        """A run of `lane` that died without a report, its lane log ending on `text`."""
        self.state["tasks"][slug] = {"history": [{"end": written.isoformat(timespec="seconds"), "seconds": 60,
                                                  "result": "NO_REPORT", "lane": lane}]}
        log = w(self.review, f"reports/{slug}.lane.log", f"working...\n{text}\n")
        os.utime(log, (written.timestamp(), written.timestamp()))

    def build(self):
        w(self.review, "state.json", json.dumps(self.state))
        d = self.live.collect()
        page = html.unescape(board.render(d))
        return d, {a["lane"]: a for a in d["agents"]}, page

    def lane_row(self, page: str, label: str) -> str:
        """The Limits card's row of one lane (before the allowance rows)."""
        lim = section(page, "limits").split('<div class="why allow">')[0]
        m = re.search(rf'<div class="reset"[^>]*><b>{re.escape(label)}</b>.*?</span></div>', lim, re.S)
        self.assertIsNotNone(m, f"no {label} row on the Limits card")
        return m.group(0)

    def assert_limited(self, lane, page, d, until: dt.datetime, label: str):
        t = until.strftime(BOARD["limits"]["time_today"])
        self.assertEqual(lane["state"], "bad")
        self.assertTrue(lane["until"])
        card = section(page, f"lane:{lane['lane']}")
        self.assertIn(f'>{WORDS["state_limited"]}', card)
        self.assertIn(WORDS["resets"].format(time=t), card)
        row = self.lane_row(page, label)
        self.assertIn(WORDS["limit_until"].format(time=t), row)
        self.assertNotIn(WORDS["limit_none"], row)
        self.assertIn(label, d["board"]["verdict"]["text"])  # the header names it, from the same agents

    def assert_free(self, lane, page, d, label: str):
        self.assertNotEqual(lane["state"], "bad")
        self.assertEqual(lane["until"], "")
        self.assertIn(f'>{WORDS["state_free"]}', section(page, f"lane:{lane['lane']}"))
        self.assertIn(WORDS["limit_none"], self.lane_row(page, label))
        self.assertNotIn(label, d["board"]["verdict"]["text"])


class AllowanceLimits(LaneLimitBase):
    def test_one_percent_left_is_limited_until_the_window_resets(self):
        reset = self.now + dt.timedelta(hours=2, minutes=55)
        self.allowance(1, reset)
        d, agents, page = self.build()
        self.assert_limited(agents["codex"], page, d, reset, "Codex")
        a = board.allowance_cfg()
        note = a["words"]["lane_out"].format(left=1, window=a["window_names"]["300"])
        self.assertIn(note, section(page, "lane:codex"))
        self.assertIn(note, self.lane_row(page, "Codex"))
        # the bar: how far into the 5 h window, not an invented 0
        self.assertIn("width:42%", self.lane_row(page, "Codex"))  # 2 h 05 of 5 h gone
        self.assertEqual(agents["codex"]["limit_source"], "allowance")
        # the allowance rows do not repeat it as a lane record
        self.assertNotIn(a["words"]["lane_limited"].format(who="Codex", time=reset.strftime("%H:%M")), page)

    def test_above_the_threshold_is_not_limited(self):
        th = board.allowance_cfg()["limit_left_pct"]
        self.allowance(th + 1, self.now + dt.timedelta(hours=2))
        d, agents, page = self.build()
        self.assert_free(agents["codex"], page, d, "Codex")

    def test_unknown_allowance_is_not_a_limit(self):
        d, agents, page = self.build()  # no samples at all
        self.assert_free(agents["codex"], page, d, "Codex")

    def test_a_window_that_has_reset_is_not_a_limit(self):
        self.allowance(0, self.now - dt.timedelta(minutes=10))
        d, agents, page = self.build()
        self.assert_free(agents["codex"], page, d, "Codex")

    def test_the_runners_later_reset_wins(self):
        later = self.now + dt.timedelta(hours=6)
        self.state["lanes"]["codex"] = {"limited_until": later.isoformat(timespec="seconds")}
        self.allowance(1, self.now + dt.timedelta(hours=1))
        d, agents, page = self.build()
        self.assert_limited(agents["codex"], page, d, later, "Codex")
        self.assertEqual(agents["codex"]["limit_source"], "runner")


class MessageLimits(LaneLimitBase):
    def test_a_limit_message_with_a_reset_ahead(self):
        self.message("You've hit your usage limit. Upgrade or try again at 3:30 PM.", self.now - dt.timedelta(hours=1))
        d, agents, page = self.build()
        self.assert_limited(agents["codex"], page, d, self.now.replace(hour=15, minute=30), "Codex")
        self.assertEqual(agents["codex"]["limit_source"], "message")

    def test_a_reset_already_in_the_past_has_lifted(self):
        self.message("You've hit your usage limit. Upgrade or try again at 11:15 AM.", self.now - dt.timedelta(hours=2))
        d, agents, page = self.build()
        self.assert_free(agents["codex"], page, d, "Codex")

    def test_a_reset_after_midnight_is_tomorrow(self):
        from atrium import snapshot
        late = dt.datetime(2026, 6, 14, 23, 0)
        self.assertEqual(snapshot.reset_after("1:00 AM", late), dt.datetime(2026, 6, 15, 1, 0))
        self.assertEqual(snapshot.reset_after("23:30", late), dt.datetime(2026, 6, 14, 23, 30))
        self.assertIsNone(snapshot.reset_after("soon", late))


if __name__ == "__main__":
    import unittest
    unittest.main()
