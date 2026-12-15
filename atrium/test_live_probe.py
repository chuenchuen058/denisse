"""python -m unittest atrium.test_live_probe -v

atrium/live_probe.py: the two probes and the hidden start shared by scripts/atrium_app.pyw and
Orchestra's runner. A temp atrium config (ATRIUM_CONFIG) on a loopback port of the test's own;
nothing is started for real (Popen is a stub). Ported from the parked branch
review/2026-11-15T1407-atrium-hub-orchestra-restarts-the-live-server-when."""
import copy
import importlib
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from atrium import conf
from atrium.test_atrium_config import full_config

SHIPPED = full_config()  # config.json with its layered blocks filled from config_defaults.json
PROBE = json.loads(conf.DEFAULTS.read_text(encoding="utf-8"))["live"]["probe"]


class Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/" + PROBE["path"] else 404)
        self.end_headers()

    def log_message(self, *a):
        pass


def free_port() -> int:
    with socket.socket() as s:  # a port that was free a moment ago
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = copy.deepcopy(SHIPPED)
        self.cfg["live"].pop("probe", None)  # the defaults file's block, unless a test lays one over it
        p = mock.patch.dict(os.environ, {"ATRIUM_CONFIG": str(self.tmp / "atrium.json")})
        p.start()
        self.addCleanup(p.stop)
        from atrium import live_probe
        self.P = importlib.reload(live_probe)

    def write(self, port, **probe):
        self.cfg["live"]["port"] = port
        if probe:
            self.cfg["live"]["probe"] = probe
        (self.tmp / "atrium.json").write_text(json.dumps(self.cfg), encoding="utf-8")

    def serve(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Ok)
        t = threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True)  # shutdown() waits one poll
        t.start()
        self.addCleanup(t.join, 5)  # cleanups run last first: shutdown, close, then the join
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def test_a_server_answering_200_on_the_probe_path_is_up(self):
        port = self.serve()
        self.write(port)
        self.assertTrue(self.P.answering())
        self.assertTrue(self.P.listening())
        self.write(port, path="elsewhere")  # the path comes from config: a 404 is not answering
        self.assertFalse(self.P.answering())
        self.assertTrue(self.P.listening(), "but something is serving there: no second hub is started")

    def test_nothing_listening_is_down(self):
        self.write(free_port())
        # Windows gives a refused loopback connect its whole timeout before it says no
        self.assertFalse(self.P.listening(timeout=0.3))
        self.assertFalse(self.P.answering(timeout=0.3))

    def test_start_runs_the_configured_args_with_the_windowless_sibling(self):
        self.write(4321, start_args=["-m", "somewhere", "--at", "{host}:{port}"], windowless_exe="quiet.exe",
                   creationflags=["CREATE_NO_WINDOW"], breakaway_flags=[])
        (self.tmp / "loud.exe").write_text("")
        (self.tmp / "quiet.exe").write_text("")
        popen = mock.Mock(return_value=mock.Mock(pid=7))
        self.assertEqual(self.P.start_hidden(self.tmp / "loud.exe", popen=popen).pid, 7)
        argv, kw = popen.call_args
        self.assertEqual(argv[0], [str(self.tmp / "quiet.exe"), "-m", "somewhere", "--at",
                                   f"{SHIPPED['live']['host']}:4321"])
        self.assertEqual(kw["cwd"], self.P.REPO)
        self.assertEqual(kw["stdout"], subprocess.DEVNULL)
        self.assertEqual(kw["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        popen.assert_called_once()

    def test_the_shipped_start_names_the_port_so_a_second_hub_cannot_move_to_another(self):
        """`atrium live` with no --port takes the next free port when its own is busy: a start
        that lost a race would then serve a second page nobody opens. With the port named it ends."""
        self.write(4321)
        popen = mock.Mock(return_value=mock.Mock(pid=7))
        self.P.start_hidden(self.tmp / "only.exe", popen=popen)
        argv = popen.call_args[0][0]
        self.assertEqual(argv[1:4], ["-m", "atrium", "live"])
        self.assertEqual(argv[argv.index("--port") + 1], "4321")
        from atrium import live
        with socket.socket() as taken:
            taken.bind((SHIPPED["live"]["host"], 0))
            taken.listen(1)
            with self.assertRaises(OSError):
                live.make_server(port=taken.getsockname()[1])

    def test_a_job_that_forbids_breakaway_still_gets_its_hub(self):
        away = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        if not away:
            self.skipTest("no job breakaway on this platform")
        self.write(4321, creationflags=["CREATE_NO_WINDOW"], breakaway_flags=["CREATE_BREAKAWAY_FROM_JOB"])
        calls = []

        def popen(argv, **kw):
            calls.append(kw["creationflags"])
            if kw["creationflags"] & away:
                raise OSError("access denied")
            return mock.Mock(pid=9)

        self.assertEqual(self.P.start_hidden(self.tmp / "only.exe", popen=popen).pid, 9)
        base = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.assertEqual(calls, [base | away, base])

    def test_no_windowless_sibling_uses_the_interpreter_itself(self):
        self.write(1)
        exe = self.tmp / "only.exe"
        exe.write_text("")
        self.assertEqual(self.P.windowless(exe), exe)

    def test_the_url_is_the_live_config(self):
        self.write(4321)
        self.assertEqual(self.P.url(), f"http://{SHIPPED['live']['host']}:4321/")

    def test_flag_names_this_platform_lacks_count_as_nothing(self):
        self.assertEqual(self.P.flags(["NO_SUCH_FLAG"]), 0)
        self.assertEqual(self.P.flags(None), 0)
        self.assertEqual(self.P.flags(["CREATE_NO_WINDOW", "CREATE_NO_WINDOW"]),
                         getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_the_hub_app_uses_this_probe_and_start(self):
        src = (self.P.REPO / "scripts" / "atrium_app.pyw").read_text(encoding="utf-8")
        for name in ("live_probe.answering", "live_probe.listening", "live_probe.start_hidden", "live_probe.url"):
            self.assertIn(name, src)
        self.assertNotIn("urllib", src, "no second copy of the probe")


if __name__ == "__main__":
    unittest.main()
