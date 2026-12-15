"""python -m unittest atrium.test_loop -v

The Loop card (atrium/ROADMAP.md "Claude Code loop control", Chuen 18 Nov 2026; atrium/loop.py):
each project's Claude Code loop read from its .claude-loop/loop.log and newest session log. The
state from sample loop.log text (building, between sessions, sleeping until the reset, stopped at
the limit, stopped, roadmap done, never run), checked against the loop's process (alive however
quiet, a confirmed unexpected exit, a clean stop, or not checkable: "Verify loop liveness",
Codex review 20 Nov 2026; the process list is always a made-up one); the card's row; the Start / Stop buttons (off unless the config turns them on, the
page's token, Start opens the config's command line, Stop only writes the STOP file) and their
POST route. Temp .review, temp vault and a temp repo, a fixed clock (noon, 15 Jun 2026); no real
loop is read, nothing is started."""
import datetime as dt
import html
import http.client
import json
import shutil
import subprocess
import tempfile
import threading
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


BORN = dt.datetime(2026, 6, 15, 10, 59, 59)  # when the loop's process began: just before its first line
ALIVE = {"proc": loop.ALIVE, "pid": 4242, "created": BORN}
DEAD = {"proc": loop.DEAD, "pid": None, "created": None}
UNKNOWN = {"proc": loop.UNKNOWN, "pid": None, "created": None}
SLEEP = "2026-06-15 11:40:05 usage limit reached (rc=1); sleeping {min} min until the reset, then carrying on"


def state(lines, now=NOW, heard=None, proc=None):
    return loop.read_state(lines, now, C, heard, proc)


def loop_proc(repo, pid=4242, created=BORN, **over):
    """A process as loop.processes() lists it: the loop's script run for repo."""
    return dict({"pid": pid, "name": "python.exe", "cwd": "C:/elsewhere", "created": created,
                 "argv": ["C:/py/python.exe", "-u", "tools/fable_loop.py", "--repo", str(repo)]}, **over)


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

    def test_a_session_line_naming_its_model_is_read_and_a_model_switch_carries_on(self):
        # tools/fable_loop.py writes "session N (<model>): <item>" since it gained fallback models; the
        # old pattern missed those lines, so the card read the loop's last "ended" line instead
        lines = [STARTED, f"2026-06-15 11:40:00 session 1 (fable): {ITEM_D}",
                 "2026-06-15 11:40:04 usage limit reached on fable (rc=1); carrying on with opus"]
        st = state(lines, now=dt.datetime(2026, 6, 15, 11, 41, 0), proc=ALIVE)
        self.assertEqual((st["state"], st["event"]), ("building", "fallback"))
        self.assertEqual(st["why"], WORDS["reason"]["fallback"].format(model="fable", next="opus"))
        st = state(lines + [f"2026-06-15 11:40:04 session 2 (opus): {ITEM_D}"], proc=ALIVE)
        self.assertEqual((st["state"], st["event"], st["item"], st["n"]), ("building", "session", ITEM_D, "2"))
        self.assertEqual(st["since"], dt.datetime(2026, 6, 15, 11, 40, 0))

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

    def test_an_ended_line_with_nothing_after_it_is_unknown_until_the_process_is_checked(self):
        st = state(BUILDING[:-1])  # 20 min after "session 2 ended": the next session starts within seconds
        self.assertEqual(st["state"], C["unknown_state"])
        self.assertEqual(st["why"], WORDS["reason"]["unknown_line"].format(time="11:39"))
        self.assertGreater((NOW - st["at"]).total_seconds(), C["gone_after_s"]["ended"])
        self.assertEqual((st["live"], st["startable"]), (True, False))  # it may be running: no second loop
        gone = state(BUILDING[:-1], proc=DEAD)
        self.assertEqual(gone["state"], C["exited_state"])
        self.assertEqual((gone["live"], gone["startable"]), (False, True))
        there = state(BUILDING[:-1], proc=ALIVE)
        self.assertEqual(there["state"], "building")
        self.assertEqual(there["why"], WORDS["reason"]["alive_line"].format(time="11:39", pid=4242))
        self.assertEqual((there["live"], there["startable"]), (True, False))

    def test_sleeping_until_the_reset(self):
        lines = BUILDING + ["2026-06-15 11:40:05 usage limit reached (rc=1); sleeping 257 min until the reset, then carrying on"]
        st = state(lines)
        self.assertEqual(st["state"], "sleeping")
        self.assertEqual(st["until"], dt.datetime(2026, 6, 15, 15, 57, 5))
        self.assertEqual(st["item"], ITEM_D)  # what it carries on with
        woke = state(lines, now=st["until"] + dt.timedelta(minutes=C["wake_grace_min"] - 1))
        self.assertEqual(woke["state"], "sleeping")  # the reset's margin: not yet a closed window

    def test_a_sleep_it_has_not_woken_from_is_unknown_until_the_process_is_checked(self):
        lines = BUILDING + [SLEEP.format(min=10)]
        st = state(lines, now=dt.datetime(2026, 6, 15, 13, 0, 0))
        self.assertEqual(st["state"], C["unknown_state"])
        self.assertEqual(st["why"], WORDS["reason"]["unknown_sleep"].format(time="11:50"))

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
        self.assertEqual(state([STARTED])["state"], C["unknown_state"])  # an hour on with no session line
        self.assertEqual(state([STARTED], proc=DEAD)["state"], C["exited_state"])
        waiting = state(["2026-06-15 11:00:00 loop started; waiting for [35488]"])
        self.assertEqual(waiting["state"], "waiting")  # however long the other session takes

    def test_a_session_with_no_output_for_too_long_is_quiet(self):
        late = NOW + dt.timedelta(minutes=C["quiet_min"])
        self.assertEqual(state(BUILDING, now=late, proc=ALIVE)["state"], C["quiet_state"])  # 50 min since its line
        self.assertEqual(state(BUILDING, now=late, proc=ALIVE)["quiet_min"], 50)
        heard = late - dt.timedelta(minutes=2)  # the session log was written 2 min ago: it is working
        self.assertEqual(state(BUILDING, now=late, heard=heard, proc=ALIVE)["state"], "building")
        self.assertEqual(state(BUILDING, now=late, heard=heard)["state"], "building")

    def test_live_and_stop_states_are_states_the_config_names(self):
        named = set(C["states"].values()) | {C["never_state"], C["quiet_state"], C["exited_state"],
                                             C["unknown_state"], C["starting_state"]}
        self.assertTrue(set(C["live_states"]) <= named)
        self.assertTrue(set(C["stop_states"]) <= named)
        self.assertTrue(set(C["on_item_states"]) <= named)
        for s in (C["quiet_state"], C["exited_state"], C["unknown_state"]):
            self.assertNotIn(s, C["live_states"])  # these come from the process check, not from a log line
        self.assertNotIn(C["exited_state"], C["stop_states"])  # nothing is left to stop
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


class LivenessStateTest(unittest.TestCase):
    """The log's last line against what the process list said (atrium/ROADMAP.md "Verify loop
    liveness", Codex review 20 Nov 2026): alive, confirmed gone, or not checkable."""

    QUIET = NOW + dt.timedelta(minutes=C["quiet_min"])

    def test_quiet_but_alive_is_still_live_and_start_is_not_safe(self):
        st = state(BUILDING, now=self.QUIET, proc=ALIVE)
        self.assertEqual(st["state"], C["quiet_state"])
        self.assertEqual(st["why"], WORDS["reason"]["alive_quiet"].format(pid=4242))
        self.assertEqual((st["live"], st["startable"]), (True, False))
        self.assertIn(st["state"], C["stop_states"])  # it can still be asked to stop

    def test_quiet_and_gone_is_a_confirmed_unexpected_exit(self):
        st = state(BUILDING, now=self.QUIET, proc=DEAD)
        self.assertEqual(st["state"], C["exited_state"])
        self.assertEqual(st["why"], WORDS["reason"]["exited"].format(time="11:40"))
        self.assertEqual((st["live"], st["startable"]), (False, True))
        soon = state(BUILDING, proc=DEAD)  # no silence has to run out first: the process is gone now
        self.assertEqual(soon["state"], C["exited_state"])

    def test_a_dead_loop_whose_last_line_was_waiting_is_not_live(self):
        lines = ["2026-06-14 09:00:00 loop started; waiting for [35488]"]  # a day ago
        self.assertEqual(C["states"]["waiting"], "waiting")
        dead = state(lines, proc=DEAD)
        self.assertEqual(dead["state"], C["exited_state"])
        self.assertEqual((dead["live"], dead["startable"]), (False, True))
        alive = state(lines, proc=dict(ALIVE, created=dt.datetime(2026, 6, 14, 8, 59, 59)))
        self.assertEqual((alive["state"], alive["live"], alive["why"]), ("waiting", True, ""))
        unknown = state(lines, proc=UNKNOWN)  # long past unknown_after_s and nothing to check it against
        self.assertEqual(unknown["state"], C["unknown_state"])
        self.assertFalse(unknown["startable"])
        fresh = state(lines, now=dt.datetime(2026, 6, 14, 9, 5, 0), proc=UNKNOWN)
        self.assertEqual((fresh["state"], fresh["note"]), ("waiting", WORDS["reason"]["unverified"]))

    def test_sleeping_with_the_process_there_gone_and_unknown(self):
        lines = BUILDING + [SLEEP.format(min=10)]  # due to wake at 11:50
        for proc in (ALIVE, UNKNOWN):
            st = state(lines, now=dt.datetime(2026, 6, 15, 11, 45, 0), proc=proc)
            self.assertEqual((st["state"], st["live"], st["why"]), ("sleeping", True, ""))
        self.assertEqual(state(lines, now=dt.datetime(2026, 6, 15, 11, 45, 0), proc=DEAD)["state"], C["exited_state"])
        late = dt.datetime(2026, 6, 15, 13, 0, 0)
        alive = state(lines, now=late, proc=ALIVE)  # overdue, and nothing is said about why
        self.assertEqual((alive["state"], alive["live"]), ("sleeping", True))
        self.assertEqual(alive["why"], WORDS["reason"]["alive_sleep"].format(time="11:50", pid=4242))
        self.assertEqual(state(lines, now=late, proc=DEAD)["state"], C["exited_state"])
        unknown = state(lines, now=late, proc=UNKNOWN)
        self.assertEqual((unknown["state"], unknown["live"], unknown["startable"]), (C["unknown_state"], True, False))

    def test_a_clean_stop_is_not_an_unexpected_exit(self):
        for line, want in (("STOP file found; stopping", "stopped"), ("roadmap done; stopping", "done"),
                           ("same item not done twice in a row; stopping", "stuck"),
                           ("max_sessions reached; stopping", "stopped"),
                           ("usage limit reached (rc=1); stopping. Restart by hand after the reset.", "limit")):
            for proc in (DEAD, UNKNOWN, None):
                st = state(BUILDING + [f"2026-06-15 11:50:00 {line}"], proc=proc)
                self.assertEqual((st["state"], st["live"], st["startable"], st["note"]), (want, False, True, ""), line)

    def test_a_process_still_there_after_a_stop_line_holds_start_back(self):
        lines = BUILDING + ["2026-06-15 11:50:00 STOP file found; stopping"]
        st = state(lines, proc=ALIVE)
        self.assertEqual((st["state"], st["live"], st["startable"]), ("stopped", True, False))
        self.assertEqual(st["note"], WORDS["reason"]["still_running"].format(pid=4242))
        leaving = state(lines, now=dt.datetime(2026, 6, 15, 11, 50, 5), proc=ALIVE)  # within exit_grace_s
        self.assertEqual((leaving["state"], leaving["live"], leaving["note"]), ("stopped", False, ""))

    def test_a_process_newer_than_the_logs_last_line_is_a_loop_that_has_not_written_yet(self):
        born = dt.datetime(2026, 6, 15, 11, 58, 0)
        for lines in (BUILDING, BUILDING + ["2026-06-15 11:50:00 roadmap done; stopping"]):
            st = state(lines, proc=dict(ALIVE, pid=777, created=born))
            self.assertEqual((st["state"], st["live"], st["startable"]), (C["starting_state"], True, False))
            self.assertEqual(st["why"], WORDS["reason"]["newer"].format(pid=777))
        never = state([], proc=dict(ALIVE, pid=777, created=born))
        self.assertEqual((never["state"], never["live"], never["at"]), (C["starting_state"], True, None))
        self.assertEqual((state([], proc=DEAD)["state"], state([], proc=DEAD)["startable"]), (C["never_state"], True))

    def test_unknown_can_be_made_startable_by_config_only(self):
        c = dict(C, process=dict(C["process"], start_when_unknown=True))
        st = loop.read_state(BUILDING, self.QUIET, c, None, UNKNOWN)
        self.assertEqual((st["state"], st["startable"]), (C["unknown_state"], True))
        self.assertIs(C["process"]["start_when_unknown"], False)

    def test_no_word_claims_a_closed_window_or_a_sleeping_laptop(self):
        said = json.dumps(WORDS).lower()
        for claim in ("window was", "window may", "laptop", "asleep"):
            self.assertNotIn(claim, said)


class ProcessTest(unittest.TestCase):
    """Which process is a project's loop: by what it runs and for which repo, never by pid."""

    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.repo = self.tmp / "demo"
        (self.tmp / "tool" / "tools").mkdir(parents=True)
        self.repo.mkdir()
        self.p = {"key": "demo", "name": "Demo", "repo": str(self.repo)}

    def live(self, procs, p=None):
        return loop.liveness(p or self.p, C, procs)

    def test_the_loops_script_for_this_repo_is_alive_with_its_pid_and_creation_time(self):
        got = self.live([loop_proc(self.tmp / "other", pid=1), loop_proc(self.repo, pid=2)])
        self.assertEqual(got, {"proc": loop.ALIVE, "pid": 2, "created": BORN})

    def test_a_loop_for_another_repo_or_another_program_is_not_this_loop(self):
        others = [loop_proc(self.tmp / "other"),
                  {"pid": 5, "name": "python.exe", "argv": ["python.exe", "-m", "atrium", "live"], "cwd": str(self.repo),
                   "created": BORN},
                  {"pid": 6, "name": "python.exe", "argv": ["python.exe", "notes_on_fable_loop.py.txt"], "cwd": None,
                   "created": BORN}]
        self.assertEqual(self.live(others)["proc"], loop.DEAD)
        self.assertEqual(self.live([])["proc"], loop.DEAD)

    def test_without_the_repo_flag_the_repo_is_the_scripts_own(self):
        own = {"pid": 9, "name": "python.exe", "argv": ["python.exe", "tools\\fable_loop.py", "35488"],
               "cwd": str(self.tmp / "tool"), "created": BORN}
        tool = dict(self.p, repo=str(self.tmp / "tool"))
        self.assertEqual(self.live([own], tool)["proc"], loop.ALIVE)
        self.assertEqual(self.live([own])["proc"], loop.DEAD)  # not the demo repo's loop
        absolute = dict(own, argv=["python.exe", str(self.tmp / "tool" / "tools" / "fable_loop.py")], cwd=None)
        self.assertEqual(self.live([absolute], tool)["proc"], loop.ALIVE)

    def test_a_relative_repo_is_read_from_the_working_directory(self):
        rel = loop_proc("demo", cwd=str(self.tmp))
        self.assertEqual(self.live([rel])["proc"], loop.ALIVE)

    def test_a_reused_pid_is_not_the_loop(self):
        was = self.live([loop_proc(self.repo, pid=4242)])
        self.assertEqual((was["proc"], was["pid"]), (loop.ALIVE, 4242))
        # the loop ended and Windows gave its pid to another program, or to a loop for another repo
        reused = [{"pid": 4242, "name": "python.exe", "argv": ["python.exe", "-m", "http.server"], "cwd": str(self.repo),
                   "created": dt.datetime(2026, 6, 15, 11, 55, 0)}]
        self.assertEqual(self.live(reused)["proc"], loop.DEAD)
        self.assertEqual(self.live([loop_proc(self.tmp / "other", pid=4242)])["proc"], loop.DEAD)
        st = state(BUILDING, proc=self.live(reused))
        self.assertEqual((st["state"], st["startable"]), (C["exited_state"], True))
        # and a new loop that happens to get the old pid is told from the old one by when it was created
        again = self.live([loop_proc(self.repo, pid=4242, created=dt.datetime(2026, 6, 15, 11, 58, 0))])
        self.assertEqual(state(BUILDING, proc=again)["state"], C["starting_state"])

    def test_two_processes_for_one_loop_give_the_older(self):  # a launcher stub and the interpreter it starts
        got = self.live([loop_proc(self.repo, pid=8, created=BORN + dt.timedelta(seconds=1)), loop_proc(self.repo, pid=7)])
        self.assertEqual((got["pid"], got["created"]), (7, BORN))

    def test_no_process_information_is_unknown_not_dead(self):
        self.assertEqual(self.live(None)["proc"], loop.UNKNOWN)
        unread = {"pid": 3, "name": "python.exe", "argv": None, "cwd": None, "created": None}  # not ours to read
        self.assertEqual(self.live([unread])["proc"], loop.UNKNOWN)
        no_cwd = {"pid": 4, "name": "python.exe", "argv": ["python.exe", "tools/fable_loop.py"], "cwd": None, "created": BORN}
        self.assertEqual(self.live([no_cwd])["proc"], loop.UNKNOWN)  # a loop, but for which repo cannot be told
        self.assertEqual(self.live([unread, loop_proc(self.repo)])["proc"], loop.ALIVE)  # found is found

    def test_psutil_is_asked_only_about_interpreters_and_a_process_it_cannot_read_stays_unread(self):
        class Error(Exception):
            pass

        class NoSuchProcess(Error):
            pass

        class P:
            def __init__(self, pid, name, argv=None, fail=None):
                self.pid, self.info, self.argv, self.fail = pid, {"name": name}, argv, fail

            def cmdline(self):
                if self.fail:
                    raise self.fail
                return self.argv

            def create_time(self):
                return BORN.timestamp()

            def cwd(self):
                return "C:/work"

        fake = mock.Mock(Error=Error, NoSuchProcess=NoSuchProcess)
        fake.process_iter.return_value = [P(1, "notepad.exe", fail=AssertionError("not an interpreter: not asked")),
                                          P(2, "python.exe", ["python.exe", "x.py"]), P(3, "pythonw.exe", fail=Error()),
                                          P(4, "python.exe", fail=NoSuchProcess()), P(5, None)]
        with mock.patch.dict("sys.modules", {"psutil": fake}):
            got = loop._from_psutil(C["process"])
        self.assertEqual(fake.process_iter.call_args.args, (["name"],))
        self.assertEqual([(g["pid"], g["argv"], g["created"]) for g in got],
                         [(2, ["python.exe", "x.py"], BORN), (3, None, None)])
        with mock.patch.dict("sys.modules", {"psutil": None}):  # not installed
            self.assertIsNone(loop._from_psutil(C["process"]))

    def test_the_configs_command_is_the_second_source(self):
        rows = [{"pid": 2, "name": "python.exe", "created": "2026-06-15T10:59:59",
                 "cmdline": f'"C:\\Program Files\\Py\\python.exe" -u tools\\fable_loop.py --repo "{self.repo}"'},
                {"pid": 3, "name": "python.exe", "cmdline": None, "created": "?"},
                {"pid": 4, "name": "pwsh.exe", "cmdline": "pwsh", "created": "2026-06-15T10:59:59"}]
        done = mock.Mock(returncode=0, stdout=json.dumps(rows))
        with mock.patch.object(loop.shutil, "which", return_value="C:/ps.exe"), \
                mock.patch.object(loop.subprocess, "run", return_value=done) as run:
            got = loop._from_command(C["process"])
            self.assertEqual(run.call_args.args[0][1:], C["process"]["command"]["argv"][1:])
            self.assertEqual(run.call_args.kwargs["timeout"], C["process"]["command"]["timeout_s"])
            self.assertEqual([g["pid"] for g in got], [2, 3])
            self.assertEqual(got[0]["argv"][0], "C:\\Program Files\\Py\\python.exe")
            self.assertEqual(self.live(got)["proc"], loop.ALIVE)
            self.assertEqual(self.live(got[1:])["proc"], loop.UNKNOWN)  # a command line it could not read
            done.stdout = json.dumps(rows[0])  # PowerShell prints one row as an object, none as nothing
            self.assertEqual(len(loop._from_command(C["process"])), 1)
            done.stdout = ""
            self.assertEqual(loop._from_command(C["process"]), [])
            done.returncode = 1
            self.assertIsNone(loop._from_command(C["process"]))
        with mock.patch.object(loop.shutil, "which", return_value=None):
            self.assertIsNone(loop._from_command(C["process"]))

    def test_sources_are_tried_in_order_and_none_answering_is_no_information(self):
        boom = mock.Mock(side_effect=RuntimeError("no"))
        with mock.patch.dict(loop.SOURCES, {"psutil": boom, "command": lambda pc: [loop_proc(self.repo)]}):
            self.assertEqual(len(loop._scan(C["process"])), 1)
        with mock.patch.dict(loop.SOURCES, {"psutil": boom, "command": lambda pc: None}):
            self.assertIsNone(loop._scan(C["process"]))
        self.assertEqual(set(C["process"]["sources"]), set(loop.SOURCES))

    def test_the_list_is_kept_for_a_while_but_read_again_for_a_button_or_a_newer_log(self):
        import time
        with mock.patch.object(loop, "_scan", return_value=[]) as scan, mock.patch.dict(loop._SEEN, {"at": None, "procs": None}):
            loop.processes(C)
            loop.processes(C)
            self.assertEqual(scan.call_count, 1)
            loop.processes(C, newer_than=time.time() - 3600)  # an old log: the kept list will do
            self.assertEqual(scan.call_count, 1)
            loop.processes(C, fresh=True)
            self.assertEqual(scan.call_count, 2)
            loop.processes(C, newer_than=time.time() + 1)  # the log was written after the list was read
            self.assertEqual(scan.call_count, 3)
            loop._SEEN["at"] -= C["process"]["cache_s"] + 1
            loop.processes(C)
            self.assertEqual(scan.call_count, 4)


class Base(BoardBase):
    def setUp(self):
        super().setUp()
        w(self.review, "state.json", json.dumps({"tasks": {}, "days": {}, "lanes": {}}))
        self.repo = self.tmp / "demo"
        self.dir = self.repo / C["dir"]
        self.repo.mkdir()
        self.procs = [loop_proc(self.repo)]  # the process list: this repo's loop is running (None: no list)
        self.asked, self.newer = [], []
        seen = mock.patch.object(loop, "processes", side_effect=self._processes)  # never the real processes
        seen.start()
        self.addCleanup(seen.stop)
        self.trees = None  # what git says of the repo's worktrees (None: git cannot say); never the real git
        trees = mock.patch.object(loop, "_git_worktrees", side_effect=lambda repo, wc: self.trees)
        trees.start()
        self.addCleanup(trees.stop)
        loop._TREES.clear()
        self.addCleanup(loop._TREES.clear)
        loop._PENDING.clear()  # a Start one test launched is not pending in the next
        self.addCleanup(loop._PENDING.clear)

    def _processes(self, c, fresh=False, newer_than=None):
        self.asked.append(fresh)
        self.newer.append(newer_than)
        return self.procs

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
        self.procs = []
        self.loops(self.demo())
        card = self.card()
        self.assertIn(f'<span class="sd {C["state_class"]["stuck"]}"></span>{WORDS["state"]["stuck"]}</span>', card)
        self.assertIn(f'<span class="k">{WORDS["why"]}</span><span class="x">{html.escape(WORDS["reason"]["stuck"])}</span>', card)

    def test_roadmap_done_and_one_session_today(self):
        self.log(["2026-06-15 09:00:00 loop started; waiting for nothing", f"2026-06-15 09:00:00 session 1: {ITEM_A}",
                  "2026-06-15 09:30:00 session 1 ended rc=0; item done", "2026-06-15 09:30:20 roadmap done; stopping"])
        self.procs = []
        self.loops(self.demo())
        card = self.card()
        self.assertIn(WORDS["state"]["done"], card)
        self.assertIn(WORDS["sessions_one"], card)
        self.assertIn(html.escape(WORDS["last_line"].format(time="09:30")), card)

    def test_a_repo_with_no_loop_log_says_never_run_and_where_the_log_would_be(self):
        self.procs = []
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
        d = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["board"]["loop"]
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

    def __init__(self, code=None, pid=5151):
        self.code, self.pid = code, pid

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("loop", timeout)
        return self.code

    def poll(self):
        return self.code


class ButtonBase(Base):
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
        self.procs = []  # and its process is gone


class ButtonsTest(ButtonBase):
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
        self.procs = [loop_proc(self.repo)]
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

    def test_start_is_refused_for_a_quiet_loop_whose_process_is_alive(self):
        self.buttons(True)
        self.log(BUILDING)  # its last line is 20 min old and there is no session log: nothing heard
        self.loops(self.demo(), quiet_min=5)
        card = self.card()
        self.assertIn(html.escape(WORDS["state"]["quiet"].format(min=20)), card)
        self.assertIn(html.escape(WORDS["reason"]["alive_quiet"].format(pid=4242)), card)
        self.assertNotIn('data-loop-act="start"', card)
        self.assertIn('data-loop-act="stop"', card)
        out = self.act("start")
        self.assertEqual(out, {"ok": False, "said": WORDS["running"].format(name="Demo project")})
        self.assertEqual(self.started, [])
        self.assertIs(self.asked[-1], True)  # the button reads the processes afresh, the card may use the kept list
        self.assertIn(False, self.asked)

    def test_a_loop_that_exited_unexpectedly_says_so_and_can_be_started(self):
        self.buttons(True)
        self.log(BUILDING)
        self.procs = []  # every process could be read and none is this loop
        self.loops(self.demo())
        card = self.card()
        self.assertIn(f'<span class="sd {C["state_class"]["exited"]}"></span>{WORDS["state"]["exited"]}</span>', card)
        self.assertIn(html.escape(WORDS["reason"]["exited"].format(time="11:40")), card)
        self.assertIn(f'<span class="k">{WORDS["last_item"]}</span>', card)  # not "Building now"
        self.assertNotIn(f'<span class="k">{WORDS["item"]}</span>', card)
        self.assertIn('data-loop-act="start"', card)
        self.assertNotIn('data-loop-act="stop"', card)
        self.assertTrue(self.act("start")["ok"])
        self.assertEqual(len(self.started), 1)

    def test_with_no_process_information_start_is_held_back_and_the_card_says_unknown(self):
        self.buttons(True)
        self.log(BUILDING)
        self.procs = None
        self.loops(self.demo())
        card = self.card()  # nothing overdue yet: the log's word, marked as not checked
        self.assertIn(WORDS["state"]["building"], card)
        self.assertIn(html.escape(WORDS["reason"]["unverified"]), card)
        self.assertNotIn('data-loop-act="start"', card)
        self.loops(self.demo(), quiet_min=5)
        card = self.card()
        self.assertIn(f'<span class="sd {C["state_class"]["unknown"]}"></span>{WORDS["state"]["unknown"]}</span>', card)
        self.assertIn(html.escape(WORDS["reason"]["unknown_quiet"].format(min=20)), card)
        self.assertNotIn(WORDS["state"]["stopped"], card)
        self.assertNotIn('data-loop-act="start"', card)
        self.assertIn('data-loop-act="stop"', card)  # writing the STOP file is safe either way
        out = self.act("start")
        self.assertEqual(out, {"ok": False, "said": WORDS["not_verified"].format(name="Demo project")})
        self.assertEqual(self.started, [])
        self.edit(lambda live: live["board"]["loop"]["process"].update(start_when_unknown=True))
        self.assertIn('data-loop-act="start"', self.card())
        self.assertTrue(self.act("start")["ok"])

    def test_a_cleanly_stopped_loop_starts_even_with_no_process_information(self):
        self.buttons(True)
        self.stopped()
        self.procs = None
        self.loops(self.demo())
        self.assertIn('data-loop-act="start"', self.card())
        self.assertTrue(self.act("start")["ok"])

    def test_a_process_left_after_the_stop_line_holds_start_back(self):
        self.buttons(True)
        self.stopped()
        self.procs = [loop_proc(self.repo)]
        self.loops(self.demo())
        card = self.card()
        self.assertIn(html.escape(WORDS["reason"]["still_running"].format(pid=4242)), card)
        self.assertNotIn('data-loop-act="start"', card)
        self.assertFalse(self.act("start")["ok"])
        self.assertEqual(self.started, [])

    def test_a_loop_process_with_no_log_yet_is_starting(self):
        self.buttons(True)
        self.loops(self.demo())
        card = self.card()
        self.assertIn(WORDS["state"][C["starting_state"]], card)
        self.assertIn(html.escape(WORDS["reason"]["newer"].format(pid=4242)), card)
        self.assertNotIn('data-loop-act="start"', card)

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


class SerializeTest(ButtonBase):
    """"Serialize loop controls" (Codex review, 20 Nov 2026): one press per repo at a time, a Start
    pending until its loop shows, a STOP file put back when the launch fails."""

    def setUp(self):
        super().setUp()
        self.buttons(True)
        self.stopped()
        self.loops(self.demo())
        self.gate, self.inside = threading.Event(), threading.Event()
        self.held = False  # popen waits on the gate (a slow launch) while True

    def popen(self, argv, **kw):
        if self.held:
            self.inside.set()
            self.assertTrue(self.gate.wait(10))
        return super().popen(argv, **kw)

    def press(self, action):
        """act() on a thread: (the thread, a dict its answer lands in)."""
        out = {}
        t = threading.Thread(target=lambda: out.update(self.act(action)), daemon=True)
        t.start()
        return t, out

    def test_two_starts_at_once_launch_one_loop(self):
        self.held = True
        a, first = self.press("start")
        self.assertTrue(self.inside.wait(10))  # the first is launching
        b, second = self.press("start")
        b.join(0.3)
        self.assertTrue(b.is_alive())  # the second waits its turn
        self.gate.set()
        a.join(10), b.join(10)
        self.assertEqual(len(self.started), 1)
        self.assertTrue(first["ok"])
        self.assertEqual(second, {"ok": False, "said": WORDS["launching"].format(name="Demo project", time="12:00")})

    def test_a_stop_during_a_start_waits_for_it_and_then_stands(self):
        w(self.dir, C["stop_file"], "old stop\n")
        self.held = True
        a, started = self.press("start")
        self.assertTrue(self.inside.wait(10))
        b, stopped = self.press("stop")
        b.join(0.3)
        self.assertTrue(b.is_alive())
        self.assertFalse((self.dir / C["stop_file"]).exists())  # Start has the old one out of the way
        self.gate.set()
        a.join(10), b.join(10)
        self.assertEqual(started["said"], WORDS["started_cleared"].format(name="Demo project"))
        self.assertEqual(stopped["said"], WORDS["stopped"].format(name="Demo project"))
        self.assertTrue((self.dir / C["stop_file"]).exists())  # the new loop reads it and stops
        card = self.card()
        self.assertIn(WORDS["state"][C["starting_state"]], card)
        self.assertIn(html.escape(WORDS["stop_pending"]), card)
        self.assertNotIn('data-loop-act="start"', card)

    def test_a_start_whose_loop_has_not_shown_yet_is_pending(self):
        self.assertTrue(self.act("start")["ok"])
        card = self.card()  # the process list does not show it yet and the log still ends with the stop line
        self.assertIn(f'<span class="sd {C["state_class"]["starting"]}"></span>{WORDS["state"]["starting"]}</span>', card)
        self.assertIn(html.escape(WORDS["reason"]["launching"].format(time="12:00", pid=5151)), card)
        self.assertNotIn(WORDS["state"]["stopped"], card)
        self.assertNotIn('data-loop-act="start"', card)
        self.assertIn('data-loop-act="stop"', card)
        again = self.act("start")
        self.assertEqual(again, {"ok": False, "said": WORDS["launching"].format(name="Demo project", time="12:00")})
        self.assertEqual(len(self.started), 1)
        self.procs = [loop_proc(self.repo, pid=5151, created=NOW)]  # now it shows: ownership established
        card = self.card()
        self.assertIn(html.escape(WORDS["reason"]["newer"].format(pid=5151)), card)
        self.assertEqual(loop._PENDING, {})
        self.assertFalse(self.act("start")["ok"])  # and the process, not the record, holds Start back

    def test_a_pending_start_reads_the_process_list_again_once(self):
        self.assertTrue(self.act("start")["ok"])
        rec = next(iter(loop._PENDING.values()))
        loop.status(self.demo(), loop.cfg(), NOW)
        self.assertGreaterEqual(self.newer[-1], rec["t"])  # a list kept from before the launch is read again

    def test_a_pending_start_ends_when_its_command_exits_or_its_time_runs_out(self):
        self.assertTrue(self.act("start")["ok"])
        rec = next(iter(loop._PENDING.values()))
        rec["proc"].code = 1  # it ran a moment, then exited
        card = self.card()
        self.assertIn(WORDS["state"]["stopped"], card)
        self.assertIn('data-loop-act="start"', card)
        self.assertEqual(loop._PENDING, {})
        self.assertTrue(self.act("start")["ok"])
        next(iter(loop._PENDING.values()))["t"] -= C["buttons"]["pending_s"] + 1
        self.assertIn('data-loop-act="start"', self.card())
        self.assertEqual(loop._PENDING, {})

    def test_a_launch_that_fails_puts_the_stop_file_back(self):
        stop = self.dir / C["stop_file"]
        w(self.dir, C["stop_file"], "stop asked for at 11:59\n")
        self.exit_code = 2
        out = self.act("start")
        self.assertEqual(out, {"ok": False, "said": WORDS["exited_kept"].format(name="Demo project", code=2)})
        self.assertEqual(stop.read_text(encoding="utf-8"), "stop asked for at 11:59\n")
        self.assertEqual(loop._PENDING, {})
        self.exit_code = None
        self.popen = mock.Mock(side_effect=OSError("cannot launch"))
        with self.assertRaises(RuntimeError):
            self.act("start")
        self.assertEqual(stop.read_text(encoding="utf-8"), "stop asked for at 11:59\n")

    def test_the_command_and_its_folder_are_checked_before_the_stop_file_is_touched(self):
        stop = self.dir / C["stop_file"]
        w(self.dir, C["stop_file"], "stop\n")
        with mock.patch.object(loop.shutil, "which", return_value=None), self.assertRaises(RuntimeError):
            self.act("start")
        self.assertTrue(stop.exists())
        self.loops(self.demo(start={"argv": ["python", "tools/fable_loop.py"], "cwd": str(self.tmp / "gone")}))
        with self.assertRaises(RuntimeError) as err:
            self.act("start")
        self.assertIn("gone", str(err.exception))
        self.assertTrue(stop.exists())
        self.assertEqual(self.started, [])

    def test_two_keys_for_one_repo_share_one_lock(self):
        self.loops(self.demo(), self.demo(key="again", name="Same repo", repo=str(self.repo) + "/."))
        c = loop.cfg()
        self.assertEqual(loop.repo_key(c["projects"][0]), loop.repo_key(c["projects"][1]))
        self.assertTrue(self.act("start")["ok"])
        self.assertFalse(self.act("start", key="again")["ok"])  # the first one's Start is pending for both
        self.assertEqual(len(self.started), 1)

    def test_a_press_that_waits_too_long_says_so(self):
        self.edit(lambda live: live["board"]["loop"]["buttons"].update(lock_wait_s=0.05))
        key = loop.repo_key(self.demo())
        lock = loop._LOCKS.setdefault(key, threading.Lock())
        with lock:
            out = self.act("stop")
        self.assertEqual(out, {"ok": False, "said": WORDS["busy_server"].format(name="Demo project")})
        self.assertFalse((self.dir / C["stop_file"]).exists())


NODE = shutil.which("node")
# app.js run under node with just enough of a page for the Loop card's buttons: a row's two
# buttons and its said line, a fetch the test answers when it likes, and a redraw while it waits.
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const listeners = {}, rows = [];
let answer = null, posts = 0;
const el = (ds, text) => ({dataset: ds, textContent: text, disabled: false, attrs: {},
  setAttribute(k, v) { this.attrs[k] = v; }, closest(sel) { return sel === "button[data-loop-act]" && this.dataset.loopAct ? this : null; }});
function redraw() {  // the board's HTML replaced: new, enabled buttons, then draw()'s said()
  rows.length = 0;
  rows.push(el({loopAct: "start", loopKey: "demo"}, "Start"), el({loopAct: "stop", loopKey: "demo"}, "Stop"));
  rows.said = el({loopSaid: "demo"}, "");
  ctx.said();
}
const document = {hidden: true, documentElement: {style: {setProperty() {}, removeProperty() {}}, dataset: {}},
  addEventListener(t, f) { (listeners[t] = listeners[t] || []).push(f); },
  getElementById() { return null; },
  querySelectorAll(sel) { return sel === "[data-loop-said]" ? [rows.said] : sel === "button[data-loop-act]" ? rows : []; }};
const ctx = vm.createContext({document, location: {search: ""}, URLSearchParams, console, setTimeout, clearTimeout,
  matchMedia: () => ({matches: false, addEventListener() {}}), addEventListener() {}, confirm: () => true,
  localStorage: {getItem() { return null; }, setItem() {}}, Date, JSON, Promise, String, Object, Math,
  fetch(url, opt) {
    if (opt && opt.method === "POST") { posts++; return new Promise(res => { answer = res; }); }
    return Promise.resolve({ok: false, text: () => Promise.resolve("no data in this test")});
  }});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
vm.runInContext("D = {loop: {http_path: '/loop', token: 't', said_s: 90, words: JSON.parse(" +
  JSON.stringify(process.argv[3]) + ")}}", ctx);
ctx.said = vm.runInContext("said", ctx);
const click = b => listeners.click.filter(f => String(f).includes("data-loop-act")).forEach(f => f({target: b}));  // the Loop card's handler
const state = () => ({disabled: rows.map(b => b.disabled), busy: rows.map(b => b.attrs["aria-busy"]), said: rows.said.textContent});
(async () => {
  const out = {};
  redraw();
  click(rows[0]);
  out.pressed = state();
  click(rows[0]); click(rows[1]);  // more presses while it is out
  redraw();  // an update arrives while the request is out
  out.redrawn = state();
  out.posts = posts;
  answer({ok: true, json: () => Promise.resolve({ok: true, said: "Started it"})});
  for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r));  // turns, not 0 ms timers (test_fresh's LATE)
  out.answered = state();
  redraw();
  out.after = state();
  console.log(JSON.stringify(out));
})();
"""


@unittest.skipUnless(NODE, "node is not on PATH")
class PageButtonsTest(unittest.TestCase):
    def test_a_pressed_rows_buttons_stay_disabled_across_a_redraw_until_the_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "harness.js"
            script.write_text(HARNESS, encoding="utf-8")
            run = subprocess.run([NODE, str(script), str(PAGE / "app.js"),
                                  json.dumps({k: WORDS[k] for k in C["buttons"]["page_words"]})],
                                 capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout.strip().splitlines()[-1])
        busy = WORDS["busy"].format(action=WORDS["start"])
        for when in ("pressed", "redrawn"):
            self.assertEqual(out[when], {"disabled": [True, True], "busy": ["true", "true"], "said": busy}, when)
        self.assertEqual(out["posts"], 1)  # one press out at a time
        for when in ("answered", "after"):
            self.assertEqual(out[when], {"disabled": [False, False], "busy": ["false", "false"], "said": "Started it"}, when)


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
