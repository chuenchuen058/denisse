"""python -m unittest atrium.test_upkeep -v

Atrium keeps its own data fresh (atrium/ROADMAP.md, Chuen 25 Nov 2026: "I want it automated"):
while the live hub runs it runs the snapshot step on an interval and restarts itself when its
own code on disk is newer (atrium/upkeep.py). Here, with a fake clock and fake processes: the
snapshot on schedule, its failure and its timeout, not in game mode; a restart for newer code
through a real hub (only after the code holds still, only once no write is in flight, never
into code that does not load); no restart loop (the guard counts across processes, and a
failed start waits); the page line saying each of these; and a real browser tab that comes
back by itself to the new hub. Temp .review, temp vault, temp module files; loopback only."""
import datetime as dt
import json
import sys
import threading
import time
from pathlib import Path
from unittest import mock

from atrium import conf
from atrium.test_backend import Base as BackendBase, JS

UP = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["upkeep"]
SNAP, REL, W = UP["snapshot"], UP["relaunch"], UP["words"]
NOW = dt.datetime.now().replace(microsecond=0)  # the page line reads the real clock (live.Hub.stamp)


class Clock:
    def __init__(self, t=1000.0, now=NOW):
        self.t, self.wall = t, now

    def __call__(self):
        return self.t

    def now(self):
        return self.wall

    def step(self, s):
        self.t += s
        self.wall += dt.timedelta(seconds=s)


class Proc:
    """A stand-in snapshot process: running until .code is set."""

    def __init__(self):
        self.code, self.killed = None, False

    def poll(self):
        return self.code

    def kill(self):
        self.killed, self.code = True, 1

    def wait(self, timeout=None):
        return self.code


class Base(BackendBase):
    def setUp(self):
        super().setUp()
        from atrium import upkeep
        self.upkeep = upkeep
        self.clock = Clock()
        self.procs = []

    def popen(self, argv, **kw):
        p = Proc()
        p.argv, p.kw = argv, kw
        self.procs.append(p)
        return p

    def make(self, server=None, check=lambda changed, c: None, gamemode=lambda: False):
        return self.upkeep.Upkeep(server or mock.Mock(RequestHandlerClass=mock.Mock(hub=mock.Mock(code=None))),
                                  clock=self.clock, now=self.clock.now, popen=self.popen,
                                  check=check, gamemode=gamemode)

    def log(self):
        return self.upkeep.read()

    def no_snapshot(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["upkeep"] = {"snapshot": {"on": False}}  # the restart alone (SnapshotTest has the snapshot)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")


class SnapshotTest(Base):
    def test_snapshot_runs_on_its_interval(self):
        up = self.make()
        up.tick()
        self.assertEqual(self.procs, [])  # not straight at start
        self.clock.step(SNAP["first_after_s"])
        up.tick()
        self.assertEqual(len(self.procs), 1)
        p = self.procs[0]
        self.assertEqual(p.argv, [sys.executable, *SNAP["argv"]])
        self.assertEqual(p.kw["cwd"], str(self.upkeep.REPO))
        self.clock.step(30)
        up.tick()
        self.assertEqual(len(self.procs), 1)  # still running: not a second one
        p.code = 0
        up.tick()
        finished = self.clock.now()  # the line says when the data was refreshed: when it finished
        self.assertEqual([(e["kind"], e["ok"]) for e in self.log()], [("snapshot", True)])
        self.clock.step(SNAP["every_s"] - 30 - 1)
        up.tick()
        self.assertEqual(len(self.procs), 1)  # every_s counts from when it started
        self.clock.step(1)
        up.tick()
        self.assertEqual(len(self.procs), 2)
        v = self.upkeep.view(now=self.clock.now())
        self.assertEqual(v["text"], W["join"] + W["snapshot_ok"].format(time=finished.strftime(UP["time_format"])))
        self.assertFalse(v["warn"])

    def test_a_failed_snapshot_says_why(self):
        up = self.make()
        self.clock.step(SNAP["first_after_s"])
        up.tick()
        (self.review / UP["log"]["err_file"]).write_text("Traceback\nKeyError: 'paths'\n", encoding="utf-8")
        self.procs[0].code = 1
        up.tick()
        e = self.log()[-1]
        self.assertEqual((e["ok"], e["why"]), (False, "KeyError: 'paths'"))
        v = self.upkeep.view(now=self.clock.now())
        self.assertIn("KeyError: 'paths'", v["text"])
        self.assertTrue(v["warn"])

    def test_a_snapshot_past_its_timeout_is_stopped(self):
        up = self.make()
        self.clock.step(SNAP["first_after_s"])
        up.tick()
        self.clock.step(SNAP["timeout_s"])
        up.tick()
        self.assertTrue(self.procs[0].killed)
        self.assertEqual(self.log()[-1]["why"], W["timeout"].format(s=SNAP["timeout_s"]))

    def test_not_while_game_mode_is_on_then_as_soon_as_it_ends(self):
        gm = [True]
        up = self.make(gamemode=lambda: gm[0])
        self.clock.step(SNAP["first_after_s"] + 5)
        up.tick()
        self.assertEqual(self.procs, [])
        gm[0] = False
        up.tick()
        self.assertEqual(len(self.procs), 1)

    def test_a_snapshot_that_cannot_start_is_logged_and_tried_next_interval(self):
        up = self.make()
        up.popen = mock.Mock(side_effect=OSError("no python"))
        self.clock.step(SNAP["first_after_s"])
        up.tick()
        up.tick()
        self.assertEqual(up.popen.call_count, 1)
        self.assertFalse(self.log()[-1]["ok"])
        self.clock.step(SNAP["every_s"])
        up.tick()
        self.assertEqual(up.popen.call_count, 2)

    def test_off_does_nothing(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["upkeep"] = {"on": False}
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        up = self.make()
        self.clock.step(SNAP["first_after_s"] + SNAP["every_s"])
        up.tick()
        self.assertEqual(self.procs, [])
        self.assertEqual(self.upkeep.view()["text"], "")


class RelaunchTest(Base):
    """A real hub serving, run as live.serve runs it; the new process is a mock."""

    def setUp(self):
        super().setUp()
        self.no_snapshot()

    def running(self):
        srv = self.live.make_server()
        popen = mock.Mock()
        done = {}
        t = threading.Thread(target=lambda: done.setdefault("again", self.live.run(srv, popen=popen)), daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), t.join(5)) if t.is_alive() else None)
        argv = mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live", "--open"], create=True)
        argv.start()
        self.addCleanup(argv.stop)
        return srv, popen, t, done

    def settle(self, up):
        up.tick()  # sees the change
        self.clock.step(REL["settle_s"])
        up.tick()

    def test_newer_code_restarts_the_hub_once_it_holds_still(self):
        p = self.module()
        srv, popen, t, done = self.running()
        up = self.make(srv)
        up.tick()
        popen.assert_not_called()  # nothing changed
        self.change(p)
        up.tick()
        self.clock.step(REL["settle_s"] - 1)
        up.tick()
        self.assertTrue(t.is_alive())  # changed, but not held still for settle_s yet
        self.clock.step(1)
        up.tick()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertTrue(done["again"])
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0], [sys.executable, "-m", "atrium", "live"])
        e = self.log()[-1]
        self.assertEqual((e["kind"], e["ok"], e["began"]), ("relaunch", True, True))
        self.assertIn(p.name, e["files"])
        # the new hub's page says it restarted, and for what
        v = self.upkeep.view(now=self.clock.now())
        # its own time: the clock stepped settle_s on from NOW, which can cross into the next minute
        at = dt.datetime.fromisoformat(e["at"]).strftime(UP["time_format"])
        self.assertIn(W["relaunched"].format(time=at, files=e["files"]), v["text"])

    def test_a_file_still_being_written_restarts_nothing(self):
        p = self.module()
        srv, popen, t, _ = self.running()
        up = self.make(srv)
        for i in range(4):
            self.change(p, f"X = {i + 3}\n")
            up.tick()
            self.clock.step(REL["settle_s"] / 2)
        self.assertTrue(t.is_alive())
        popen.assert_not_called()

    def test_waits_while_a_write_is_in_flight_or_a_loop_control_is_pending(self):
        p = self.module()
        srv, popen, t, _ = self.running()
        up = self.make(srv)
        self.change(p)
        srv.inflight = 1
        self.settle(up)
        self.assertTrue(t.is_alive())
        srv.inflight = 0
        from atrium import loop
        with mock.patch.object(loop, "controls_busy", return_value=True):
            up.tick()
        self.assertTrue(t.is_alive())
        self.assertEqual(self.log(), [])
        up.tick()  # both cleared: now
        t.join(10)
        self.assertFalse(t.is_alive())
        popen.assert_called_once()

    def test_new_code_that_does_not_load_is_not_restarted_into(self):
        p = self.module()
        srv, popen, t, _ = self.running()
        up = self.make(srv, check=lambda changed, c: "SyntaxError line 3")
        self.change(p)
        self.settle(up)
        self.assertTrue(t.is_alive())
        e = self.log()[-1]
        self.assertEqual((e["ok"], e["began"]), (False, False))
        self.assertIn("SyntaxError line 3", e["why"])
        self.assertTrue(self.upkeep.view(now=self.clock.now())["warn"])
        n = len(self.log())
        self.clock.step(REL["retry_after_s"] - 1)
        up.tick()
        self.assertEqual(len(self.log()), n)  # not tried again until retry_after_s
        self.clock.step(1)
        up.tick()
        self.assertEqual(len(self.log()), n + 1)
        popen.assert_not_called()

    def test_preflight_compiles_each_changed_file_and_imports_in_a_fresh_process(self):
        c = self.upkeep.cfg()
        bad = self.code / "broken.py"
        bad.write_text("def x(:\n", encoding="utf-8")
        run = mock.Mock()
        self.assertIn("SyntaxError", self.upkeep.preflight([str(bad)], c, run=run))
        run.assert_not_called()  # a file that does not compile: no process needed
        good = self.code / "fine.py"
        good.write_text("X = 1\n", encoding="utf-8")
        run.return_value = mock.Mock(returncode=0, stderr=b"")
        self.assertIsNone(self.upkeep.preflight([str(good)], c, run=run))
        self.assertEqual(run.call_args[0][0], [sys.executable, *REL["check_argv"]])
        run.return_value = mock.Mock(returncode=1, stderr=b"Traceback\nImportError: no name 'y'\n")
        self.assertEqual(self.upkeep.preflight([str(good)], c, run=run), "ImportError: no name 'y'")
        # and for real: the shipped check imports the hub in a fresh process
        self.assertIsNone(self.upkeep.preflight([str(good)], c))

    def test_no_restart_loop_the_guard_counts_across_processes(self):
        # max restarts already began within window_s, by earlier runs of the hub (the log)
        for i in range(REL["max"]):
            self.upkeep.record({"at": (NOW - dt.timedelta(minutes=i + 1)).isoformat(), "kind": "relaunch",
                                "ok": True, "began": True, "files": "atrium/x.py"})
        p = self.module()
        srv, popen, t, _ = self.running()
        up = self.make(srv)
        self.change(p)
        self.settle(up)
        up.tick()
        self.assertTrue(t.is_alive())
        popen.assert_not_called()
        v = self.upkeep.view(stale=True, now=self.clock.now())
        self.assertIn(W["paused"].format(n=REL["max"], min=round(REL["window_s"] / 60)), v["text"])
        self.assertTrue(v["warn"])
        # once the oldest has left the window, one more is allowed
        self.clock.step(REL["window_s"] - 60 + 1)
        up.tick()
        t.join(10)
        self.assertFalse(t.is_alive())
        popen.assert_called_once()

    def test_a_restart_that_fails_to_start_serves_on_and_does_not_loop(self):
        """live.serve itself: the new process cannot start; the same hub serves on, says so,
        and waits retry_after_s before the next try, and stops trying after max."""
        p = self.module()
        made = {}
        real_start = self.upkeep.Upkeep.start

        def start(up):  # serve's Upkeep, on this test's clock, ticked by hand instead of a thread
            up.clock, up.now, up.check = self.clock, self.clock.now, (lambda changed, c: None)
            made["up"] = up
            return up
        from atrium import backend
        real_relaunch = backend.relaunch

        def relaunch(srv, **_k):  # the real one, with a start that fails (never a real process)
            return real_relaunch(srv, popen=mock.Mock(side_effect=OSError("cannot start")))
        with mock.patch.object(self.upkeep.Upkeep, "start", start), \
                mock.patch.object(backend, "relaunch", relaunch), \
                mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live"], create=True), \
                mock.patch.object(self.live.usage_ledger, "background"), \
                mock.patch.object(self.live.cursors, "background"), \
                mock.patch.object(self.live.markets_job, "tick"), \
                mock.patch.dict(self.live.markets_job._STARTED, clear=True), \
                mock.patch("builtins.print"):
            # serve starts the Markets job's thread too: never a real snapshot from here (tick is
            # faked), and none left behind for the tests after this one (checked below)
            done = {}
            t = threading.Thread(target=lambda: done.setdefault("rc", self.live.serve()), daemon=True)
            t.start()
            for _ in range(100):
                if "up" in made:
                    break
                time.sleep(0.05)
            up = made["up"]
            first = up.server
            hub = first.RequestHandlerClass.hub
            self.change(p)
            self.settle(up)
            for _ in range(100):  # serve made a new server after the failed start
                if up.server is not first:
                    break
                time.sleep(0.05)
            self.assertIsNot(up.server, first)
            self.assertIs(up.server.RequestHandlerClass.hub, hub)  # the same hub: still says stale
            self.assertTrue(hub.stamp()["code"]["stale"])
            self.assertEqual(up.server.server_address, first.server_address)
            self.assertEqual([(e["ok"], e["began"]) for e in self.log()], [(True, True), (False, False)])
            self.assertIn("cannot start", self.log()[-1]["why"])
            self.assertIn(W["relaunch_failed"].split("{")[0].strip(), hub.stamp()["upkeep"])
            self.assertTrue(hub.stamp()["upkeep_warn"])
            self.assertEqual(self.data(up.server)["fresh"]["upkeep"], hub.stamp()["upkeep"])
            self.clock.step(REL["retry_after_s"] - 1)
            up.tick()
            self.assertEqual(len(self.log()), 2)  # waits retry_after_s
            began = [self.clock.now()]
            for _ in range(REL["max"] + 2):  # each later try fails too: never faster than the guard
                self.clock.step(REL["retry_after_s"])
                srv_was = up.server
                n = len(self.log())
                up.tick()
                if any(e.get("began") for e in self.log()[n:]):
                    began.append(self.clock.now())
                    for _ in range(100):
                        if up.server is not srv_was:
                            break
                        time.sleep(0.05)
                self.assertLessEqual(self.upkeep.restarts(self.log(), self.clock.now(), self.upkeep.cfg()), REL["max"])
            gaps = [(b - a).total_seconds() for a, b in zip(began, began[1:])]
            self.assertTrue(gaps and min(gaps) >= REL["retry_after_s"], gaps)
            self.assertTrue(t.is_alive())  # the hub serves on
            job = self.live.markets_job._STARTED.get("thread")
            self.assertTrue(job is not None and job.is_alive())  # the hub's own Markets job ran with it
            up.server.shutdown()  # no restart asked: serve returns
            t.join(10)
            job.join(10)
            self.assertFalse(job.is_alive())  # and ended with it: no thread outlives the hub
        self.assertEqual(done.get("rc"), 0)
        self.assertIs(self.upkeep.Upkeep.start, real_start)


class PageTest(Base):
    def test_the_page_line_shows_the_upkeep_and_has_no_words_of_its_own(self):
        stamp = JS.split("function stamp()")[1].split("\n}\n")[0]
        self.assertIn("f.upkeep", stamp)
        self.assertIn("f.upkeep_warn", stamp)
        for word in W.values():
            if word.strip(" ·"):
                self.assertNotIn(word.split("{")[0].strip(), JS)
        self.upkeep.record({"at": dt.datetime.now().isoformat(timespec="seconds"), "kind": "snapshot", "ok": True})
        self.module()
        srv = self.serve()
        f = self.data(srv)["fresh"]
        self.assertTrue(f["upkeep"].startswith(W["join"] + W["snapshot_ok"].split("{")[0]))
        self.assertFalse(f["upkeep_warn"])

    def test_old_entries_are_not_shown_and_the_log_keeps_its_last_lines(self):
        old = NOW - dt.timedelta(seconds=UP["show"]["snapshot_s"] + 1)
        self.upkeep.record({"at": old.isoformat(), "kind": "snapshot", "ok": False, "why": "x"})
        self.assertEqual(self.upkeep.view(now=NOW)["text"], "")
        for i in range(UP["log"]["keep"] + 5):
            self.upkeep.record({"at": NOW.isoformat(), "kind": "snapshot", "ok": True, "n": i})
        log = self.log()
        self.assertEqual(len(log), UP["log"]["keep"])
        self.assertEqual(log[-1]["n"], UP["log"]["keep"] + 4)

    def test_a_config_without_the_block_uses_the_defaults(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"].pop("upkeep", None)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertEqual(self.upkeep.cfg()["words"], W)
        cfg["live"]["upkeep"] = {"snapshot": {"every_s": 60}}  # one key: the rest stay the defaults'
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        c = self.upkeep.cfg()
        self.assertEqual(c["snapshot"]["every_s"], 60)
        self.assertEqual(c["snapshot"]["argv"], SNAP["argv"])


try:
    from atrium.test_compact import browser, tearDownModule  # noqa: F401 -- one Edge for this module, closed after
except ImportError:  # pragma: no cover
    browser = None


class ReconnectTest(Base):
    """A real tab: the hub restarts itself for new code and the tab comes back to the new run on
    its own, with no click and no reload by hand."""

    def setUp(self):
        super().setUp()
        self.no_snapshot()

    def test_an_open_tab_reconnects_to_the_restarted_hub(self):
        b = browser() if browser else None
        if b is None:
            self.skipTest("no browser for Playwright")
        p = self.module()
        srv = self.live.make_server()
        port = srv.server_address[1]
        new = {}

        def start_new(argv, **kw):  # 'the new process': a fresh hub on the same port, in this one
            s = self.live.make_server(port=port)
            new["srv"] = s
            threading.Thread(target=s.serve_forever, daemon=True).start()
        t = threading.Thread(target=self.live.run, args=(srv,), kwargs={"popen": start_new}, daemon=True)
        t.start()
        self.addCleanup(lambda: (new["srv"].shutdown(), new["srv"].server_close()) if "srv" in new else None)
        self.addCleanup(lambda: (srv.shutdown(), t.join(5)) if t.is_alive() else None)
        page = b.new_page()
        self.addCleanup(page.close)
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("typeof D !== 'undefined' && D && D.fresh && D.fresh.boot", timeout=20000)
        old_boot = page.evaluate("D.fresh.boot")
        self.assertEqual(old_boot, srv.RequestHandlerClass.hub.boot)
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live"], create=True):
            up = self.make(srv)
            self.change(p)
            self.settle(up)
        t.join(10)
        self.assertIn("srv", new)
        page.wait_for_function(f"D && D.fresh && D.fresh.boot !== {json.dumps(old_boot)}", timeout=30000)
        self.assertEqual(page.evaluate("D.fresh.boot"), new["srv"].RequestHandlerClass.hub.boot)
        page.wait_for_function("document.getElementById('dot') && !document.getElementById('dot').classList.contains('off')",
                               timeout=10000)  # live again

    settle = RelaunchTest.settle


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
