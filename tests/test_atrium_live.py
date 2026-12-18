"""Pins atrium/live.py's _collect (the dict the page is built from) and Handler.do_POST (its
status and body for each path), so the helpers they are split into can change without the
responses changing.

No server socket, no filesystem, no clock: every source _collect reads is stubbed, `now` is fixed,
and do_POST runs on a Handler made without a connection. The expected _collect dict is the file
tests/snapshots/atrium_live_collect.json, recorded from the code before the split.

    python tests/test_atrium_live.py             # run
    python tests/test_atrium_live.py --record    # rewrite the snapshot (review the diff!)
"""
import datetime as _real_dt
import io
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atrium import live  # noqa: E402

SNAP = Path(__file__).resolve().parent / "snapshots" / "atrium_live_collect.json"
NOW = _real_dt.datetime(2026, 12, 18, 12, 0, 0)


class _FakeDT(_real_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


CFG = {
    "tables": ["tt"], "title": "T", "subtitle": "S", "panels": ["p1"], "headings": {"h": "H"},
    "refresh_s": 30, "needs_max": 2,
    "needs_icons": {"overlap": "O", "task": "K"},
    "cursors": {"page": ["a"], "a": 1, "b": 2},
    "words": {"why_limited": "lim", "why_full": "full", "why_battery": "bat", "why_none": "none",
              "until": "until {time}", "working": "working", "free": "free",
              "queued": "{n} queued", "held": "held"},
    "agents": [{"lane": "claude", "label": "Claude", "colour": "#1"},
               {"lane": "codex", "label": "Codex", "colour": "#2"},
               {"lane": "gemini", "label": "Gemini", "colour": "#3"}],
    "progress": {"bars": [{"key": "tasks", "label": "Tasks", "colour": "#a", "text": "{v}/{m}"},
                          {"key": "spend", "label": "Spend", "colour": "#b", "text": "{v}/{m}"},
                          {"key": "other", "label": "Other", "colour": "#c", "text": "{v}/{m}"}]},
    "board": {"counts": {"labels": {"progress_spend": "${v} of ${m}"}}},
    "timeline": {"start_hour": 6, "end_hour": 22, "pad_hours": 1, "tick_hours": 2, "extra": 9},
}
TABLES = {
    "usage": [{"lane": "claude", "busy": 0, "slots": 2, "state": "bad", "status": "rate limited",
               "limited_until": ""},
              {"lane": "codex", "busy": 1, "slots": 1, "state": "ok", "status": ""},
              {"lane": "gemini", "busy": 0, "slots": 1, "state": "ok", "status": "",
               "limited_until": "2026-12-18T15:00:00"}],
    "running": [{"id": "r1", "task": "t-run", "lane": "codex"}, {"id": "r2", "task": "", "lane": "x"}],
    "tasks": [{"id": "q1", "status": "queued", "lane": "claude"},
              {"id": "q2", "status": "queued", "lane": "claude"},
              {"id": "r1", "status": "queued", "lane": "codex"},
              {"id": "q3", "status": "queued", "lane": "gemini"},
              {"id": "d1", "status": "done", "lane": "claude"}],
    "spend": [{"cost_usd": 1.5, "cap_usd": 6}],
}
STATE = {"lanes": {"claude": {"limited_until": "2026-12-18T14:00:00"}, "codex": "junk"}}


def _stubs():
    s = [
        mock.patch.object(live, "_c", lambda: CFG),
        mock.patch.object(live, "dt", SimpleNamespace(datetime=_FakeDT)),
        mock.patch.object(live.snapshot, "tables", lambda cfg, failed: (failed.update(x="y"), TABLES)[1]),
        mock.patch.object(live.snapshot, "_state", lambda: STATE),
        mock.patch.object(live.snapshot, "_local_dt", lambda s: _real_dt.datetime.fromisoformat(s)),
        mock.patch.object(live.snapshot, "_iso_local", lambda d: d.isoformat() + "+00:00"),
        mock.patch.object(live.snapshot, "waiting_items",
                          lambda tasks: [{"kind": "task", "item": "w1"}, {"kind": "task", "item": "w2"}]),
        mock.patch.object(live, "_titles", lambda: {"q1": "Title"}),
        mock.patch.object(live, "_power", lambda: {"ac": False, "battery_percent": 40}),
        mock.patch.object(live, "_timeline", lambda state, running, now, titles=None: [{"n": len(running)}]),
        mock.patch.object(live, "_study_weeks", lambda: {"v": 1, "m": 4}),
        mock.patch.object(live, "_markets_read", lambda: ([{"t": "X"}], {"i": 1}, {"file": "m.json"})),
        mock.patch.object(live, "gamemode_view", lambda: {"on": False}),
        mock.patch.object(live.markets_job, "view", lambda now: {"job": "idle"}),
        mock.patch.object(live.cursors, "collect",
                          lambda running, agents, refresh, words: {
                              "cursors": [], "files": [], "overlaps": [{"text": "clash"}], "more_files": ""}),
        mock.patch.object(live.board, "allowance_limits",
                          lambda state, now: {"codex": {"until": NOW + _real_dt.timedelta(hours=3),
                                                        "since": NOW - _real_dt.timedelta(hours=1)}}),
        mock.patch.object(live.board, "allowance_note", lambda hit: "allowance note"),
        mock.patch.object(live.board, "_until", lambda lim, now: lim.strftime("%H:%M")),
        mock.patch.object(live.board, "lane_quota", lambda state, lane, now: "quota!" if lane == "gemini" else ""),
        mock.patch.object(live.board, "day_counts",
                          lambda state, now, *a: {"tasks_done": 3, "tasks_today": 4, "args": len(a)}),
        mock.patch.object(live.board, "log_lines", lambda: ["l"]),
        mock.patch.object(live.board, "_open_ids", lambda t: ({"a"}, {"b"})),
        mock.patch.object(live.board, "build", lambda inputs: {"built_from": json.loads(json.dumps(inputs, default=str))}),
    ]
    return s


def collected() -> dict:
    patches = _stubs()
    for p in patches:
        p.start()
    try:
        return json.loads(json.dumps(live._collect(), default=str))
    finally:
        for p in reversed(patches):
            p.stop()


class Collect(unittest.TestCase):
    def test_same_dict_as_before_the_split(self):
        self.assertEqual(collected(), json.loads(SNAP.read_text(encoding="utf-8")))

    def test_every_page_key_is_present(self):
        self.assertEqual(sorted(collected()), sorted(
            ["title", "subtitle", "panels", "headings", "board", "power", "agents", "needs", "timeline",
             "progress", "where", "markets", "timeline_cfg", "words"]))


class FakeServer:
    def __init__(self, draining=False):
        self.counting = threading.Lock()
        self.draining = draining
        self.inflight = 0


def post(path, body=b"{}", host="127.0.0.1:8000", origin=None, ctype="application/json",
         length=None, draining=False, act=None):
    """What do_POST sends for one request: (status, body, close_connection, inflight after)."""
    h = live.Handler.__new__(live.Handler)
    h.path = path
    headers = {"Host": host, "Content-Type": ctype,
               "Content-Length": str(len(body) if length is None else length)}
    if origin is not None:
        headers["Origin"] = origin
    h.headers = headers
    h.rfile = io.BytesIO(body)
    h.server = FakeServer(draining)
    h.close_connection = False
    sent = []
    h._send = lambda code, b, ctype: sent.append((code, b, ctype))
    sv = {"idle_s": 1, "max_body_bytes": 100, "draining_status": 503, "too_big_status": 413,
          "words": {"draining": "drain", "bad_length": "bad len", "too_big": "{n} > {cap}"}}
    with mock.patch.object(live, "_server", lambda: sv), \
            mock.patch.object(live.board, "gamemode_cfg", lambda: {"http_path": "/gm"}), \
            mock.patch.object(live, "switch_gamemode", act or (lambda on: {"gamemode": on})):
        h.do_POST()
    return sent, h.close_connection, h.server.inflight


class DoPost(unittest.TestCase):
    def setUp(self):
        from atrium import run_claude, suggest
        for mod, name in ((run_claude, "cfg"), (live.loop, "buttons")):
            p = mock.patch.object(mod, name, lambda *a: None)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(suggest, "_c", lambda: {"http_path": "/suggest", "txn": {"conflict_status": 409}})
        p.start()
        self.addCleanup(p.stop)
        for modname, name in (("keats_pull", "page_cfg"), ("dive", "page_cfg"), ("study", "page_cfg"),
                              ("refresh", "page_cfg")):
            mod = __import__(f"atrium.{modname}", fromlist=[name])
            p = mock.patch.object(mod, name, lambda *a: None)
            p.start()
            self.addCleanup(p.stop)
        from atrium import denisse_switch
        p = mock.patch.object(denisse_switch, "cfg", lambda: {})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(live.backend, "cfg", lambda: {})
        p.start()
        self.addCleanup(p.stop)

    def test_valid_request(self):
        sent, close, inflight = post("/gm", b'{"on": true}')
        self.assertEqual(sent[0][0], 200)
        self.assertEqual(json.loads(sent[0][1]), {"gamemode": True})
        self.assertEqual(sent[0][2], "application/json; charset=utf-8")
        self.assertEqual(inflight, 0)
        self.assertFalse(close)

    def test_query_string_is_ignored(self):
        self.assertEqual(post("/gm?x=1", b'{"on": false}')[0][0][0], 200)

    def test_invalid_body_is_400_with_the_reason(self):
        sent, _, inflight = post("/gm", b'{"on": "yes"}')
        self.assertEqual(sent, [(400, b'the body must be {"on": true} or {"on": false}',
                                 "text/plain; charset=utf-8")])
        self.assertEqual(inflight, 0)

    def test_malformed_json_is_400(self):
        self.assertEqual(post("/gm", b"{nope")[0][0][0], 400)

    def test_unknown_path_is_405_before_any_check(self):
        self.assertEqual(post("/nowhere", host="evil.example")[0], [(405, b"read-only", "text/plain; charset=utf-8")])

    def test_foreign_host_origin_or_content_type_is_403(self):
        forbidden = [(403, b"forbidden", "text/plain; charset=utf-8")]
        self.assertEqual(post("/gm", host="evil.example")[0], forbidden)
        self.assertEqual(post("/gm", origin="http://other")[0], forbidden)
        self.assertEqual(post("/gm", ctype="text/plain")[0], forbidden)

    def test_own_origin_is_let_through(self):
        self.assertEqual(post("/gm", b'{"on": true}', origin="http://127.0.0.1:8000")[0][0][0], 200)

    def test_draining_server_refuses_and_closes(self):
        sent, close, inflight = post("/gm", b'{"on": true}', draining=True)
        self.assertEqual(sent, [(503, b"drain", "text/plain; charset=utf-8")])
        self.assertTrue(close)
        self.assertEqual(inflight, 0)

    def test_oversize_body_is_refused_unread_and_closes(self):
        sent, close, inflight = post("/gm", b"{}", length=500)
        self.assertEqual(sent, [(413, b"500 > 100", "text/plain; charset=utf-8")])
        self.assertTrue(close)
        self.assertEqual(inflight, 0)

    def test_bad_content_length_is_400(self):
        h_sent = post("/gm", b"{}", length="abc")[0]
        self.assertEqual(h_sent, [(400, b"bad len", "text/plain; charset=utf-8")])

    def test_permission_error_is_403(self):
        def boom(on):
            raise PermissionError("no token")
        self.assertEqual(post("/gm", b'{"on": true}', act=boom)[0], [(403, b"forbidden", "text/plain; charset=utf-8")])

    def test_other_error_is_500_with_its_type(self):
        def boom(on):
            raise RuntimeError("half way")
        sent, _, inflight = post("/gm", b'{"on": true}', act=boom)
        self.assertEqual(sent, [(500, b"RuntimeError: half way", "text/plain; charset=utf-8")])
        self.assertEqual(inflight, 0)

    def test_suggest_conflict_is_its_configured_status(self):
        from atrium import suggest

        def boom(*a):
            raise suggest.Conflict("stale")
        with mock.patch.object(suggest, "act", boom):
            sent, _, _ = post("/suggest", b'{"action": "done", "id": "x"}')
        self.assertEqual(sent, [(409, b"stale", "text/plain; charset=utf-8")])


if __name__ == "__main__":
    if "--record" in sys.argv:
        sys.argv.remove("--record")
        SNAP.write_text(json.dumps(collected(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print("recorded", SNAP)
    else:
        unittest.main()
