"""mission_control.py's HTTP routes, driven without a socket or a browser.

Guards the dashboard's write routes: a request another website's page sent is
refused, and a malformed body, index or shortcuts file gets an answer instead
of an exception in the handler (which the browser sees as a dropped
connection). Shortcuts live in a temp file; nothing is launched for real.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import mission_control  # noqa: E402

HOST = "127.0.0.1:8765"


class _Socket:
    """What BaseHTTPRequestHandler needs of a connection: the request to read, somewhere to write."""

    def __init__(self, raw: bytes):
        self._in, self.out = io.BytesIO(raw), io.BytesIO()

    def makefile(self, mode, *args, **kwargs):
        return self._in if "r" in mode else self.out

    def sendall(self, data):
        self.out.write(data)


def request(method, path, body=None, headers=None, raw_body=None):
    """(status, parsed JSON) for one request through mission_control.Handler."""
    payload = raw_body if raw_body is not None else (b"" if body is None else json.dumps(body).encode())
    head = {"Host": HOST, "Content-Length": str(len(payload)), **(headers or {})}
    raw = (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in head.items())
           + "\r\n").encode() + payload
    sock = _Socket(raw)
    mission_control.Handler(sock, ("127.0.0.1", 1), None)
    head_bytes, _, answer = sock.out.getvalue().partition(b"\r\n\r\n")
    return int(head_bytes.split()[1]), json.loads(answer)


class Routes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = os.path.join(self.tmp.name, "shortcuts.json")
        self.shortcuts = [{"label": "One", "type": "path", "target": "one"},
                          {"label": "Two", "type": "path", "target": "two"}]
        self.write(self.shortcuts)
        patcher = patch.object(mission_control, "SHORTCUTS_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.launched = []
        runner = patch.object(mission_control, "run_shortcut",
                              side_effect=lambda s: self.launched.append(s["label"]) or "ok")
        runner.start()
        self.addCleanup(runner.stop)

    def write(self, data):
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def stored(self):
        with open(self.file, encoding="utf-8") as f:
            return json.load(f)

    def test_the_dashboards_own_requests_work(self):
        own = {"Origin": "http://" + HOST}
        status, body = request("POST", "/api/shortcuts", {"label": " New ", "type": "app", "target": " x "}, own)
        self.assertEqual((status, body[-1]), (200, {"label": "New", "type": "app", "target": "x"}))
        self.assertEqual(request("POST", "/api/launch", {"index": 1}, own)[0], 200)
        self.assertEqual(self.launched, ["Two"])
        status, body = request("DELETE", "/api/shortcuts/0", headers=own)
        self.assertEqual((status, [s["label"] for s in body]), (200, ["Two", "New"]))
        # no Origin at all: a script or curl, not a browser's cross-site request
        self.assertEqual(request("POST", "/api/launch", {"index": 0})[0], 200)

    def test_another_sites_page_cannot_add_launch_or_delete(self):
        other = {"Origin": "http://evil.example"}
        for method, path, body in (("POST", "/api/shortcuts", {"label": "x", "type": "path", "target": "calc.exe"}),
                                   ("POST", "/api/launch", {"index": 0}),
                                   ("DELETE", "/api/shortcuts/0", None)):
            with self.subTest(path=path, method=method):
                self.assertEqual(request(method, path, body, other)[0], 403)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.stored(), self.shortcuts)

    def test_a_malformed_body_or_index_is_a_400_not_a_crash(self):
        for index in ("1", 1.0, True, None, -1, 2, [0]):
            with self.subTest(index=index):
                self.assertEqual(request("POST", "/api/launch", {"index": index})[0], 400)
        self.assertEqual(request("POST", "/api/launch", [0])[0], 400)                 # a JSON list
        self.assertEqual(request("POST", "/api/launch", raw_body=b"\xff\xfe{")[0], 400)  # not UTF-8
        self.assertEqual(request("POST", "/api/launch", {"index": 0}, {"Content-Length": "many"})[0], 400)
        self.assertEqual(request("POST", "/api/shortcuts", {"label": 7, "type": "app"})[0], 400)
        self.assertEqual(request("POST", "/api/shortcuts", ["label"])[0], 400)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.stored(), self.shortcuts)

    def test_a_shortcuts_file_that_is_not_a_list_falls_back_to_the_defaults(self):
        self.write({"label": "not a list"})
        self.assertEqual(mission_control.load_shortcuts(), mission_control.DEFAULT_SHORTCUTS)
        self.write([{"label": "ok", "type": "app", "target": "x"}, "stray", 3])
        self.assertEqual(mission_control.load_shortcuts(), [{"label": "ok", "type": "app", "target": "x"}])
        status, body = request("POST", "/api/shortcuts", {"label": "New", "type": "app"})
        self.assertEqual((status, len(body)), (200, 2))
        self.assertEqual(len(mission_control.DEFAULT_SHORTCUTS), 5)  # appending never grows the defaults

    def test_history_skips_what_is_not_a_message(self):
        convo = os.path.join(self.tmp.name, "conversation.json")
        with open(convo, "w", encoding="utf-8") as f:
            json.dump(["stray", {"role": "user", "content": "a"}, {"role": "tool", "content": "t"},
                       {"role": "assistant", "content": "b"}], f)
        with patch.object(mission_control, "CONVERSATION_FILE", convo):
            self.assertEqual([m["content"] for m in mission_control.get_history()], ["a", "b"])
            self.assertEqual(mission_control.get_history(limit=0), [])
            self.assertEqual([m["content"] for m in mission_control.get_history(limit=1)], ["b"])
        with open(convo, "w", encoding="utf-8") as f:
            json.dump({"role": "user"}, f)
        with patch.object(mission_control, "CONVERSATION_FILE", convo):
            self.assertEqual(mission_control.get_history(), [])


if __name__ == "__main__":
    unittest.main()
