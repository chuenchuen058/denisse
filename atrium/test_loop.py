"""python -m unittest atrium.test_loop -v

The Loop card (atrium/ROADMAP.md "Claude Code loop control", Chuen 18 Nov 2026; atrium/loop.py):
each project's Claude Code loop read from its .claude-loop/loop.log and newest session log. The
state from sample loop.log text (building, between sessions, sleeping until the reset, stopped at
the limit, stopped, roadmap done, never run, and what silence makes of a log whose window was
closed); the card's row; the Start / Stop buttons (off unless the config turns them on, the
page's token, Start opens the config's command line, Stop only writes the STOP file) and their
POST route. Temp .review, temp vault and a temp repo, a fixed clock (noon, 15 Jun 2026); no real
loop is read, nothing is started."""
import datetime as dt
import html
import http.client
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from atrium import board, conf, loop, run_claude
from atrium.test_board import BOARD, BoardBase, section
from atrium.test_live import SHIPPED, w

C = BOARD["loop"]
WORDS = C["words"]
NOW = dt.datetime(2026, 6, 15, 12, 0, 0)
HERE = Path(__file__).resolve().parent
PAGE = HERE / SHIPPED["live"]["page_dir"]
ITEM_A = "Alpha: the first thing (Chuen, 14 Jun). A long line that the loop cuts at a hundred chara"
ITEM_D = "Delta - being built (Chuen, 15 Jun). Another long line that the loop cuts at a hundred ch"
# the lines tools/fable_loop.py writes, as they stood in the two real logs on 18 Nov 2026
STARTED = "2026-06-15 11:00:00 loop started; waiting for nothing"
BUILDING = [
    "2026-06-14 22:00:00 loop started; waiting for nothing",
    f"2026-06-14 22:00:00 session 1: {ITEM_A}",
    "2026-06-14 22:30:00 session 1 ended rc=0; item done",
    STARTED,
    f"2026-06-15 11:00:00 session 1: {ITEM_A}",
    "2026-06-15 11:20:00 session 1 ended rc=1; item NOT done",
    f"2026-06-15 11:20:20 session 2: {ITEM_D}",
    "2026-06-15 11:39:40 session 2 ended rc=1; item NOT done",
    f"2026-06-15 11:40:00 session 3: {ITEM_D}",
]
SESSION = "\n".join([
    "I'll start with the roadmap.",
    "  > Read {repo}\\ROADMAP.md",
    "  > Bash git log --oneline -15",
    "Now the code.",
    "  > Read {repo}\\atrium\\board.py",
    "  > Grep def roadmap_items",
    "  > Edit {repo}\\atrium\\loop.py",
    "  > Bash .venv/Scripts/python.exe -m unittest atrium.test_loop",
    "Tests pass & <nothing> is red.", ""])


def state(lines, now=NOW, heard=None):
    return loop.read_state(lines, now, C, heard)


def text(s: str) -> str:
    return html.unescape(s)


class StateTest(unittest.TestCase):
    def test_a_session_line_last_is_building_with_its_item_and_since_when(self):
        st = state(BUILDING)
        self.assertEqual(st["state"], "building")
        self.assertEqual(st["item"], ITEM_D)
        self.assertEqual(st["since"], dt.datetime(2026, 6, 15, 11, 20, 20))  # the retry is the same item
        self.assertEqual(st["today"], 3)  # yesterday's session is not today's
        self.assertEqual(st["why"], "")

    def test_the_same_item_across_a_restart_is_still_that_item(self):
        lines = ["2026-06-15 07:00:00 loop started; waiting for nothing",
                 f"2026-06-15 07:00:00 session 1: {ITEM_D}",
                 "2026-06-15 07:00:05 usage limit reached (rc=1); sleeping 200 min until the reset, then carrying on",
                 "2026-06-15 11:30:00 loop started; waiting for nothing",
                 f"2026-06-15 11:30:00 session 1: {ITEM_D}"]
        st = state(lines)
        self.assertEqual((st["state"], st["since"]), ("building", dt.datetime(2026, 6, 15, 7, 0, 0)))
        self.assertEqual(st["today"], 2)

    def test_just_after_a_session_ended_it_is_between_sessions(self):
        st = state(BUILDING[:-1], now=dt.datetime(2026, 6, 15, 11, 39, 50))
        self.assertEqual(st["state"], "building")
        self.assertEqual(st["why"], WORDS["reason"]["ended"].format(n=2, result="NOT done"))

    def test_an_ended_line_with_nothing_after_it_is_a_closed_window(self):
        st = state(BUILDING[:-1])  # 20 min after "session 2 ended": the next session starts within seconds
        self.assertEqual(st["state"], C["gone_state"])
        self.assertEqual(st["why"], WORDS["reason"]["gone"].format(time="11:39"))
        self.assertGreater((NOW - st["at"]).total_seconds(), C["gone_after_s"]["ended"])

    def test_sleeping_until_the_reset(self):
        lines = BUILDING + ["2026-06-15 11:40:05 usage limit reached (rc=1); sleeping 257 min until the reset, then carrying on"]
        st = state(lines)
        self.assertEqual(st["state"], "sleeping")
        self.assertEqual(st["until"], dt.datetime(2026, 6, 15, 15, 57, 5))
        self.assertEqual(st["item"], ITEM_D)  # what it carries on with
        woke = state(lines, now=st["until"] + dt.timedelta(minutes=C["wake_grace_min"] - 1))
        self.assertEqual(woke["state"], "sleeping")  # the reset's margin: not yet a closed window

    def test_a_sleep_it_never_woke_from_is_a_closed_window(self):
        lines = BUILDING + ["2026-06-15 11:40:05 usage limit reached (rc=1); sleeping 10 min until the reset, then carrying on"]
        st = state(lines, now=dt.datetime(2026, 6, 15, 13, 0, 0))
        self.assertEqual(st["state"], C["gone_state"])
        self.assertEqual(st["why"], WORDS["reason"]["gone_sleep"].format(time="11:50"))

    def test_stopped_at_the_usage_limit(self):
        st = state(BUILDING + ["2026-06-15 11:40:05 usage limit reached (rc=1); stopping. Restart by hand after the reset."])
        self.assertEqual(st["state"], "limit")
        self.assertEqual(st["why"], WORDS["reason"]["limit"])
        self.assertIsNone(st["until"])

    def test_stopped_by_the_stop_file_a_stuck_item_or_the_session_cap(self):
        for line, want, event in (("STOP file found; stopping", "stopped", "stop_file"),
                                  ("same item not done twice in a row; stopping", "stuck", "stuck"),
                                  ("max_sessions reached; stopping", "stopped", "max")):
            st = state(BUILDING + [f"2026-06-15 11:50:00 {line}"])
            self.assertEqual((st["state"], st["why"]), (want, WORDS["reason"][event]), line)
            self.assertEqual(st["item"], ITEM_D)

    def test_roadmap_done(self):
        st = state(BUILDING + ["2026-06-15 11:50:00 session 3 ended rc=0; item done",
                               "2026-06-15 11:50:20 roadmap done; stopping"])
        self.assertEqual(st["state"], "done")

    def test_no_line_is_never_run(self):
        for lines in ([], ["", "not a log line", "2026-06-15 11:00:00 something the config does not know"]):
            st = state(lines)
            self.assertEqual((st["state"], st["at"], st["today"]), (C["never_state"], None, 0))

    def test_a_line_the_config_does_not_know_is_skipped_not_taken_for_the_state(self):
        st = state(BUILDING + ["2026-06-15 11:45:00 a new kind of line", "garbage"])
        self.assertEqual(st["state"], "building")

    def test_started_and_waiting_for_another_session(self):
        self.assertEqual(state([STARTED], now=dt.datetime(2026, 6, 15, 11, 0, 1))["state"], "starting")
        self.assertEqual(state([STARTED])["state"], C["gone_state"])  # an hour on with no session line
        waiting = state(["2026-06-15 11:00:00 loop started; waiting for [35488]"])
        self.assertEqual(waiting["state"], "waiting")  # however long the other session takes

    def test_a_session_with_no_output_for_too_long_is_quiet(self):
        late = NOW + dt.timedelta(minutes=C["quiet_min"])
        self.assertEqual(state(BUILDING, now=late)["state"], C["quiet_state"])  # 50 min since its line
        self.assertEqual(state(BUILDING, now=late)["quiet_min"], 50)
        heard = late - dt.timedelta(minutes=2)  # the session log was written 2 min ago: it is working
        self.assertEqual(state(BUILDING, now=late, heard=heard)["state"], "building")

    def test_live_and_stop_states_are_states_the_config_names(self):
        named = set(C["states"].values()) | {C["never_state"], C["gone_state"], C["quiet_state"]}
        self.assertTrue(set(C["live_states"]) <= named)
        self.assertTrue(set(C["stop_states"]) <= named)
        self.assertNotIn(C["quiet_state"], C["live_states"])  # a closed window must not block Start
        for s in named:
            self.assertIn(s, WORDS["state"], s)
            self.assertIn(s, C["state_class"], s)

    def test_the_last_actions_are_the_tool_calls_with_repo_paths_made_relative(self):
        repo = Path("C:/work/demo")
        got = loop.actions(SESSION.replace("{repo}", str(repo)).splitlines(), C, repo)
        self.assertEqual(len(got), C["max_actions"])
        self.assertEqual(got[0], ("Bash", "git log --oneline -15"))
        self.assertEqual(got[1], ("Read", "atrium\\board.py"))
        self.assertEqual(got[-1], ("Bash", ".venv/Scripts/python.exe -m unittest atrium.test_loop"))
        self.assertEqual(loop.actions(["only words", ""], C), [])


class Base(BoardBase):
    def setUp(self):
        super().setUp()
        w(self.review, "state.json", json.dumps({"tasks": {}, "days": {}, "lanes": {}}))
        self.repo = self.tmp / "demo"
        self.dir = self.repo / C["dir"]
        self.repo.mkdir()

    def loops(self, *entries, **over):
        def change(live):
            live["board"]["loop"].update(projects=list(entries), **over)
        self.edit(change)

    def demo(self, **over):
        return dict({"key": "demo", "name": "Demo project", "repo": str(self.repo),
                     "start": {"argv": ["python", "-u", "tools/fable_loop.py", "--repo", "{repo}"],
                               "cwd": str(self.tmp)}}, **over)

    def log(self, lines):
        w(self.dir, C["log_file"], "\n".join(lines) + "\n")

    def session(self, name="session-0615-1140-03.log", body=SESSION):
        w(self.dir, name, body.replace("{repo}", str(self.repo)))

    def buttons(self, on):
        self.edit(lambda live: live["board"]["loop"]["buttons"].update(on=on))

    def card(self) -> str:
        return section(self.page(), "loop")


class CardTest(Base):
    def test_a_building_loop_shows_its_item_how_long_the_actions_and_the_sessions_today(self):
        self.log(BUILDING)
        self.session()
        self.loops(self.demo())
        card = self.card()
        self.assertIn(f'<h3>{html.escape(BOARD["headings"]["loop"])}</h3>', card)
        self.assertIn('<b class="pn">Demo project</b>', card)
        self.assertIn(f'<span class="sd {C["state_class"]["building"]}"></span>{WORDS["state"]["building"]}</span>', card)
        self.assertIn(WORDS["sessions_many"].format(n=3), card)
        since = WORDS["since"].format(time="11:20", dur=WORDS["dur_min"].format(m=39))
        self.assertIn(f'<span class="k">{WORDS["item"]}</span><span class="x">Delta</span>'
                      f'<span class="why ">{html.escape(since)}</span>', card)
        self.assertEqual(card.count('<div class="lg">'), C["max_actions"])
        self.assertIn('<span class="t">Edit</span><span class="x">atrium\\loop.py</span>', card)
        self.assertNotIn(str(self.repo), card)  # paths inside the repo read as repo-relative
        self.assertIn("session-0615-1140-03.log", card)
        self.assertNotIn("ROADMAP.md", card)  # the sixth action back is not shown

    def test_the_newest_session_log_is_the_one_read(self):
        self.log(BUILDING)
        self.session("session-0615-1100-01.log", "  > Read old.py\n")
        self.session("session-0615-1140-03.log", "  > Read new.py\n")
        import os
        os.utime(self.dir / "session-0615-1100-01.log", (1_700_000_000, 1_700_000_000))
        self.loops(self.demo())
        card = self.card()
        self.assertIn("new.py", card)
        self.assertNotIn("old.py", card)

    def test_a_session_log_without_a_tool_call_says_so(self):
        self.log(BUILDING)
        self.session(body="You've hit your 5-hour limit\n")
        self.loops(self.demo())
        self.assertIn(html.escape(WORDS["no_actions"]), self.card())

    def test_sleeping_says_until_when(self):
        self.log(BUILDING + ["2026-06-15 11:40:05 usage limit reached (rc=1); sleeping 257 min until the reset, then carrying on"])
        self.loops(self.demo())
        card = self.card()
        self.assertIn(html.escape(WORDS["state"]["sleeping"].format(time="15:57")), card)
        self.assertIn(f'<span class="sd {C["state_class"]["sleeping"]}"></span>', card)
        self.assertIn(f'<span class="k">{WORDS["last_item"]}</span><span class="x">Delta</span>', card)

    def test_a_stopped_loop_says_why(self):
        self.log(BUILDING + ["2026-06-15 11:50:00 same item not done twice in a row; stopping"])
        self.loops(self.demo())
        card = self.card()
        self.assertIn(f'<span class="sd {C["state_class"]["stuck"]}"></span>{WORDS["state"]["stuck"]}</span>', card)
        self.assertIn(f'<span class="k">{WORDS["why"]}</span><span class="x">{html.escape(WORDS["reason"]["stuck"])}</span>', card)

    def test_roadmap_done_and_one_session_today(self):
        self.log(["2026-06-15 09:00:00 loop started; waiting for nothing", f"2026-06-15 09:00:00 session 1: {ITEM_A}",
                  "2026-06-15 09:30:00 session 1 ended rc=0; item done", "2026-06-15 09:30:20 roadmap done; stopping"])
        self.loops(self.demo())
        card = self.card()
        self.assertIn(WORDS["state"]["done"], card)
        self.assertIn(WORDS["sessions_one"], card)
        self.assertIn(html.escape(WORDS["last_line"].format(time="09:30")), card)

    def test_a_repo_with_no_loop_log_says_never_run_and_where_the_log_would_be(self):
        self.loops(self.demo())
        card = self.card()
        self.assertIn(WORDS["state"][C["never_state"]], card)
        self.assertIn(html.escape(WORDS["no_log"].format(path=(self.dir / C["log_file"]).as_posix())), text(card))
        w(self.dir, C["log_file"], "nothing a loop wrote\n")
        self.assertIn(WORDS["no_lines"].split("{")[0], text(self.card()))

    def test_text_is_escaped_once(self):
        self.log(["2026-06-15 11:59:00 session 1: Fish & <chips>: now"])
        self.session(body="  > Bash echo \"a\" && ls <dir>\n")
        self.loops(self.demo(name="R&D <lab>"))
        card = self.card()
        self.assertIn('<b class="pn">R&amp;D &lt;lab&gt;</b>', card)
        self.assertIn('<span class="x">Fish &amp; &lt;chips&gt;</span>', card)
        self.assertIn("echo &quot;a&quot; &amp;&amp; ls &lt;dir&gt;", card)
        self.assertNotIn("&amp;amp;", card)

    def test_no_loop_listed_and_one_broken_entry(self):
        self.loops()
        self.assertIn(f'<div class="none">{html.escape(WORDS["none"])}</div>', self.card())
        self.log(BUILDING)
        self.loops({"key": "bad", "name": "Broken one"}, self.demo())  # no repo at all
        card = self.card()
        self.assertIn('<b class="pn">Broken one</b>', card)
        self.assertIn(html.escape(BOARD["words"]["cant_build"].format(why="KeyError")), card)
        self.assertIn(WORDS["state"]["building"], card)

    def test_a_config_older_than_the_card_still_serves(self):
        self.edit(lambda live: live["board"].pop("loop"))
        self.assertIn(html.escape(WORDS["none"]), self.card())
        self.assertIsNone(loop.page_cfg())  # and it has no buttons

    def test_the_defaults_file_carries_the_same_settings_with_no_project_and_the_buttons_off(self):
        d = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["loop"]
        self.assertEqual(d["projects"], [])
        self.assertIs(d["buttons"]["on"], False)
        self.assertEqual({k: v for k, v in d["buttons"].items() if k != "on"},
                         {k: v for k, v in C["buttons"].items() if k != "on"})
        for k, v in C.items():
            if k not in ("projects", "buttons") and not k.startswith("_"):
                self.assertEqual(d[k], v, k)

    def test_the_shipped_config_lists_both_loops_with_the_command_line_from_config(self):
        self.assertIn("loop", [c["id"] for c in BOARD["cards"]])
        self.assertTrue(BOARD["headings"]["loop"])
        keys = [p["key"] for p in C["projects"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(any("steal-a-specimen" in p["repo"] for p in C["projects"]))
        for p in C["projects"]:
            argv = p["start"]["argv"]
            self.assertEqual(argv[:3], ["python", "-u", "tools/fable_loop.py"], p["key"])
            self.assertIn("steal-a-specimen", p["start"]["cwd"])  # where tools/fable_loop.py is
        here = next(p for p in C["projects"] if board._path(p["repo"]) == self.snap.REPO)
        self.assertEqual(here["start"]["argv"][3:], ["--repo", "{repo}"])


class WatchTest(Base):
    def test_a_new_log_line_or_a_stop_file_changes_the_fingerprint(self):
        self.log(BUILDING)
        self.loops(self.demo())
        self.assertEqual(loop.watch_files(), [self.dir / C["log_file"], self.dir / C["stop_file"]])
        before = self.live.fingerprint()
        self.assertEqual(self.live.fingerprint(), before)
        self.log(BUILDING + ["2026-06-15 11:55:00 session 3 ended rc=0; item done"])
        after = self.live.fingerprint()
        self.assertNotEqual(after, before)
        w(self.dir, C["stop_file"], "stop\n")
        self.assertNotEqual(self.live.fingerprint(), after)

    def test_the_open_page_gets_the_new_state(self):
        self.log(BUILDING)
        self.loops(self.demo())
        hub = self.live.Hub()
        v1, _ = hub.get()
        self.log(BUILDING + ["2026-06-15 11:55:00 session 3 ended rc=0; item done", "2026-06-15 11:55:20 roadmap done; stopping"])
        v2, d2 = hub.get()
        self.assertGreater(v2, v1)
        card = next(c for c in d2["board"]["cards"] if c["key"] == "loop")["html"]
        self.assertIn(WORDS["state"]["done"], card)

    def test_a_bad_entry_does_not_stop_the_fingerprint(self):
        self.loops("not an object")
        self.live.fingerprint()  # no raise
        self.assertIn('class="none cant"', self.card())


class Proc:
    """What Popen gives back: still running after the check (code None) or already exited."""

    def __init__(self, code=None):
        self.code = code

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("loop", timeout)
        return self.code


class ButtonsTest(Base):
    def setUp(self):
        super().setUp()
        self.started = []
        self.exit_code = None
        p = mock.patch.object(loop.shutil, "which", side_effect=lambda name: f"C:/bin/{name}.exe")
        p.start()
        self.addCleanup(p.stop)

    def popen(self, argv, **kw):
        self.started.append((argv, kw))
        return Proc(self.exit_code)

    def act(self, action, key="demo", token=None, now=NOW):
        body = {"action": action, "key": key, "token": run_claude.TOKEN if token is None else token}
        return loop.act(body, popen=self.popen, now=now)

    def stopped(self):
        self.log(BUILDING + ["2026-06-15 11:50:00 STOP file found; stopping"])

    def test_buttons_are_off_unless_the_config_turns_them_on(self):
        self.stopped()
        self.loops(self.demo())
        self.buttons(False)
        self.assertNotIn("<button", self.card())
        self.assertIsNone(loop.page_cfg())
        with self.assertRaises(ValueError) as off:
            self.act("start")
        self.assertEqual(str(off.exception), WORDS["off"])
        with self.assertRaises(ValueError):
            self.act("stop")
        self.assertEqual(self.started, [])
        self.assertFalse((self.dir / C["stop_file"]).exists())

    def test_a_stopped_loop_offers_start_and_a_running_one_offers_stop(self):
        self.buttons(True)
        self.stopped()
        self.loops(self.demo())
        card = self.card()
        self.assertIn('data-loop-act="start" data-loop-key="demo"', card)
        self.assertIn(html.escape(WORDS["confirm_start"].format(name="Demo project").split("\n")[0]), card)
        self.assertNotIn('data-loop-act="stop"', card)
        self.log(BUILDING)
        card = self.card()
        self.assertIn(f'data-loop-act="stop" data-loop-key="demo">{WORDS["stop"]}</button>', card)
        self.assertNotIn('data-loop-act="start"', card)
        self.assertIn('data-loop-said="demo"', card)  # where the page writes what a button did

    def test_start_opens_the_configs_command_line_in_a_new_console(self):
        self.buttons(True)
        self.stopped()
        self.loops(self.demo())
        out = self.act("start")
        self.assertEqual(out, {"ok": True, "said": WORDS["started"].format(name="Demo project")})
        argv, kw = self.started[0]
        self.assertEqual(argv, ["C:/bin/python.exe", "-u", "tools/fable_loop.py", "--repo", str(self.repo)])
        self.assertEqual(kw["cwd"], str(self.tmp))
        self.assertEqual(kw["creationflags"], getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

    def test_nothing_the_page_sends_reaches_the_command_line(self):
        self.buttons(True)
        self.stopped()
        self.loops(self.demo())
        body = {"action": "start", "key": "demo", "token": run_claude.TOKEN, "argv": ["evil.exe"], "repo": "C:/elsewhere",
                "cwd": "C:/elsewhere"}
        loop.act(body, popen=self.popen, now=NOW)
        argv, kw = self.started[0]
        self.assertNotIn("evil.exe", argv)
        self.assertNotIn("C:/elsewhere", [*argv, kw["cwd"]])

    def test_start_is_refused_while_the_loop_is_running(self):
        self.buttons(True)
        self.log(BUILDING)
        self.loops(self.demo())
        out = self.act("start")
        self.assertEqual(out, {"ok": False, "said": WORDS["running"].format(name="Demo project")})
        self.assertEqual(self.started, [])

    def test_start_removes_a_stop_file_left_in_place_and_says_so(self):
        self.buttons(True)
        self.stopped()
        w(self.dir, C["stop_file"], "stop\n")
        self.loops(self.demo())
        self.assertIn(html.escape(WORDS["stop_left"]), self.card())
        out = self.act("start")
        self.assertEqual(out["said"], WORDS["started_cleared"].format(name="Demo project"))
        self.assertFalse((self.dir / C["stop_file"]).exists())
        self.assertEqual(len(self.started), 1)

    def test_start_leaves_the_stop_file_when_the_config_says_so(self):
        self.buttons(True)
        self.stopped()
        w(self.dir, C["stop_file"], "stop\n")
        self.loops(self.demo())
        self.edit(lambda live: live["board"]["loop"]["buttons"].update(clear_stop_on_start=False))
        out = self.act("start")
        self.assertFalse(out["ok"])
        self.assertTrue((self.dir / C["stop_file"]).exists())
        self.assertEqual(self.started, [])

    def test_a_command_that_exits_at_once_is_not_reported_as_started(self):
        self.buttons(True)
        self.stopped()
        self.loops(self.demo())
        self.exit_code = 2
        out = self.act("start")
        self.assertEqual(out, {"ok": False, "said": WORDS["exited"].format(name="Demo project", code=2)})

    def test_a_command_that_is_not_on_path_says_so(self):
        self.buttons(True)
        self.stopped()
        self.loops(self.demo())
        with mock.patch.object(loop.shutil, "which", return_value=None), self.assertRaises(RuntimeError) as err:
            self.act("start")
        self.assertIn("python", str(err.exception))
        self.assertEqual(self.started, [])

    def test_stop_writes_the_stop_file_and_starts_or_kills_nothing(self):
        self.buttons(True)
        self.log(BUILDING)
        self.loops(self.demo())
        with mock.patch.object(loop.subprocess, "Popen") as popen, mock.patch("os.kill") as kill:
            out = self.act("stop")
        self.assertEqual(out, {"ok": True, "said": WORDS["stopped"].format(name="Demo project")})
        stop = self.dir / C["stop_file"]
        self.assertEqual(stop.read_text(encoding="utf-8"),
                         C["buttons"]["stop_text"].format(time=NOW.strftime(C["buttons"]["stop_time"])))
        self.assertEqual((popen.call_count, kill.call_count, self.started), (0, 0, []))
        card = self.card()
        self.assertIn(html.escape(WORDS["stop_pending"]), card)
        self.assertNotIn('data-loop-act="stop"', card)  # asked for once
        again = self.act("stop")
        self.assertEqual(again["said"], WORDS["already_stop"].format(name="Demo project"))

    def test_the_token_an_unknown_loop_and_an_unknown_action(self):
        self.buttons(True)
        self.log(BUILDING)
        self.loops(self.demo())
        for token in ("", "wrong"):
            with self.assertRaises(PermissionError):
                self.act("stop", token=token)
        with self.assertRaises(ValueError):
            self.act("stop", key="elsewhere")
        with self.assertRaises(ValueError):
            self.act("kill")
        self.assertFalse((self.dir / C["stop_file"]).exists())
        self.assertEqual(self.started, [])

    def test_the_token_goes_to_the_page_but_is_not_in_the_board(self):
        self.buttons(True)
        self.log(BUILDING)
        self.loops(self.demo())
        data = self.live.collect()
        self.assertNotIn(run_claude.TOKEN, json.dumps(data))
        sent = json.loads(self.live.payload(data, 1))
        self.assertEqual(sent["loop"]["token"], run_claude.TOKEN)
        self.assertEqual(sent["loop"]["http_path"], C["buttons"]["http_path"])
        self.assertEqual(sent["loop"]["words"], {k: WORDS[k] for k in C["buttons"]["page_words"]})
        self.assertNotIn("argv", json.dumps(sent["loop"]))  # the page never sees the command line
        self.buttons(False)
        self.assertIsNone(json.loads(self.live.payload(data, 1))["loop"])


class RouteTest(Base):
    def post(self, srv, path, body, headers=None):
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("POST", path, json.dumps(body), headers=dict({"Content-Type": "application/json"}, **(headers or {})))
        r = c.getresponse()
        out = r.read()
        c.close()
        return r.status, out

    def test_the_post_route_guards_the_buttons_like_the_pages_other_writes(self):
        self.edit(lambda live: live["board"]["loop"]["buttons"].update(on=True))
        self.log(BUILDING)
        self.loops(self.demo())
        srv = self.serve()
        path, stop = C["buttons"]["http_path"], self.dir / C["stop_file"]
        good = {"action": "stop", "key": "demo", "token": run_claude.TOKEN}
        self.assertEqual(self.post(srv, path, dict(good, token="wrong"))[0], 403)
        self.assertEqual(self.post(srv, path, good, {"Host": f"evil.example:{srv.server_address[1]}"})[0], 403)
        self.assertEqual(self.post(srv, path, good, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.post(srv, path, good, {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.post(srv, path, dict(good, key="elsewhere"))[0], 400)
        self.assertEqual(self.post(srv, path, dict(good, action="kill"))[0], 400)
        self.assertFalse(stop.exists())
        code, body = self.post(srv, path, good)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True, "said": WORDS["stopped"].format(name="Demo project")})
        self.assertTrue(stop.exists())
        self.assertEqual(self.get(srv, path)[0], 404)  # a GET of it is no page file

    def test_with_the_buttons_off_there_is_no_route(self):
        self.edit(lambda live: live["board"]["loop"]["buttons"].update(on=False))
        self.log(BUILDING)
        self.loops(self.demo())
        srv = self.serve()
        code, _ = self.post(srv, C["buttons"]["http_path"], {"action": "stop", "key": "demo", "token": run_claude.TOKEN})
        self.assertEqual(code, 405)
        self.assertFalse((self.dir / C["stop_file"]).exists())


class PageTest(unittest.TestCase):
    def test_the_page_presses_the_buttons_with_the_token_and_shows_what_was_said(self):
        js = (PAGE / "app.js").read_text(encoding="utf-8")
        for needle in ("button[data-loop-act]", "D.loop", "l.token", "data-loop-said", "dataset.confirm", "j.said"):
            self.assertIn(needle, js)
        css = (PAGE / "style.css").read_text(encoding="utf-8")
        for needle in (".lbtn button", ".lstate", ".lsaid", ".sd.warn"):
            self.assertIn(needle, css)
        for cls in set(C["state_class"].values()):
            self.assertIn(f".sd.{cls}", css)  # every state's dot has a rule


if __name__ == "__main__":
    unittest.main()
