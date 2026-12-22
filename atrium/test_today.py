"""python -m unittest atrium.test_today -v

The Today card as the day's real work (atrium/ROADMAP.md "Show today's real work";
board.today_rows / _today): Orchestra's runs, each configured loop's sessions and
the Do next card's dated suggestions in one list, each running, done, failed, unknown or due,
with its link; a paused Orchestra is said under its own heading and is not taken for a day with
nothing in it. Loop-only days, duplicates, midnight and the configured day start, suggestions
without a date. The loop logs and process lists are the made-up ones of atrium/test_loop.py; a
fixed clock (noon, Mon 15 Jun 2026)."""
import datetime as dt
import html
import json
import re
from unittest import mock

from atrium import board, suggest
from atrium.test_board import BOARD, section
from atrium.test_loop import BUILDING, ITEM_A, ITEM_D, NOW, Base
from atrium.test_live import task, w

T = BOARD["today"]
TW = T["words"]
IDLE = BOARD["idle"]
ANCHOR = BOARD["loop"]["anchor"]
YESTERDAY = (NOW - dt.timedelta(days=1)).strftime(T["day_format"])


def rows(card: str) -> list[tuple[str, str]]:
    """(status, the row's text) of each row, top to bottom."""
    out = []
    for m in re.finditer(r'<li data-today="(\w+)"[^>]*>(.*?)</li>', card, re.S):
        out.append((m.group(1), html.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))))
    return out


def count(**n) -> str:
    order = T["order"]
    return TW["count_join"].join(TW["count"][k].format(n=v) for k, v in sorted(n.items(), key=lambda kv: order.index(kv[0])))


class TodayBase(Base):
    def setUp(self):
        super().setUp()
        self.mains()

    def mains(self):
        p = mock.patch.object(self.live, "_power", return_value={"ac": True, "battery_percent": 100})
        p.start()
        self.addCleanup(p.stop)

    def today(self) -> str:
        return section(self.page(), "today")

    def runs(self, **tasks):
        w(self.review, "state.json", json.dumps({"tasks": tasks, "days": {}, "lanes": {}}))

    def ran(self, end: dt.datetime, seconds=600, result="PASS"):
        return {"history": [{"end": end.isoformat(timespec="seconds"), "seconds": seconds, "result": result,
                             "lane": "claude", "spent": "$1.00"}]}

    def paused(self):
        w(self.review, IDLE["control_file"], json.dumps({"paused": True, "paused_at": "2026-06-15T08:30:00"}))


class LoopOnlyTest(TodayBase):
    def test_a_loop_only_day_lists_its_sessions_and_says_why_orchestra_has_none(self):
        self.paused()
        self.log(BUILDING)
        self.loops(self.demo())
        card = self.today()
        got = rows(card)
        # Delta: sessions 2 (not done) and 3 (on it now, its process seen) are one row; Alpha's one try
        self.assertEqual([s for s, _ in got], ["running", "failed"])
        self.assertIn("Delta", got[0][1])
        self.assertIn(TW["row"].format(source=TW["loop_source"].format(name="Demo project"),
                                       what=TW["running"] + TW["tries"].format(n=2)), got[0][1])
        self.assertIn("11:20", got[0][1])  # since its first try today
        self.assertIn("Alpha", got[1][1])
        self.assertIn(TW["result"]["NOT done"], got[1][1])
        self.assertIn(html.escape(count(running=1, failed=1)), card)
        self.assertIn(f'href="#{ANCHOR.format(key="demo")}"', card)  # to its row on the Loop card
        # yesterday's session (22:00-22:30, 14 Jun) is not today's
        self.assertEqual(len(got), 2)
        # Orchestra's pause is said under its own heading, not as the whole day
        self.assertIn(f'<div class="mh">{TW["orchestra"]}</div>', card)
        self.assertIn(IDLE["words"]["paused"].format(time="08:30"), html.unescape(card))
        self.assertLess(card.index("<ul>"), card.index(board.IDLE_OPEN))

    def test_the_last_session_is_running_only_while_its_process_is_seen(self):
        self.log(BUILDING)
        self.loops(self.demo())
        for procs, status, word in (([], "failed", "exited"), (None, "unknown", "unknown")):
            with self.subTest(status):
                self.procs = procs
                board._cache.clear()
                got = rows(self.today())
                delta = next(r for r in got if "Delta" in r[1])
                self.assertEqual(delta[0], status)
                self.assertIn(BOARD["loop"]["words"]["state"][word], delta[1])
                self.assertNotIn(TW["running"] + TW["tries"].format(n=2), delta[1])

    def test_a_usage_limit_cut_and_a_model_fallback_end_in_how_the_newest_try_went(self):
        self.log(["2026-06-15 09:00:00 loop started; waiting for nothing",
                  f"2026-06-15 09:00:00 session 1 (fable): {ITEM_A}",
                  "2026-06-15 09:00:04 usage limit reached on fable (rc=1); carrying on with opus",
                  f"2026-06-15 09:00:04 session 2 (opus): {ITEM_A}",
                  "2026-06-15 09:20:00 session 2 ended rc=0; item done",
                  f"2026-06-15 09:20:20 session 3 (opus): {ITEM_D}",
                  "2026-06-15 09:20:25 usage limit reached (rc=1); sleeping 30 min until the reset, then carrying on",
                  "2026-06-15 09:51:00 STOP file found; stopping"])
        self.procs = []
        self.loops(self.demo())
        got = rows(self.today())
        self.assertEqual([s for s, _ in got], ["failed", "done"])
        self.assertIn("Delta", got[0][1])
        self.assertIn(TW["cut"]["sleep"], got[0][1])
        self.assertIn("Alpha", got[1][1])
        self.assertIn(TW["result"]["done"] + TW["tries"].format(n=2), got[1][1])


class DuplicatesTest(TodayBase):
    def test_two_entries_for_one_repo_list_its_sessions_once(self):
        self.log(BUILDING)
        self.loops(self.demo(), self.demo(key="again", name="Same repo again", repo=str(self.repo) + "/."))
        got = rows(self.today())
        self.assertEqual(len(got), 2)
        self.assertNotIn("Same repo again", "".join(t for _, t in got))

    def test_a_loop_that_cannot_be_read_is_one_line_and_the_rest_still_show(self):
        self.log(BUILDING)
        self.loops("not an object", self.demo())
        card = self.today()
        self.assertEqual(len(rows(card)), 2)
        self.assertIn("could not be read", html.unescape(card))

    def test_orchestra_runs_running_and_ended_keep_their_results_and_drawers(self):
        self.runs(**{"t-pass": self.ran(NOW.replace(hour=9, minute=30), 1800),
                     "t-fail": self.ran(NOW.replace(hour=10), 600, "FAIL")})
        w(self.review, f"archive/{NOW.date().isoformat()}/t-pass.md", task("Heron nest survey"))
        card = self.today()
        got = rows(card)
        self.assertEqual([s for s, _ in got], ["failed", "done"])
        self.assertIn("FAIL", got[0][1])
        self.assertIn("Heron nest survey", got[1][1])
        self.assertIn("09:00", got[1][1])  # when it began (ended 09:30 after 30 min)
        self.assertIn('data-task="t-pass"', card)
        self.assertNotIn(f'<div class="mh">{TW["orchestra"]}</div>', card)  # Orchestra ran: no idle line
        self.assertNotIn(board.IDLE_OPEN, card)


class MidnightTest(TodayBase):
    def test_work_that_ended_after_midnight_is_today_and_says_when_it_began(self):
        self.runs(**{"t-late": self.ran(NOW.replace(hour=0, minute=10), 1200),
                     "t-old": self.ran(NOW.replace(hour=0, minute=0) - dt.timedelta(minutes=1), 600)})
        self.log(["2026-06-14 23:30:00 loop started; waiting for nothing",
                  f"2026-06-14 23:30:00 session 1: {ITEM_A}",
                  "2026-06-14 23:55:00 session 1 ended rc=0; item done",
                  f"2026-06-14 23:55:20 session 2: {ITEM_D}",
                  "2026-06-15 00:20:00 session 2 ended rc=0; item done",
                  "2026-06-15 00:20:20 roadmap done; stopping"])
        self.procs = []
        self.loops(self.demo())
        got = rows(self.today())
        texts = "".join(t for _, t in got)
        self.assertEqual(len(got), 2)  # the run and the session that ended after midnight; not the ones before
        self.assertIn("Delta", texts)
        self.assertNotIn("Alpha", texts)
        self.assertIn("t-late", texts)
        self.assertNotIn("t-old", texts)
        for _, t in got:
            self.assertIn(TW["earlier"].format(day=YESTERDAY), t)

    def test_the_configured_day_start_moves_the_boundary(self):
        self.log(["2026-06-15 02:00:00 loop started; waiting for nothing",
                  f"2026-06-15 02:00:00 session 1: {ITEM_A}",
                  "2026-06-15 03:00:00 session 1 ended rc=0; item done",
                  f"2026-06-15 05:00:00 session 2: {ITEM_D}",
                  "2026-06-15 05:30:00 session 2 ended rc=0; item done",
                  "2026-06-15 05:30:20 roadmap done; stopping"])
        self.procs = []
        self.loops(self.demo())
        self.edit(lambda live: live["board"]["today"].update(day_start_hour=4))
        texts = "".join(t for _, t in rows(self.today()))
        self.assertIn("Delta", texts)
        self.assertNotIn("Alpha", texts)  # 02:00-03:00 was still yesterday

    def test_day_start_before_its_hour_is_yesterdays(self):
        c = {"day_start_hour": 4}
        self.assertEqual(board.day_start(dt.datetime(2026, 6, 15, 2, 0), c), dt.datetime(2026, 6, 14, 4, 0))
        self.assertEqual(board.day_start(dt.datetime(2026, 6, 15, 4, 0), c), dt.datetime(2026, 6, 15, 4, 0))
        self.assertEqual(board.day_start(NOW, {"day_start_hour": 0}), dt.datetime(2026, 6, 15))

    def test_a_run_going_since_before_midnight_shows_the_day_it_began(self):
        x = {"now": NOW, "state": {}, "titles": {},
             "timeline": [{"lane": "claude", "start": -0.5, "end": None, "result": "", "cls": "run",
                           "task": "Night shift", "id": "t-night"}]}
        got, problems, ran = board.today_rows(x, dict(board.today_cfg(), sources=["orchestra"]))
        self.assertEqual((problems, ran), ([], True))
        self.assertEqual((got[0]["status"], got[0]["at"]), ("running", dt.datetime(2026, 6, 14, 23, 30)))


class DueTest(TodayBase):
    def item(self, title, due, link="obsidian://open?file=x"):
        return {"id": title, "title": title, "why": "", "minutes": 25, "kind": "admin", "source": "hot.md",
                "link": link, "line": "", "due": due}

    def current(self, *items):
        data = {"mode": "rules", "items": list(items), "facts": [], "day_off": False}
        p = mock.patch.object(suggest, "current", return_value=data)
        p.start()
        self.addCleanup(p.stop)

    def test_only_suggestions_due_within_due_days_are_listed_and_undated_ones_are_not(self):
        self.runs()
        self.current(self.item("Library books", NOW.date()), self.item("Permit form", NOW.date() + dt.timedelta(days=3)),
                     self.item("No date here", None))
        page = self.page()
        card = section(page, "today")
        got = rows(card)
        self.assertEqual([s for s, _ in got], ["due"])
        self.assertIn("Library books", got[0][1])
        self.assertIn(TW["row"].format(source=TW["do_next"], what=TW["due_today"]), got[0][1])
        self.assertIn('href="obsidian://open?file=x"', card)  # its note, as the Do next card links it
        self.assertIn("No date here", section(page, "do_next"))  # still on its own card
        self.edit(lambda live: live["board"]["today"].update(due_days=5))
        got = rows(self.today())
        self.assertEqual([t.split()[0] for _, t in got], [NOW.strftime(T["due_format"]).split()[0],
                                                          (NOW + dt.timedelta(days=3)).strftime(T["due_format"]).split()[0]])
        self.assertIn(TW["due_in"].format(date=(NOW + dt.timedelta(days=3)).strftime(T["due_format"]), days=3), got[1][1])

    def test_a_deadline_already_past_is_said_to_be_overdue_not_due_today(self):
        self.runs()
        was = NOW.date() - dt.timedelta(days=3)
        self.current(self.item("Library books", was))
        got = rows(self.today())
        self.assertEqual([s for s, _ in got], ["due"])
        self.assertIn(TW["due_late"].format(date=was.strftime(T["due_format"]), days=3), got[0][1])
        self.assertNotIn(TW["due_today"], got[0][1])

    def test_no_do_next_card_no_suggestions_on_today(self):
        self.runs()
        self.current(self.item("Library books", NOW.date()))
        self.edit(lambda live: live["board"].update(cards=[c for c in live["board"]["cards"] if c["id"] != "do_next"]))
        self.assertEqual(rows(self.today()), [])


class PausedTest(TodayBase):
    def test_a_paused_day_with_nothing_else_is_the_idle_line_alone(self):
        self.runs()
        self.paused()
        card = self.today()
        self.assertEqual(rows(card), [])
        self.assertIn(IDLE["words"]["paused"].format(time="08:30"), html.unescape(card))
        self.assertNotIn(f'<div class="mh">{TW["orchestra"]}</div>', card)

    def test_game_mode_rewording_still_reaches_the_orchestra_line_beside_loop_rows(self):
        self.runs()
        self.log(BUILDING)
        self.loops(self.demo())
        out = board.idle_swap(self.today(), "game mode on")
        self.assertIn("game mode on", out)
        self.assertEqual(len(rows(out)), 2)
