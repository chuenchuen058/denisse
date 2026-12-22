"""python -m unittest atrium.test_denisse_switch -v

The hub's Denisse switch (atrium/denisse_switch.py, atrium/live.py, tray.py's stop_request.py):
the button in each state, On starting the configured command once, Off closing only Denisse's
own processes, the endpoint's token and guards, and config matching its defaults. Fakes only:
psutil and Popen are replaced, so no real process is started, read for this or killed."""
import http.client
import importlib
import json
import os
import tempfile
import threading
from pathlib import Path
from unittest import mock

from atrium import conf
from atrium.test_live import SHIPPED, LiveBase, fake_review

ROOT = Path(__file__).resolve().parents[1]
DN = SHIPPED["live"]["denisse"]


class NoSuchProcess(Exception):
    pass


class FakeProc:
    """One process as psutil shows it: name, command line, working folder; kill() and the tray's
    own clean exit (closes) are recorded."""

    def __init__(self, ps, pid, name, cmdline, cwd, closes=True):
        self.ps, self.pid, self.info = ps, pid, {"name": name}
        self._cmd, self._cwd, self.closes = cmdline, cwd, closes
        self.alive, self.killed = True, False

    def cmdline(self):
        return list(self._cmd)

    def cwd(self):
        return self._cwd

    def kill(self):
        self.killed, self.alive = True, False


class FakePsutil:
    """process_iter / wait_procs / Error / NoSuchProcess, over a list of FakeProc. wait_procs
    lets a process that closes on request end once the stop file names it (the tray's part)."""
    Error = Exception
    NoSuchProcess = NoSuchProcess

    def __init__(self, stop_file: Path | None = None):
        self.procs, self.stop_file, self.waits = [], stop_file, []

    def add(self, *a, **k):
        p = FakeProc(self, *a, **k)
        self.procs.append(p)
        return p

    def process_iter(self, attrs=None):
        return [p for p in self.procs if p.alive]

    def wait_procs(self, procs, timeout=None):
        self.waits.append(timeout)
        asked = []
        if self.stop_file and self.stop_file.exists():
            asked = json.loads(self.stop_file.read_text(encoding="utf-8"))["pids"]
        for p in procs:
            if p.pid in asked and p.closes:
                p.alive = False
        return [p for p in procs if not p.alive], [p for p in procs if p.alive]


class SwitchBase(LiveBase):
    def setUp(self):
        super().setUp()
        fake_review(self.review, self.vault, self.now)
        self.repo = self.tmp / "repo"
        (self.repo / ".venv" / "Scripts").mkdir(parents=True)
        (self.repo / ".venv" / "Scripts" / "pythonw.exe").write_text("", encoding="utf-8")
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["denisse"]["on"] = True  # LiveBase turns it off for every other hub test
        cfg["live"]["denisse"]["repo"] = str(self.repo)
        cfg["live"]["denisse"]["stop_wait_s"] = 0.01
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        from atrium import denisse_switch, run_claude
        self.dn = importlib.reload(denisse_switch)
        self.token = run_claude.TOKEN
        self.stop_file = self.repo / DN["stop_file"]
        self.ps = FakePsutil(self.stop_file)
        fake = mock.patch.object(self.dn, "_psutil", lambda: self.ps)  # never the real process list
        fake.start()
        self.addCleanup(fake.stop)

    def tray(self, pid, script="tray.py", cwd=None, name="pythonw.exe", **k):
        return self.ps.add(pid, name, [rf"C:\venv\Scripts\{name}", script], str(cwd or self.repo), **k)

    def others(self):
        """What must never be touched: the hub, a worktree's tray test run, Ollama, another python."""
        wt = self.tmp / "denisse-wt" / "some-task"
        return [self.ps.add(11, "pythonw.exe", ["pythonw.exe", "-m", "atrium", "live"], str(self.repo)),
                self.ps.add(12, "python.exe", ["python.exe", "tray.py"], str(wt)),
                self.ps.add(13, "ollama.exe", ["ollama.exe", "serve"], str(self.repo)),
                self.ps.add(14, "python.exe", ["python.exe", "other.py"], str(self.repo)),
                self.ps.add(15, "python.exe", ["python.exe", "-m", "orchestra.runner", "tray.py"], str(self.repo)),
                self.ps.add(16, "notepad.exe", ["notepad.exe", "tray.py"], str(self.repo))]

    def popen(self, calls):
        def run(argv, **kw):
            calls.append((argv, kw))
            proc = mock.Mock()
            proc.poll.return_value = None
            self.tray(9000 + len(calls))  # the started tray now shows in the process list
            return proc
        return run


class ButtonTest(SwitchBase):
    def test_the_button_shows_off_then_on(self):
        self.others()
        c = self.dn.cfg()
        off = self.dn.page_cfg()
        self.assertFalse(off["on"])
        self.assertIn('id="denisse"', off["html"])
        self.assertIn(DN["words"]["label_off"], off["html"])
        self.assertIn('data-on="0"', off["html"])
        self.assertEqual((off["http_path"], off["token"]), (DN["http_path"], self.token))
        self.tray(501)
        on = self.dn.view(c, fresh=True)
        self.assertEqual((on["on"], on["pids"]), (True, [501]))
        html = self.dn.button(c, on)
        self.assertIn(DN["words"]["label_on"], html)
        self.assertIn('aria-pressed="true"', html)

    def test_an_absolute_script_path_counts_and_an_unreadable_list_says_unknown(self):
        self.tray(502, script=str(self.repo / "tray.py"), cwd=self.tmp)
        self.assertEqual(self.dn.view(fresh=True)["pids"], [502])
        with mock.patch.object(self.dn, "_psutil", side_effect=ImportError("no psutil")):
            v = self.dn.view(fresh=True)
        self.assertIsNone(v["on"])
        self.assertIn(DN["words"]["label_unknown"], self.dn.button(self.dn.cfg(), v))

    def test_the_page_carries_the_switch(self):
        self.tray(503)
        srv = self.serve()
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("GET", "/data")
        d = json.loads(c.getresponse().read())
        c.close()
        self.assertTrue(d["denisse"]["on"])
        self.assertIn(DN["words"]["label_on"], d["denisse"]["html"])
        js = (ROOT / "atrium" / "live_page" / "app.js").read_text(encoding="utf-8")
        self.assertIn("D.denisse", js)
        self.assertIn('t.closest("#denisse")', js)


class SwitchTest(SwitchBase):
    def test_on_starts_the_configured_command_once(self):
        calls = []
        out = self.dn.act({"token": self.token, "on": True}, popen=self.popen(calls))
        self.assertEqual((out["ok"], out["on"], out["said"]), (True, True, DN["words"]["started"]))
        self.assertEqual(len(calls), 1)
        argv, kw = calls[0]
        self.assertEqual(argv, [str(self.repo / DN["python"]), DN["script"]])
        self.assertEqual(kw["cwd"], str(self.repo))
        again = self.dn.act({"token": self.token, "on": True}, popen=self.popen(calls))
        self.assertEqual((again["on"], again["said"]), (True, DN["words"]["already_on"]))
        self.assertEqual(len(calls), 1)  # running: nothing started a second time

    def test_on_with_no_interpreter_says_so_and_starts_nothing(self):
        (self.repo / DN["python"]).unlink()
        calls = []
        out = self.dn.act({"token": self.token, "on": True}, popen=self.popen(calls))
        self.assertFalse(out["ok"])
        self.assertEqual(calls, [])

    def test_off_closes_only_denisses_processes(self):
        bystanders = self.others()
        stub, base = self.tray(601), self.tray(602)
        out = self.dn.act({"token": self.token, "on": False})
        self.assertEqual((out["ok"], out["on"], out["said"]), (True, False, DN["words"]["stopped"]))
        self.assertFalse(stub.alive or base.alive)
        self.assertFalse(stub.killed or base.killed)  # closed by request, not killed
        self.assertTrue(all(p.alive and not p.killed for p in bystanders))
        self.assertFalse(self.stop_file.exists())

    def test_off_kills_after_the_timeout_and_only_hers(self):
        bystanders = self.others()
        old = self.tray(701, closes=False)  # a tray that never reads the stop file
        out = self.dn.act({"token": self.token, "on": False})
        self.assertTrue(out["ok"])
        self.assertEqual(out["said"], DN["words"]["forced"].format(s=0.01))
        self.assertTrue(old.killed)
        self.assertTrue(all(p.alive and not p.killed for p in bystanders))
        self.assertEqual(self.ps.waits[0], 0.01)  # it was given its stop_wait_s first

    def test_off_says_so_when_a_process_will_not_be_killed(self):
        class AccessDenied(Exception):  # psutil.AccessDenied is a psutil.Error, like NoSuchProcess
            pass

        stuck = self.tray(801, closes=False)
        stuck.kill = mock.Mock(side_effect=AccessDenied("801"))
        gone = self.tray(802, closes=False)  # the one after it is still killed
        out = self.dn.act({"token": self.token, "on": False})
        self.assertEqual((out["ok"], out["on"]), (False, True))
        self.assertEqual(out["said"], DN["words"]["still_running"].format(pids="801"))
        self.assertTrue(gone.killed)
        self.assertFalse(self.stop_file.exists())

    def test_a_cleared_look_is_taken_again_not_an_error(self):
        self.tray(901)
        self.assertTrue(self.dn.view()["on"])
        self.ps.procs.clear()
        self.assertTrue(self.dn.view()["on"])  # within status_s: the last look
        self.dn._SEEN.clear()  # what act() does when a switch ends
        self.assertFalse(self.dn.view()["on"])

    def test_off_while_off_does_nothing(self):
        bystanders = self.others()
        out = self.dn.act({"token": self.token, "on": False})
        self.assertEqual(out["said"], DN["words"]["already_off"])
        self.assertEqual(self.ps.waits, [])
        self.assertTrue(all(p.alive and not p.killed for p in bystanders))

    def test_bad_or_missing_token_and_bad_body_are_refused(self):
        calls = []
        for body in ({"on": True}, {"token": "nope", "on": True}):
            with self.assertRaises(PermissionError):
                self.dn.act(body, popen=self.popen(calls))
        with self.assertRaises(ValueError):
            self.dn.act({"token": self.token, "on": "yes"}, popen=self.popen(calls))
        self.assertEqual(calls, [])

    def test_one_switch_at_a_time(self):
        with self.dn._LOCK:  # another press still being handled
            out = self.dn.act({"token": self.token, "on": True}, popen=self.popen([]))
        self.assertEqual((out["ok"], out["said"]), (False, DN["words"]["busy_other"]))


class EndpointTest(SwitchBase):
    def post(self, srv, body, headers=None):
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("POST", DN["http_path"], json.dumps(body), headers={"Content-Type": "application/json", **(headers or {})})
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def test_endpoint_checks_the_token_and_the_page_guards(self):
        srv = self.serve()
        port = srv.server_address[1]
        with mock.patch.object(self.dn, "start", side_effect=AssertionError("started")), \
                mock.patch.object(self.dn, "stop", side_effect=AssertionError("stopped")):
            self.assertEqual(self.post(srv, {"on": True})[0], 403)
            self.assertEqual(self.post(srv, {"on": True, "token": "nope"})[0], 403)
            self.assertEqual(self.post(srv, {"on": True, "token": self.token},
                                       headers={"Host": f"evil.example:{port}"})[0], 403)
            self.assertEqual(self.post(srv, {"on": True, "token": self.token},
                                       headers={"Origin": "http://evil.example"})[0], 403)
        with mock.patch.object(self.dn, "stop", lambda c, ps=None: {"ok": True, "on": False, "said": "x"}):
            code, body = self.post(srv, {"on": False, "token": self.token})
        self.assertEqual((code, json.loads(body)["on"]), (200, False))


class ConfigTest(LiveBase):
    def test_config_and_defaults_match(self):
        # config.json holds only overrides (16 Dec 2026): it overrides none of the switch's
        # settings, so what the switch reads is the defaults block, and its note sits there
        cfg = json.loads(conf.DEFAULT.with_name("config.json").read_text(encoding="utf-8"))
        dflt = json.loads(conf.DEFAULTS.read_text(encoding="utf-8"))["live"]
        self.assertNotIn("denisse", cfg["live"])
        self.assertEqual(SHIPPED["live"]["denisse"], conf.overlay(dflt["denisse"], {}, ("words",)))
        self.assertTrue(dflt["_denisse"])

    def test_the_stop_file_is_the_trays(self):
        for name in ("tray.json", "tray.defaults.json"):
            tray = json.loads((ROOT / name).read_text(encoding="utf-8"))
            self.assertEqual(tray["stop_request"]["file"], DN["stop_file"], name)


class StopRequestTest(LiveBase):
    """tray.py's side: it closes only when the file names its own pid, and deletes it."""

    def test_only_its_own_pid_closes_it(self):
        import stop_request
        d = Path(tempfile.mkdtemp())
        f = d / "stop.json"
        f.write_text(json.dumps({"pids": [1, 2]}), encoding="utf-8")
        self.assertFalse(stop_request.take(str(f), 3))
        self.assertTrue(f.exists())  # meant for another run: left alone
        self.assertTrue(stop_request.take(str(f), 2))
        self.assertFalse(f.exists())
        f.write_text("not json", encoding="utf-8")
        self.assertFalse(stop_request.requested(str(f), 2))
        self.assertEqual(stop_request.path({"file": "memory/x.json"}, str(d)), os.path.join(str(d), "memory/x.json"))

    def test_the_watcher_calls_back_once(self):
        import stop_request
        f = Path(tempfile.mkdtemp()) / "stop.json"
        f.write_text(json.dumps({"pids": [42]}), encoding="utf-8")
        hit = threading.Event()
        t = stop_request.watch(str(f), 0.01, hit.set, pid=42)
        self.assertTrue(hit.wait(5))
        t.join(5)
        self.assertFalse(f.exists())


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
