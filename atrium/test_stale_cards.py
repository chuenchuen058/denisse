"""python -m unittest atrium.test_stale_cards -v

Stale and empty cards (atrium/ROADMAP.md "Fix what's broken, part 2", Chuen 18 Nov 2026). That day
Today, Credits per task, Markets and every lane's Finished today said "no data yet" from morning to
night: game mode had been on since 23:44 the night before (Orchestra paused, its scheduled task
disabled) and nothing has ever written hub/markets.json. Here: each of those cards says why it is
empty; a reset weeks away shows its date and one that has passed untried is flagged; limited lanes
are only a warning when no agent is left; Projects is newest first without struck lines; and a
board kept through game mode is rebuilt once when the day changes.
Temp .review, temp vault, a fixed clock (noon, 15 Jun 2026); no Ollama, no GPU, no network."""
import datetime as dt
import html
import json
import os
from unittest import mock

from atrium import board
from atrium.test_board import BOARD, BoardBase, section
from atrium.test_live import SHIPPED, frozen_dt, task, w

IDLE = BOARD["idle"]
WORDS = BOARD["words"]
LANES = [a["lane"] for a in SHIPPED["live"]["agents"]]
MAINS = {"ac": True, "battery_percent": 100}


def text(s: str) -> str:
    return html.unescape(s)


class Base(BoardBase):
    def state(self, tasks=None, lanes=None):
        w(self.review, "state.json", json.dumps({"tasks": tasks or {}, "days": {}, "lanes": lanes or {}}))

    def yesterday_run(self, lane="claude", hour=21):
        end = (self.now - dt.timedelta(days=1)).replace(hour=hour, minute=5, second=0)
        return {"t-old": {"history": [{"end": end.isoformat(timespec="seconds"), "seconds": 600,
                                       "result": "PASS", "lane": lane, "spent": "$1.00"}]}}, end

    def stamp(self, t, c=IDLE):
        return t.strftime(c["time_today"] if t.date() == self.now.date() else c["time_other"])

    def mains(self):
        p = mock.patch.object(self.live, "_power", return_value=MAINS)
        p.start()
        self.addCleanup(p.stop)

    def idle_cards(self, page):
        return [section(page, k) for k in ("today", "credits", "lane:claude")]


class WhyNothingRanTest(Base):
    """Today, Credits per task and a lane's Finished today: a specific reason, never the empty word."""

    def test_game_mode_is_the_reason_while_it_is_on(self):
        tasks, _ = self.yesterday_run()
        self.state(tasks)
        w(self.review, "gamemode.json", json.dumps({"on": True, "since": "2026-06-14T22:44:24", "paused": [],
                                                    "ollama": {"unloaded": []}}))
        want = IDLE["words"]["gamemode"].format(time=self.stamp(dt.datetime(2026, 6, 14, 22, 44)))
        page = self.page()
        for card in self.idle_cards(page):
            self.assertIn(want, text(card))
            self.assertNotIn(WORDS["empty"], card)

    def test_the_runners_own_pause_is_the_reason(self):
        self.state()
        w(self.review, IDLE["control_file"], json.dumps({"paused": True, "paused_at": "2026-06-15T08:30:00"}))
        want = IDLE["words"]["paused"].format(time="08:30")
        for card in self.idle_cards(self.page()):
            self.assertIn(want, text(card))
        w(self.review, IDLE["control_file"], json.dumps({"paused": True}))
        self.assertIn(IDLE["words"]["paused_unknown"], text(section(self.page(), "today")))

    def test_a_runner_that_stopped_ticking_is_the_reason(self):
        tasks, end = self.yesterday_run()
        self.state(tasks)
        tick = self.now - dt.timedelta(minutes=IDLE["tick_stale_min"] + 5)
        w(self.review, IDLE["uptime_file"], json.dumps({"last_tick": tick.isoformat(timespec="seconds")}))
        want = IDLE["words"]["not_ticking"].format(
            time=self.stamp(tick), last=IDLE["words"]["last_run"].format(time=self.stamp(end)))
        self.assertIn(want, text(section(self.page(), "today")))
        # a tick a minute ago is a runner that is alive: not this reason
        w(self.review, IDLE["uptime_file"], json.dumps({"last_tick": (self.now - dt.timedelta(minutes=1)).isoformat()}))
        self.assertNotIn(want, text(section(self.page(), "today")))

    def test_battery_then_the_plain_last_run(self):
        tasks, end = self.yesterday_run()
        self.state(tasks)
        last = IDLE["words"]["last_run"].format(time=self.stamp(end))
        self.assertIn(IDLE["words"]["battery"].format(last=last), text(section(self.page(), "credits")))  # battery:64
        self.mains()
        page = self.page()
        for card in self.idle_cards(page):
            self.assertIn(IDLE["words"]["no_runs"].format(last=last), text(card))
        self.assertNotIn(WORDS["empty"], "".join(self.idle_cards(page)))

    def test_no_run_ever_says_so(self):
        self.state()
        self.mains()
        want = IDLE["words"]["no_runs"].format(last=IDLE["words"]["never"])
        self.assertIn(want, text(section(self.page(), "today")))

    def test_a_limited_lane_gives_its_own_reason_unless_orchestra_is_paused(self):
        self.mains()
        until = self.now + dt.timedelta(hours=3)
        self.state(lanes={"codex": {"limited_until": until.isoformat(timespec="seconds")}})
        d = self.live.collect()
        status = next(a for a in d["agents"] if a["lane"] == "codex")["status"]
        want = IDLE["words"]["lane_limited"].format(label="Codex", status=status)
        page = board.render(d)
        self.assertIn(want, text(section(page, "lane:codex")))
        self.assertNotIn(want, text(section(page, "lane:claude")))
        w(self.review, IDLE["control_file"], json.dumps({"paused": True, "paused_at": "2026-06-15T08:30:00"}))
        self.assertIn(IDLE["words"]["paused"].format(time="08:30"), text(section(self.page(), "lane:codex")))

    def test_a_day_with_runs_shows_them_not_a_reason(self):
        end = self.now.replace(hour=9, minute=30)
        self.state({"t-a": {"history": [{"end": end.isoformat(timespec="seconds"), "seconds": 600, "result": "PASS",
                                         "lane": "claude", "spent": "$1.00"}]}})
        w(self.review, f"archive/{self.now.date().isoformat()}/t-a.md", task("Heron nest survey"))
        page = self.page()
        for key in ("today", "credits"):
            self.assertIn("Heron nest survey", section(page, key))
            self.assertNotIn(board.IDLE_OPEN, section(page, key))


class GameModeKeepsTheBoardTest(Base):
    """While game mode is on the board is not rebuilt: its idle lines are reworded in place, and
    the first poll of a new day builds once so yesterday's runs are not shown as today's."""

    def gm(self, **st):
        w(self.review, "gamemode.json", json.dumps(st))

    def test_idle_lines_change_without_a_rebuild(self):
        self.state()
        hub = self.live.Hub()
        with mock.patch.object(self.live, "collect", wraps=self.live.collect) as col:
            _, d1 = hub.get()
            today = lambda d: next(c["html"] for c in d["board"]["cards"] if c["key"] == "today")  # noqa: E731
            self.assertNotIn("game mode", today(d1))
            self.gm(on=True, since="2026-06-15T11:14:00", paused=[], ollama={"unloaded": []})
            _, d2 = hub.get()
            self.assertEqual(col.call_count, 1)
            self.assertIn(IDLE["words"]["gamemode"].format(time="11:14"), text(today(d2)))
            self.assertNotIn("game mode", today(hub.data))  # the kept build itself is untouched

    def test_a_new_day_builds_once_while_game_mode_is_on(self):
        self.state()
        self.gm(on=True, since="2026-06-15T11:14:00", paused=[], ollama={"unloaded": []})
        hub = self.live.Hub()
        with mock.patch.object(self.live, "collect", wraps=self.live.collect) as col:
            hub.get(), hub.get()
            self.assertEqual(col.call_count, 1)  # the first build, then nothing
            with mock.patch.object(self.live, "dt", frozen_dt(self.now + dt.timedelta(days=1))):
                hub.get(), hub.get()
            self.assertEqual(col.call_count, 2)  # one build for the new day, then nothing again


class LimitsTest(Base):
    def test_a_reset_weeks_away_shows_its_date_and_the_days_left(self):
        until = (self.now + dt.timedelta(days=13)).replace(hour=0, minute=0)
        self.state(lanes={"copilot": {"limited_until": until.isoformat(timespec="seconds"),
                                      "since": (self.now - dt.timedelta(days=4)).isoformat(timespec="seconds")}})
        d = self.live.collect()
        page = board.render(d)
        far = until.strftime(BOARD["limits"]["time_far"])
        weekday_only = until.strftime(BOARD["limits"]["time_other"])
        self.assertIn(text(WORDS["limit_far"].format(time=far, days=13)), text(section(page, "limits")))
        self.assertIn(WORDS["resets"].format(time=far), section(page, "lane:copilot"))
        self.assertEqual(next(a for a in d["agents"] if a["lane"] == "copilot")["status"],
                         SHIPPED["live"]["words"]["until"].format(time=far))
        self.assertNotIn(weekday_only, page)  # "Sun 00:00" alone reads as this coming Sunday

    def test_a_reset_this_week_keeps_its_weekday(self):
        until = self.now + dt.timedelta(days=2, hours=3)
        self.state(lanes={"codex": {"limited_until": until.isoformat(timespec="seconds")}})
        lim = section(self.page(), "limits")
        self.assertIn(WORDS["limit_until"].format(time=until.strftime(BOARD["limits"]["time_other"])), lim)

    def test_a_reset_that_passed_with_no_run_since_is_flagged(self):
        until = self.now - dt.timedelta(hours=2)
        tasks, _ = self.yesterday_run(lane="codex")
        lanes = {"codex": {"limited_until": until.isoformat(timespec="seconds"),
                           "since": (self.now - dt.timedelta(days=2)).isoformat(timespec="seconds")}}
        self.state(tasks, lanes)
        flag = WORDS["limit_passed"].format(time=until.strftime(BOARD["limits"]["time_today"]))
        lim = text(section(self.page(), "limits"))
        self.assertIn(flag, lim)
        self.assertEqual(lim.count(WORDS["limit_none"]), len(LANES) - 1)
        # a run of that lane after the reset: it is known to be free again
        tasks["t-new"] = {"history": [{"end": (self.now - dt.timedelta(minutes=30)).isoformat(timespec="seconds"),
                                       "seconds": 60, "result": "PASS", "lane": "codex"}]}
        self.state(tasks, lanes)
        lim = text(section(self.page(), "limits"))
        self.assertNotIn(flag, lim)
        self.assertEqual(lim.count(WORDS["limit_none"]), len(LANES))

    def test_an_old_passed_reset_is_not_flagged_for_ever(self):
        until = self.now - dt.timedelta(days=BOARD["limits"]["passed_days"] + 1)
        self.state(lanes={"codex": {"limited_until": until.isoformat(timespec="seconds")}})
        self.assertEqual(section(self.page(), "limits").count(WORDS["limit_none"]), len(LANES))


class VerdictTest(Base):
    def limited(self, lanes, hours=3):
        return {lane: {"limited_until": (self.now + dt.timedelta(hours=hours + i)).isoformat(timespec="seconds")}
                for i, lane in enumerate(lanes)}

    def test_one_limited_lane_is_not_a_warning_while_others_are_free(self):
        self.state(lanes=self.limited(["copilot"]))
        d = self.live.collect()
        v = d["board"]["verdict"]
        free = sum(a["state"] != "bad" for a in d["agents"])  # an agent that is down is not available either
        self.assertGreater(free, 0)
        self.assertEqual(v["level"], "ok")
        self.assertEqual(v["text"], WORDS["verdict_some_limited"].format(free=free, total=len(LANES), names="Copilot"))

    def test_every_lane_limited_is_a_warning_with_the_soonest_reset(self):
        self.state(lanes=self.limited(LANES))
        d = self.live.collect()
        v = d["board"]["verdict"]
        soonest = (self.now + dt.timedelta(hours=3)).strftime(BOARD["limits"]["time_today"])
        self.assertEqual((v["level"], v["text"]), ("warn", WORDS["verdict_all_limited"].format(time=soonest)))
        self.assertEqual(d["board"]["favicon"]["dot"], BOARD["theme"][BOARD["favicon"]["scheme"]]["warn"])

    def test_nothing_limited_is_ok(self):
        self.state()
        v = self.live.collect()["board"]["verdict"]
        self.assertEqual((v["level"], v["text"]), ("ok", WORDS["verdict_ok"]))


class ProjectsTest(Base):
    def test_newest_first_struck_lines_dropped_dates_shown(self):
        self.state()
        w(self.vault, "hot.md", "\n".join([
            "## Active right now",
            "- 2026-05-02 [Chuen] Kestrel box build",
            "- An undated line about the otter holt",
            "- ~~2026-06-14 [Claude] Heron survey~~ done",
            "- 2026-06-12 [Claude] Lynx den audit",
            "- 2026-05-20 [Codex] Vole run sketch",
            "- TODO not shown", ""]))
        card = section(self.page(), "projects")
        self.assertNotIn("Heron survey", card)
        self.assertNotIn("not shown", card)
        order = [card.index(s) for s in ("Lynx den audit", "Vole run sketch", "Kestrel box build", "otter holt")]
        self.assertEqual(order, sorted(order))
        fmt = BOARD["projects"]["date_format"]
        for day in (dt.date(2026, 6, 12), dt.date(2026, 5, 20), dt.date(2026, 5, 2)):
            self.assertIn(f'<span class="why">{day.strftime(fmt)}</span>', card)
        self.assertEqual(card.count('<span class="why">'), 3)  # the undated line has no date to show

    def test_only_struck_lines_is_the_empty_state(self):
        self.state()
        w(self.vault, "hot.md", "## Active right now\n- ~~2026-06-14 [Claude] Heron survey~~\n")
        self.assertIn(f'<div class="none">{WORDS["empty"]}</div>', section(self.page(), "projects"))


class MarketsTest(Base):
    FILE = SHIPPED["live"]["markets_file"]
    M = BOARD["markets"]

    def write(self, body, when=None):
        p = w(self.review, f"hub/{self.FILE}", body if isinstance(body, str) else json.dumps(body))
        stamp = (when or self.now).timestamp()
        os.utime(p, (stamp, stamp))

    def card(self):
        self.state()
        return text(section(self.page(), "markets"))

    def test_a_file_never_written_says_so(self):
        # the hub's own snapshot job off: nothing writes it, and the card says what would
        self.edit(lambda live: live["markets_job"].update(on=False))
        card = self.card()
        self.assertIn(self.M["none_missing"].format(file=self.FILE), card)
        self.assertNotIn(WORDS["empty"], card)

    def test_a_file_with_no_tickers_says_when_it_was_written(self):
        self.write({"tickers": []}, self.now - dt.timedelta(hours=2))
        self.assertIn(self.M["none_empty"].format(file=self.FILE, time="10:00"), self.card())

    def test_a_broken_file_says_it_cannot_be_read(self):
        self.write("{half")
        self.assertIn(WORDS["cant_read"].format(name=self.FILE, why=BOARD["source_why"]["bad_json"]), self.card())

    def test_old_tickers_are_shown_with_when_the_job_last_ran(self):
        rows = {"tickers": [{"ticker": "KSTR", "price": 12.5, "day_change_pct": 1.2}]}
        old = self.now - dt.timedelta(hours=self.M["stale_hours"] + 30)
        self.write(rows, old)
        card = self.card()
        self.assertIn("KSTR", card)
        self.assertIn(self.M["stale"].format(time=old.strftime(self.M["time_other"])), card)
        self.write(rows, self.now - dt.timedelta(hours=1))
        card = self.card()
        self.assertIn("KSTR", card)
        self.assertNotIn(self.M["stale"].split("{")[0], card)


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
