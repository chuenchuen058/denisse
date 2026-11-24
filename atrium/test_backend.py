"""python -m unittest atrium.test_backend -v

Detect outdated backend code (atrium/ROADMAP.md, Codex 23 Nov 2026): the running hub served the
new app.js while its old Python left the keyboard block and every source line out of /data.
Here: the hub knows the code it imported (atrium/backend.py) and says when the disk has newer,
in /data and in the stream's quiet beat; the page keeps the page files it runs while that is so;
Restart hub restarts only this server (a stand-in loop process is still running afterwards and
no loop file is written), and refuses while a loop control is being handled or another write is
in flight; every word and number is config, with the same keys in the defaults file.
Temp .review, temp vault, temp module files; no browser, no network beyond loopback."""
import http.client
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from unittest import mock

from atrium import conf
from atrium.test_board import BoardBase, fixture
from atrium.test_live import SHIPPED

BACK = SHIPPED["live"]["backend"]
HERE = Path(__file__).resolve().parent
JS = (HERE / SHIPPED["live"]["page_dir"] / "app.js").read_text(encoding="utf-8")


class Base(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        self.code = self.tmp / "code"
        self.code.mkdir()
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["roots"] = [str(self.code)]  # only the temp modules count as the hub's code
        cfg["live"]["backend"]["check_s"] = 0
        cfg["live"]["backend"]["restart"]["delay_s"] = 0
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        from atrium import backend
        self.backend = backend

    def module(self, name="hubpart.py", text="X = 1\n"):
        """A module of 'the hub' in the temp roots, imported into this process."""
        p = self.code / name
        p.write_text(text, encoding="utf-8")
        mod_name = f"atrium_test_code_{uuid.uuid4().hex}"
        spec = importlib.util.spec_from_file_location(mod_name, p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules[mod_name] = mod
        self.addCleanup(sys.modules.pop, mod_name, None)
        return p

    @staticmethod
    def change(p: Path, text="X = 2  # changed on disk\n"):
        before = p.stat().st_mtime_ns
        p.write_text(text, encoding="utf-8")
        os.utime(p, ns=(before + 2_000_000_000, before + 2_000_000_000))  # a later mtime, whatever the clock's grain

    def data(self, srv):
        code, _, body = self.get(srv, "/data")
        self.assertEqual(code, 200)
        return json.loads(body)

    def post(self, srv, path, body):
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out


class IdentityTest(Base):
    def test_unchanged_code_is_not_stale(self):
        self.module()
        self.assertEqual(self.backend.view(self.backend.Identity())["stale"], False)

    def test_a_changed_module_makes_the_hub_stale_and_is_named(self):
        p = self.module()
        ident = self.backend.Identity()
        self.change(p)
        v = self.backend.view(ident)
        self.assertTrue(v["stale"])
        self.assertEqual(v["n"], 1)
        self.assertIn(p.name, v["text"])
        self.assertIn(ident.started.strftime(BACK["time_format"]), v["text"])
        self.assertIn(p.name, v["newer"])

    def test_a_deleted_module_counts_as_changed(self):
        p = self.module()
        ident = self.backend.Identity()
        os.remove(p)  # a temp file of this test
        self.assertEqual(len(ident.check(force=True)), 1)

    def test_tests_and_other_folders_do_not_count(self):
        t = self.module("test_hubpart.py")
        ident = self.backend.Identity()
        self.change(t)
        self.assertEqual(ident.check(force=True), [])

    def test_a_module_imported_after_start_is_taken_as_it_was_then(self):
        ident = self.backend.Identity()
        p = self.module("late.py")  # imported later, as the hub's lazy imports are
        self.assertEqual(ident.check(force=True), [])
        self.change(p)
        self.assertEqual([Path(f).name for f in ident.check(force=True)], ["late.py"])

    def test_checks_are_spaced_by_check_s(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["check_s"] = 60
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        p = self.module()
        t = [100.0]
        ident = self.backend.Identity(clock=lambda: t[0])
        self.assertEqual(ident.check(), [])
        self.change(p)
        self.assertEqual(ident.check(), [])  # not looked again yet
        t[0] += 61
        self.assertEqual(len(ident.check()), 1)

    def test_many_files_are_capped_in_the_words(self):
        ps = [self.module(f"m{i}.py") for i in range(BACK["files_max"] + 2)]
        ident = self.backend.Identity()
        for p in ps:
            self.change(p)
        v = self.backend.view(ident)
        self.assertIn(BACK["files_more"].format(what="", n=2).strip(), v["text"])

    def test_the_command_line_is_this_ones_without_drop_args(self):
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live", "--open"], create=True):
            self.assertEqual(self.backend.command(), [sys.executable, "-m", "atrium", "live"])
        with mock.patch.object(sys, "orig_argv", [], create=True):
            self.assertIsNone(self.backend.command())


class OpenTabTest(Base):
    """A tab that is open while the hub's code changes under it."""

    def test_data_and_the_beat_say_the_code_changed(self):
        p = self.module()
        srv = self.serve()
        first = self.data(srv)
        self.assertFalse(first["fresh"]["code"]["stale"])
        self.assertEqual(first["backend"]["http_path"], BACK["restart"]["http_path"])
        from atrium import run_claude
        self.assertEqual(first["backend"]["token"], run_claude.TOKEN)
        self.change(p)
        later = self.data(srv)
        self.assertTrue(later["fresh"]["code"]["stale"])
        self.assertEqual(later["version"], first["version"])  # the board itself did not change
        self.assertEqual(later["fresh"]["boot"], first["fresh"]["boot"])
        beat = srv.RequestHandlerClass.hub.stamp()
        self.assertTrue(beat["code"]["stale"])

    def test_the_page_keeps_its_files_while_the_hub_is_stale(self):
        take = JS.split("function take(d, n)")[1].split("\n}\n")[0]
        self.assertIn("f.page !== loaded && !stale", take)
        self.assertIn("loaded = f.page", take)
        self.assertIn("f.code && f.code.stale", take)
        self.assertIn("guard(outdated)", JS.split("function beat(s)")[1].split("\n}\n")[0])
        self.assertIn('id="backend"', (HERE / SHIPPED["live"]["page_dir"] / "index.html").read_text(encoding="utf-8"))

    def test_the_page_has_no_words_of_its_own(self):
        for word in BACK["words"].values():
            self.assertNotIn(word.split("{")[0].strip(), JS)


class RestartTest(Base):
    def running(self):
        srv = self.live.make_server()
        popen = mock.Mock()
        done = {}
        t = threading.Thread(target=lambda: done.setdefault("again", self.live.run(srv, popen=popen)), daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), t.join(5)) if t.is_alive() else None)
        return srv, popen, t, done

    def token(self):
        from atrium import run_claude
        return run_claude.TOKEN

    def test_restart_needs_the_token(self):
        srv, popen, t, _ = self.running()
        code, _ = self.post(srv, BACK["restart"]["http_path"], {"token": "nope"})
        self.assertEqual(code, 403)
        self.assertTrue(t.is_alive())
        popen.assert_not_called()

    def test_restart_stops_this_server_starts_it_again_and_leaves_loops_running(self):
        # a stand-in for a coding loop the hub started: its own process, as loop._start launches it
        loop_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(loop_proc.wait, 10)
        self.addCleanup(loop_proc.kill)
        loop_dir = self.tmp / "repo" / ".claude-loop"
        loop_dir.mkdir(parents=True)
        srv, popen, t, done = self.running()
        from atrium import loop
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live", "--open"], create=True), \
                mock.patch.object(loop, "act") as loop_act:
            code, body = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body), {"ok": True, "said": BACK["words"]["restarting"]})
            t.join(10)
        self.assertFalse(t.is_alive())  # the server stopped
        self.assertTrue(done["again"])
        popen.assert_called_once()
        argv = popen.call_args[0][0]
        self.assertEqual(argv, [sys.executable, "-m", "atrium", "live"])  # --open dropped: no second tab
        with self.assertRaises(OSError):  # its port was freed before the new hub was started
            http.client.HTTPConnection(*srv.server_address[:2], timeout=1).request("GET", "/data")
        loop_act.assert_not_called()
        self.assertIsNone(loop_proc.poll())  # the loop is still running
        self.assertEqual(list(loop_dir.iterdir()), [])  # and no STOP file was written for it

    def test_restart_waits_while_a_loop_control_is_pending(self):
        srv, popen, t, _ = self.running()
        from atrium import loop
        with mock.patch.object(loop, "controls_busy", return_value=True), \
                mock.patch.object(sys, "orig_argv", ["python", "x"], create=True):
            code, body = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
        self.assertEqual((code, json.loads(body)["ok"]), (200, False))
        self.assertEqual(json.loads(body)["said"], BACK["words"]["busy"])
        time.sleep(0.2)
        self.assertTrue(t.is_alive())
        popen.assert_not_called()

    def test_restart_waits_while_another_write_is_in_flight(self):
        srv, popen, t, _ = self.running()
        srv.inflight = 1  # another POST being handled
        with mock.patch.object(sys, "orig_argv", ["python", "x"], create=True):
            _, body = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
        self.assertFalse(json.loads(body)["ok"])
        self.assertTrue(t.is_alive())

    def test_a_real_pending_start_counts_as_busy(self):
        from atrium import loop
        proc = mock.Mock(poll=mock.Mock(return_value=None))
        with mock.patch.dict(loop._PENDING, {"repo": {"t": time.time(), "proc": proc, "at": None, "pid": 1}}):
            self.assertTrue(loop.controls_busy())
        self.assertFalse(loop.controls_busy())

    def test_without_a_relaunch_nothing_is_started(self):
        srv = self.live.make_server()
        threading.Timer(0.1, srv.shutdown).start()
        popen = mock.Mock()
        self.assertFalse(self.live.run(srv, popen=popen))
        popen.assert_not_called()

    def test_restart_off_refuses(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["restart"]["on"] = False
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        srv, popen, t, _ = self.running()
        code, _ = self.post(srv, BACK["restart"]["http_path"], {"token": self.token()})
        self.assertEqual(code, 405)  # no such route while it is off
        self.assertIsNone(self.data(srv)["backend"])


class ConfigTest(Base):
    def test_defaults_file_has_the_same_keys(self):
        d = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["backend"]
        real = {k: v for k, v in BACK.items() if not k.startswith("_")}
        self.assertEqual(sorted(d), sorted(real))
        self.assertEqual(sorted(d["words"]), sorted(real["words"]))
        self.assertEqual(sorted(d["restart"]), sorted(real["restart"]))

    def test_a_config_without_the_section_uses_the_defaults(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        del cfg["live"]["backend"]
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertEqual(self.backend.cfg()["words"], BACK["words"])
        self.assertEqual(self.data(self.serve())["backend"]["words"]["button"], BACK["words"]["button"])


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
