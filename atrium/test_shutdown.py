"""python -m unittest atrium.test_shutdown -v

Bound hub shutdown and serialize restart admission (atrium/ROADMAP.md, Codex review 3, 25 Nov
2026): a browser's idle HTTP/1.1 keep-alive connection kept LiveServer.server_close() waiting on
its handler thread for ever, so Restart hub never started the new hub; and a write could enter
between Restart's busy check and the server stopping. Here, through a real loopback server: an
idle keep-alive no longer holds the close (nor the relaunch), an open event stream ends, a write
already let in finishes before the close returns, a write arriving while the restart decides is
refused (never run) and the restart refuses while another write is in flight; idle connections
end after idle_s; the POST body cap is config. No coding loop is touched; the token still guards
Restart. Temp .review and vault, loopback only."""
import http.client
import json
import socket
import sys
import threading
import time
from unittest import mock

from atrium import conf
from atrium.test_backend import Base
from atrium.test_live import SHIPPED

DEF = json.loads(conf.DEFAULTS.read_text(encoding="utf-8"))["live"]["server"]
BACK = SHIPPED["live"]["backend"]


class ServerBase(Base):
    limits = {"idle_s": 30, "idle_poll_s": 0.1, "drain_s": 2.0, "write_s": 6, "close_s": 0.5}

    def setUp(self):
        super().setUp()
        self.config(**self.limits)
        from atrium import run_claude, suggest
        self.token = run_claude.TOKEN
        self.suggest_path = suggest._c()["http_path"]

    def config(self, **server):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"].setdefault("server", {}).update(server)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")

    def running(self):
        srv = self.live.make_server()
        popen = mock.Mock()
        done = {}
        t = threading.Thread(target=lambda: done.setdefault("again", self.live.run(srv, popen=popen)),
                             daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), t.join(10)) if t.is_alive() else None)
        return srv, popen, t, done

    def keepalive(self, srv):
        """A browser-like connection: one GET answered, then held open and idle."""
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("GET", "/data")
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        self.assertFalse(r.will_close)  # HTTP/1.1: the server keeps it for the next request
        self.addCleanup(c.close)
        return c

    def closing(self, srv):
        """shutdown() then server_close() in a thread, as live.run does; returns (thread, timing)."""
        out = {}

        def go():
            t0 = time.monotonic()
            srv.shutdown()
            srv.server_close()
            out["took"] = time.monotonic() - t0
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, out

    def post(self, srv, path, body, timeout=10):
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=timeout)
        c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out


class BoundedCloseTest(ServerBase):
    def test_an_idle_keepalive_does_not_hold_the_close(self):
        srv = self.serve()
        c = self.keepalive(srv)
        t, out = self.closing(srv)
        t.join(5)
        self.assertFalse(t.is_alive(), "server_close() still waiting on the idle connection")
        self.assertLess(out["took"], self.limits["drain_s"])  # cut at once, not after the drain wait
        with self.assertRaises((OSError, http.client.HTTPException)):  # the server ended it
            c.request("GET", "/data")
            c.getresponse().read()

    def test_a_config_mid_rewrite_as_it_starts_serving_does_not_hang_the_stop(self):
        # 14 Dec 2026 (master red, atrium/test_hub_bugs.py TIMEOUT): the serving thread read the
        # config first thing, met it half rewritten, died before socketserver's loop began, and
        # shutdown() then waited for ever for that loop. What it needs is read when it is built.
        srv = self.live.make_server()
        cfg = self.tmp / "atrium.json"
        good = cfg.read_text(encoding="utf-8")
        cfg.write_text("", encoding="utf-8")  # a rewrite caught half way: truncated, not yet written
        serving = threading.Thread(target=srv.serve_forever, daemon=True)
        serving.start()
        stop = threading.Thread(target=srv.shutdown, daemon=True)
        stop.start()
        stop.join(5)
        cfg.write_text(good, encoding="utf-8")
        srv.server_close()
        self.assertFalse(stop.is_alive(), "shutdown() waiting for a serve loop that never started")
        serving.join(5)
        self.assertFalse(serving.is_alive())

    def test_restart_with_an_idle_keepalive_starts_the_new_hub(self):
        srv, popen, t, done = self.running()
        tab = self.keepalive(srv)  # the page's own connection, idle after its last answer
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live"], create=True):
            tab.request("POST", BACK["restart"]["http_path"], json.dumps({"token": self.token}),
                        {"Content-Type": "application/json"})
            r = tab.getresponse()
            self.assertEqual(json.loads(r.read())["ok"], True)
            t.join(5)  # the same connection now sits idle again: it must not hold the close
        self.assertFalse(t.is_alive(), "the hub never got past server_close()")
        self.assertTrue(done["again"])
        popen.assert_called_once()

    def test_an_open_event_stream_ends_with_the_close(self):
        srv = self.serve()
        s = socket.create_connection(srv.server_address[:2], timeout=10)
        self.addCleanup(s.close)
        s.sendall(b"GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertIn(b"200", s.recv(64))
        t, _ = self.closing(srv)
        t.join(self.limits["drain_s"] + self.limits["close_s"] + 3)
        self.assertFalse(t.is_alive())

    def test_a_stuck_request_is_cut_after_the_drain_wait(self):
        srv = self.serve()
        hold, inside = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        hub = srv.RequestHandlerClass.hub
        real = hub.get
        with mock.patch.object(hub, "get", side_effect=lambda: (inside.set(), hold.wait(30), real())[2]):
            s = socket.create_connection(srv.server_address[:2], timeout=10)
            self.addCleanup(s.close)
            s.sendall(b"GET /data HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")  # a build that never ends
            # the close must start with the request in flight; a fixed sleep lost that race under
            # load (master-health 21 Dec 2026: the close took 0.05 s, before the request was in)
            self.assertTrue(inside.wait(10), "the request never reached the build")
            t, out = self.closing(srv)
            t.join(self.limits["drain_s"] + self.limits["close_s"] + 3)
        self.assertFalse(t.is_alive(), "a request that never ends held the close")
        self.assertGreaterEqual(out["took"], self.limits["drain_s"] - 0.1)  # it had its drain_s

    def test_a_write_let_in_finishes_before_the_close_returns(self):
        srv = self.serve()
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        finished = []
        from atrium import suggest

        def slow(action, sid, now):
            started.set()
            release.wait(10)
            finished.append(sid)
            return {"ok": True}
        res = {}
        with mock.patch.object(suggest, "act", side_effect=slow):
            w = threading.Thread(target=lambda: res.setdefault(
                "r", self.post(srv, self.suggest_path, {"action": "done", "id": "x"})), daemon=True)
            w.start()
            self.assertTrue(started.wait(5))
            t, out = self.closing(srv)
            time.sleep(self.limits["drain_s"] + 0.3)  # past drain_s: a write is still not cut
            self.assertTrue(t.is_alive())
            release.set()
            t.join(5)
            w.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(finished, ["x"])
        self.assertEqual(res["r"][0], 200)  # its answer reached the page

    def test_handler_threads_cannot_hold_the_process(self):
        self.assertTrue(self.live.LiveServer.daemon_threads)
        self.assertFalse(self.live.LiveServer.block_on_close)


class IdleTest(ServerBase):
    limits = dict(ServerBase.limits, idle_s=0.3)

    def test_an_idle_connection_is_closed_after_idle_s(self):
        srv = self.serve()
        s = socket.create_connection(srv.server_address[:2], timeout=10)
        self.addCleanup(s.close)
        s.sendall(b"GET /data HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        t0 = time.monotonic()
        got = b""
        while True:  # the answer, then the server's close (b"")
            part = s.recv(65536)
            if not part:
                break
            got += part
        self.assertIn(b"200", got.split(b"\r\n", 1)[0])
        self.assertLess(time.monotonic() - t0, 5)


class PipelineTest(ServerBase):
    def test_two_requests_sent_together_are_both_answered(self):
        srv = self.serve()
        s = socket.create_connection(srv.server_address[:2], timeout=10)
        self.addCleanup(s.close)
        one = b"GET /nope HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        s.sendall(one + b"GET /nope HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        got, t0 = b"", time.monotonic()
        while True:
            part = s.recv(65536)
            if not part:
                break
            got += part
        self.assertEqual(got.count(b"HTTP/1.1 404"), 2)  # the buffered second one was not left waiting
        self.assertLess(time.monotonic() - t0, 3)


class AdmissionTest(ServerBase):
    def slow_restart(self, delay_s=1.0):
        """The server goes on answering for delay_s after a restart is let in (the shipped 0.5 s)."""
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["backend"]["restart"]["delay_s"] = delay_s
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")

    def keep(self, res, name, *a):
        try:
            res[name] = self.post(*a)
        except Exception as e:  # noqa: BLE001 -- a dropped answer is a result the test reads
            res[name] = e

    def test_a_write_arriving_while_the_restart_decides_is_refused(self):
        self.slow_restart()
        srv, popen, t, _ = self.running()
        from atrium import backend, suggest
        deciding, go_on = threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def slow_busy():
            deciding.set()
            go_on.wait(10)
            return False
        res = {}
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live"], create=True), \
                mock.patch.object(backend, "busy", side_effect=slow_busy), \
                mock.patch.object(suggest, "act", return_value={"ok": True}) as sg:
            rs = threading.Thread(target=self.keep, args=(
                res, "restart", srv, BACK["restart"]["http_path"], {"token": self.token}), daemon=True)
            rs.start()
            self.assertTrue(deciding.wait(5))  # the restart is past the token, checking busy
            wr = threading.Thread(target=self.keep, args=(
                res, "write", srv, self.suggest_path, {"action": "done", "id": "x"}), daemon=True)
            wr.start()
            time.sleep(0.3)  # the write has arrived and waits on the admission lock
            go_on.set()
            rs.join(5)
            wr.join(5)
            t.join(5)
        self.assertEqual(json.loads(res["restart"][1])["ok"], True)
        self.assertEqual(res["write"], (DEF["draining_status"], DEF["words"]["draining"].encode("utf-8")))
        sg.assert_not_called()  # the late write never ran
        popen.assert_called_once()

    def test_restart_refuses_while_a_real_write_is_in_flight(self):
        srv, popen, t, _ = self.running()
        from atrium import suggest
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(*_a):
            started.set()
            release.wait(10)
            return {"ok": True}
        res = {}
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live"], create=True), \
                mock.patch.object(suggest, "act", side_effect=slow):
            wr = threading.Thread(target=lambda: res.setdefault(
                "write", self.post(srv, self.suggest_path, {"action": "done", "id": "x"})), daemon=True)
            wr.start()
            self.assertTrue(started.wait(5))
            code, body = self.post(srv, BACK["restart"]["http_path"], {"token": self.token})
            release.set()
            wr.join(5)
        self.assertEqual((code, json.loads(body)), (200, {"ok": False, "said": BACK["words"]["busy"]}))
        self.assertEqual(res["write"][0], 200)
        self.assertFalse(srv.draining)
        time.sleep(0.2)
        self.assertTrue(t.is_alive())
        popen.assert_not_called()

    def test_a_write_reaching_a_closing_server_is_never_run(self):
        srv, popen, t, _ = self.running()  # delay_s 0: the close follows the restart at once
        from atrium import suggest
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live"], create=True), \
                mock.patch.object(suggest, "act") as sg:
            self.post(srv, BACK["restart"]["http_path"], {"token": self.token})
            res = {}
            self.keep(res, "write", srv, self.suggest_path, {"action": "done", "id": "x"})
            t.join(5)
        # refused (draining), or never answered (the port already closed): never done either way
        if isinstance(res["write"], tuple):
            self.assertEqual(res["write"][0], DEF["draining_status"])
        else:
            self.assertIsInstance(res["write"], (OSError, http.client.HTTPException))
        sg.assert_not_called()

    def test_writes_after_a_restart_is_let_in_are_refused(self):
        self.slow_restart()
        srv, popen, t, _ = self.running()
        from atrium import loop, suggest
        with mock.patch.object(sys, "orig_argv", ["python", "-m", "atrium", "live"], create=True), \
                mock.patch.object(suggest, "act") as sg, mock.patch.object(loop, "act") as la:
            self.assertEqual(json.loads(self.post(srv, BACK["restart"]["http_path"], {"token": self.token})[1])["ok"], True)
            code, _ = self.post(srv, self.suggest_path, {"action": "done", "id": "x"})
            again, _ = self.post(srv, BACK["restart"]["http_path"], {"token": self.token})
            t.join(5)
        self.assertEqual(code, DEF["draining_status"])
        self.assertEqual(again, DEF["draining_status"])  # a second press is a write after it too
        sg.assert_not_called()
        la.assert_not_called()  # no loop Start/Stop: coding loops are never touched
        popen.assert_called_once()

    def test_the_token_still_guards_restart(self):
        srv, popen, t, _ = self.running()
        code, _ = self.post(srv, BACK["restart"]["http_path"], {"token": "nope"})
        self.assertEqual(code, 403)
        self.assertFalse(srv.draining)
        self.assertIsNone(srv.relaunch)
        popen.assert_not_called()


class BodyCapTest(ServerBase):
    def raw_post(self, srv, length: int, body: bytes = b""):
        s = socket.create_connection(srv.server_address[:2], timeout=10)
        self.addCleanup(s.close)
        s.sendall((f"POST {self.suggest_path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {length}\r\n\r\n").encode() + body)
        got = b""
        while True:
            part = s.recv(65536)
            if not part:
                break
            got += part
        head, _, rest = got.partition(b"\r\n\r\n")
        return int(head.split()[1]), rest

    def test_a_body_over_the_cap_is_refused_unread(self):
        self.config(max_body_bytes=64)
        srv = self.serve()
        from atrium import suggest
        with mock.patch.object(suggest, "act") as sg:
            code, text = self.raw_post(srv, 65)
        self.assertEqual(code, DEF["too_big_status"])
        self.assertEqual(text.decode("utf-8"), DEF["words"]["too_big"].format(n=65, cap=64))
        sg.assert_not_called()
        self.assertEqual(srv.inflight, 0)

    def test_a_body_at_the_cap_is_read_whole(self):
        body = json.dumps({"action": "done", "id": "x" * 30}).encode()
        self.config(max_body_bytes=len(body))
        srv = self.serve()
        from atrium import suggest
        with mock.patch.object(suggest, "act", return_value={"ok": True}) as sg:
            self.assertEqual(self.post(srv, self.suggest_path, json.loads(body))[0], 200)
        self.assertEqual(sg.call_args[0][1], "x" * 30)

    def test_a_negative_or_broken_length_is_refused(self):
        srv = self.serve()
        self.assertEqual(self.raw_post(srv, -1)[0], DEF["too_big_status"])
        s = socket.create_connection(srv.server_address[:2], timeout=10)
        self.addCleanup(s.close)
        s.sendall((f"POST {self.suggest_path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
                   "Content-Type: application/json\r\nContent-Length: lots\r\n\r\n").encode())
        self.assertIn(b" 400 ", s.recv(4096))


class ConfigTest(ServerBase):
    def test_the_defaults_block_has_every_key(self):
        for k in ("accept_poll_s", "idle_s", "idle_poll_s", "drain_s", "write_s", "close_s", "close_poll_s", "max_body_bytes",
                  "too_big_status", "draining_status"):
            self.assertIn(k, DEF)
        self.assertEqual(sorted(DEF["words"]), ["bad_length", "draining", "too_big"])

    def test_an_older_config_without_the_block_uses_the_defaults(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"].pop("server", None)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertEqual(self.live._server()["max_body_bytes"], DEF["max_body_bytes"])
        self.config(words={"draining": "custom"})
        sv = self.live._server()
        self.assertEqual(sv["words"]["draining"], "custom")
        self.assertEqual(sv["words"]["too_big"], DEF["words"]["too_big"])  # words key by key

    def test_no_literal_body_cap_is_left_in_live(self):
        import inspect
        src = inspect.getsource(self.live.Handler.do_POST)
        self.assertNotIn("4096", src)


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
