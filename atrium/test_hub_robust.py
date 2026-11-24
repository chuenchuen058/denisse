"""python -m unittest atrium.test_hub_robust -v

The live hub's back-end pass (15 Nov 2026): a missing or broken state.json, token ledger or
hot.md says "can't read X" on the cards that need it and nowhere else, never a blank page or a
500; a card or table that fails costs only itself; the page's reads are cached on what the
file is (and still see a change); the Markets card reads the served .review; the token scan
can run behind the first page. Temp .review and vault, fixed clock, no network, no Ollama."""
import datetime as dt
import json
import os
import threading
import time
from pathlib import Path
from unittest import mock

from atrium import board, conf, usage_ledger
from atrium.test_board import BOARD, BoardBase, fixture, section
from atrium.test_live import SHIPPED, w
from atrium.test_tokens import cc

SHIPPED_LIVE = SHIPPED["live"]
WORDS = BOARD["words"]
WHY = BOARD["source_why"]
STATE, LEDGER, HOT = (next(s for s in BOARD["sources"] if s["path"] == p) for p in ("state.json", "{ledger}", "hot.md"))
CARD_KEYS = {"lanes": [f'lane:{a["lane"]}' for a in SHIPPED_LIVE["agents"]]}


def cant(src: dict, why: str) -> str:
    return WORDS["cant_read"].format(name=src["name"], why=WHY[why])


def keys(card: str) -> list[str]:
    return CARD_KEYS.get(card, [card])


class SourcesTest(BoardBase):
    """Each source broken one way at a time, on top of the full fixture."""

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def esc(self, text: str) -> str:
        return board.e(text)

    def assert_only_on_its_cards(self, src: dict, why: str):
        page = self.page()
        line = self.esc(cant(src, why))
        on = {k for c in src["cards"] for k in keys(c)}
        for c in BOARD["cards"]:
            for k in keys(c["id"]):
                body = section(page, k)
                if not body:
                    continue
                (self.assertIn if k in on else self.assertNotIn)(line, body, k)
        self.assertIn('id="grid"', page)
        return page

    def test_missing_state_json(self):
        (self.review / "state.json").unlink()
        self.assert_only_on_its_cards(STATE, "missing")

    def test_corrupt_state_json(self):
        w(self.review, "state.json", '{"tasks": {"t": ')
        self.assert_only_on_its_cards(STATE, "bad_json")

    def test_state_json_that_is_not_an_object(self):
        w(self.review, "state.json", "[1, 2, 3]")
        page = self.assert_only_on_its_cards(STATE, "not_object")
        self.assertIn("Heron nest survey", page)  # the queue and running task still show

    def test_corrupt_ledger(self):
        w(self.review, BOARD["tokens"]["ledger"], "{half a ledger")
        self.assert_only_on_its_cards(LEDGER, "bad_json")

    def test_missing_hot_md(self):
        (self.vault / "hot.md").unlink()
        self.assert_only_on_its_cards(HOT, "missing")

    def test_hot_md_unreadable(self):
        (self.vault / "hot.md").unlink()
        (self.vault / "hot.md").mkdir()  # a folder where the note should be
        self.assert_only_on_its_cards(HOT, "unreadable")

    def test_a_fixed_file_clears_the_line(self):
        good = (self.review / "state.json").read_text(encoding="utf-8")
        w(self.review, "state.json", "{not json")
        self.assertIn(self.esc(cant(STATE, "bad_json")), self.page())
        w(self.review, "state.json", good)
        self.assertNotIn(self.esc(cant(STATE, "bad_json")), self.page())

    def test_all_three_broken_is_still_served_as_json(self):
        w(self.review, "state.json", "{not json")
        w(self.review, BOARD["tokens"]["ledger"], "[]")
        (self.vault / "hot.md").unlink()
        srv = self.serve()
        code, ctype, body = self.get(srv, "/data")
        self.assertEqual(code, 200)
        cards = {c["key"]: c["html"] for c in json.loads(body)["board"]["cards"]}
        self.assertIn(self.esc(cant(STATE, "bad_json")), cards["limits"])
        self.assertIn(self.esc(cant(LEDGER, "not_object")), cards["tokens"])
        self.assertIn(self.esc(cant(HOT, "missing")), cards["projects"])


class FailuresTest(BoardBase):
    """A bug in one card or one table: that card says so, the others render."""

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def test_a_card_that_raises_says_so_and_the_rest_render(self):
        with mock.patch.object(board, "_limits", side_effect=KeyError("boom")):
            page = self.page()
        self.assertIn(board.e(WORDS["cant_build"].format(why="KeyError")), section(page, "limits"))
        self.assertIn("Kestrel box build", section(page, "projects"))
        self.assertNotIn(board.e(WORDS["cant_build"].format(why="KeyError")), section(page, "projects"))

    def test_a_table_that_raises_is_named_on_its_cards(self):
        with mock.patch.object(self.snap, "_usage", side_effect=ValueError("bad row")):
            d = self.live.collect()
        line = board.e(WORDS["cant_table"].format(table="usage", why="ValueError"))
        cards = {c["key"]: c["html"] for c in d["board"]["cards"]}
        for card in BOARD["table_cards"]["usage"]:
            for k in keys(card):
                self.assertIn(line, cards[k], k)
        self.assertNotIn(line, cards["projects"])
        json.dumps(d)

    def test_the_hub_keeps_its_last_good_copy(self):
        hub = self.live.Hub()
        v, good = hub.get()
        w(self.review, "runner.log", "changed\n")  # a new fingerprint: it rebuilds
        with mock.patch.object(self.live, "collect", side_effect=RuntimeError("bug")):
            self.assertEqual(hub.get(), (v, good))

    def test_nothing_built_yet_is_a_503_with_the_reason(self):
        srv = self.serve()
        with mock.patch.object(self.live, "collect", side_effect=RuntimeError("bug")):
            code, ctype, body = self.get(srv, "/data")
        self.assertEqual(code, 503)
        self.assertEqual(body.decode("utf-8"), WORDS["cant_build"].format(why="RuntimeError"))
        code, _, _ = self.get(srv, "/data")  # and it recovers once the bug is gone
        self.assertEqual(code, 200)


class ZonedResetTest(BoardBase):
    """A limited_until with an offset (UTC, nonzero) next to a naive and a malformed one, on a
    cold build (the first /data) and on a cached one (a rebuild after state.json changed).
    23 Nov 2026: the offset raised TypeError against the naive now(): a 503, or an old board."""

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def lanes(self, **lanes):
        st = json.loads((self.review / "state.json").read_text(encoding="utf-8"))
        st["lanes"] = lanes
        w(self.review, "state.json", json.dumps(st))

    def mixed(self):
        soon = (self.now + dt.timedelta(hours=2)).astimezone(dt.timezone.utc)
        far = (self.now + dt.timedelta(hours=4)).astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))
        self.lanes(codex={"limited_until": soon.isoformat().replace("+00:00", "Z")},
                   copilot={"limited_until": far.isoformat()},
                   claude={"limited_until": "not a time+01:00"})
        return soon, far

    def check(self, data, soon, far):
        ag = {a["lane"]: a for a in data["agents"]}
        self.assertEqual(dt.datetime.fromisoformat(ag["codex"]["until"]), soon)
        self.assertEqual(dt.datetime.fromisoformat(ag["copilot"]["until"]), far)
        self.assertEqual((ag["codex"]["state"], ag["copilot"]["state"]), ("bad", "bad"))
        self.assertEqual(ag["claude"]["until"], "")  # the malformed lane: just not limited
        limits = section(board.render(data), "limits")
        for instant in (soon, far):
            local = instant.astimezone().replace(tzinfo=None)
            self.assertIn(board.e(BOARD["words"]["limit_until"].format(time=board._until(local, self.now))), limits)
        self.assertNotIn(board.e(WORDS["cant_build"].format(why="TypeError")), json.dumps(data))

    def test_cold_build_serves_zoned_resets(self):
        soon, far = self.mixed()
        srv = self.serve()
        code, _, body = self.get(srv, "/data")
        self.assertEqual(code, 200, body[:200])
        self.check(json.loads(body), soon, far)

    def test_cached_build_takes_zoned_resets(self):
        hub = self.live.Hub()
        v, _ = hub.get()  # a good board with the fixture's naive reset
        soon, far = self.mixed()
        v2, data = hub.get()
        self.assertGreater(v2, v)  # rebuilt, not the old board kept
        self.check(data, soon, far)
        naive = (self.now + dt.timedelta(hours=1)).replace(second=0, microsecond=0)
        self.lanes(codex={"limited_until": naive.isoformat()})  # and back to a naive one
        v3, data = hub.get()
        self.assertGreater(v3, v2)
        codex = next(a for a in data["agents"] if a["lane"] == "codex")
        self.assertEqual(dt.datetime.fromisoformat(codex["until"]).astimezone().replace(tzinfo=None), naive)

    def test_usage_rows_and_allowance_take_zoned_resets(self):
        soon, far = self.mixed()
        t = self.snap.tables(["usage"])
        self.assertNotIn("usage", t.get("failed", {}))
        rows = {u["lane"]: u for u in t["usage"]}
        self.assertEqual(dt.datetime.fromisoformat(rows["codex"]["limited_until"]), soon.replace(second=0, microsecond=0))
        self.assertEqual(rows["claude"]["limited_until"], "")


class CachingTest(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def test_config_is_read_once_per_build(self):
        real = conf._read
        with mock.patch.object(conf, "_read", side_effect=real) as read:
            self.live.collect()
        self.assertEqual(read.call_count, 1)
        self.assertIsNone(getattr(conf._held, "data", None))  # and fresh again after it
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["title"] = "Changed title"
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertEqual(self.live.collect()["title"], "Changed title")

    def test_held_is_per_thread(self):
        seen = {}
        with conf.held():
            mine = conf.load()
            t = threading.Thread(target=lambda: seen.setdefault("other", conf.load()))
            t.start(), t.join()
            self.assertIs(conf.load(), mine)
        self.assertIsNot(seen["other"], mine)

    def test_task_files_are_read_again_only_when_they_change(self):
        self.live.collect()
        q = self.review / "queue" / "t-next.md"
        with mock.patch("pathlib.Path.read_text", side_effect=AssertionError("re-read")):
            self.snap._title(q, "")  # unchanged: from the cache
        w(self.review, "queue/t-next.md", "# Otter holt census, renamed\nQueue: auto\n")
        self.assertIn("Otter holt census, renamed", [t["task"] for t in self.snap.tables(["tasks"])["tasks"]])

    def test_a_same_size_rewrite_of_state_json_is_seen(self):
        st = json.loads((self.review / "state.json").read_text(encoding="utf-8"))
        self.live.collect()
        st["days"][self.now.date().isoformat()]["cost_usd"] = 99.9  # 17.4 -> 99.9: same length
        before = os.stat(self.review / "state.json")
        w(self.review, "state.json", json.dumps(st))
        os.utime(self.review / "state.json", ns=(before.st_atime_ns, before.st_mtime_ns))  # same mtime too
        self.assertEqual(self.snap.tables(["spend"])["spend"][0]["cost_usd"], 99.9)

    def test_hot_md_change_is_seen(self):
        self.live.collect()
        w(self.vault, "hot.md", "## Active right now\n- [Chuen] Wren survey\n")
        self.assertIn("Wren survey", section(self.page(), "projects"))

    def test_markets_come_from_the_served_review(self):
        w(self.review, f'hub/{SHIPPED_LIVE["markets_file"]}',
          json.dumps({"tickers": [{"ticker": "OWL", "price": "12.00", "day_change_pct": 1.5}]}))
        self.assertEqual([m["ticker"] for m in self.live.collect()["markets"]], ["OWL"])
        w(self.review, f'hub/{SHIPPED_LIVE["markets_file"]}', '{"tickers": "not a list"}')
        self.assertEqual(self.live.collect()["markets"], [])


class BackgroundCursorsTest(BoardBase):
    """live.serve() turns on background git for the cursors: a build never waits on git."""

    def test_git_runs_behind_the_page_and_lands(self):
        from atrium import cursors
        gate, rows = threading.Event(), [{"path": "atrium/live.py", "mtime": 1.0}]

        def slow(_wt):
            gate.wait(5)
            return rows
        wt = self.tmp / "wt"
        with mock.patch.dict(cursors._cache, clear=True), \
                mock.patch.dict(cursors._bg, {"on": True, "gen": 0, "busy": set()}), \
                mock.patch.object(cursors, "touched", side_effect=slow):
            t = time.monotonic()
            self.assertEqual(cursors.touched_cached(wt, 60), [])  # nothing yet, and no wait
            self.assertLess(time.monotonic() - t, 1)
            self.assertEqual(cursors.touched_cached(wt, 60), [])  # one re-read at a time
            gate.set()
            deadline = time.monotonic() + 5
            while cursors.generation() == 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(cursors.generation(), 1)
            self.assertEqual(cursors.touched_cached(wt, 60), rows)
            self.assertEqual(cursors.touched.call_count, 1)


class BackgroundScanTest(BoardBase):
    """live.serve() turns on the background token scan: update() answers from the saved ledger
    at once, and the scan's result lands as a new generation."""

    def test_scan_runs_behind_and_lands(self):
        root = self.tmp / "logs" / "claude_code" / "C--home"
        root.mkdir(parents=True)
        day = "2026-10-12"  # after the shipped all-time start
        (root / "a.jsonl").write_text(cc("m1", day) + "\n", encoding="utf-8")
        gate = threading.Event()
        real = usage_ledger._scan

        def slow(*a):
            gate.wait(5)
            return real(*a)
        with mock.patch.dict(usage_ledger._mem, clear=True), \
                mock.patch.dict(usage_ledger._bg, {"on": True, "thread": None, "gen": 0}), \
                mock.patch.object(usage_ledger, "_scan", side_effect=slow):
            gen = usage_ledger.generation()
            first = usage_ledger.update({}, self.now)["days"]
            self.assertEqual(first, {})  # not held up by the scan
            gate.set()
            deadline = time.monotonic() + 5
            while usage_ledger.generation() == gen and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(usage_ledger.generation(), gen + 1)
            got = usage_ledger.update({}, self.now)["days"].get(day, {})
            self.assertEqual(got.get("claude", {}).get("in"), 10, "the scan's totals are served after it lands")
            self.assertFalse((self.review / BOARD["tokens"]["ledger"]).exists())  # the page never writes


class ParkedReasonTest(BoardBase):
    """A parked task's why file that is empty, not text, unreadable or gone mid-read keeps the
    task listed with its own unavailable line; the other cards render and a fixed file clears
    it (Codex review, 20 Nov 2026). The fixture's t-parked is 'Badger sett repair'."""
    WAIT = SHIPPED["snapshot"]["waiting"]
    GONE = WAIT["reason_unavailable"]
    WHY = "parked/t-parked.why.txt"

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def parked(self) -> dict:
        d = self.live.collect()
        (row,) = [n for n in self.snap.waiting_items(self.snap.tables(["tasks"])["tasks"]) if n["kind"] == "parked"]
        self.assertIn("Badger sett repair", row["item"])
        cards = {c["key"]: c["html"] for c in d["board"]["cards"]}
        self.assertIn("Badger sett repair", cards["tree"])
        self.assertIn("Kestrel box build", cards["projects"])  # the rest of the board still renders
        self.assertNotIn(board.e(WORDS["cant_build"].format(why="")), cards["do_next"])
        json.dumps(d)
        return row

    def assert_unavailable(self, problem: str, line: str):
        row = self.parked()
        self.assertEqual(row.get("reason_problem"), problem)
        self.assertEqual(row["reason"], line)
        self.assertIn(line[:self.WAIT["reason_chars"]], row["item"])
        (self.review / self.WHY).unlink() if (self.review / self.WHY).is_file() else (self.review / self.WHY).rmdir()
        w(self.review, self.WHY, "PARKED gate failed twice\n")  # fixed: the warning clears
        row = self.parked()
        self.assertEqual(row["reason"], "gate failed twice")
        self.assertNotIn("reason_problem", row)

    def test_healthy_reason(self):
        row = self.parked()
        self.assertEqual(row["reason"], "gate failed twice")
        self.assertNotIn("reason_problem", row)

    def test_empty_file(self):
        w(self.review, self.WHY, "")
        self.assert_unavailable("empty", self.GONE["empty"])

    def test_only_a_stamp(self):
        w(self.review, self.WHY, "PARKED \n  \n")
        self.assert_unavailable("empty", self.GONE["empty"])

    def test_reason_on_a_later_line_and_a_bom(self):
        (self.review / self.WHY).write_bytes("﻿PARKED \n\nneeds a new key\n".encode("utf-8"))
        self.assertEqual(self.parked()["reason"], "needs a new key")

    def test_malformed_bytes(self):
        (self.review / self.WHY).write_bytes(b"PARKED \xff\xfe broken \x80\n")
        self.assert_unavailable("undecodable", self.GONE["undecodable"].format(encoding=self.WAIT["reason_encoding"]))

    def test_unreadable(self):
        (self.review / self.WHY).unlink()
        (self.review / self.WHY).mkdir()  # a folder where the reason should be
        row = self.parked()
        self.assertEqual(row["reason_problem"], "unreadable")
        self.assertTrue(row["reason"].startswith(self.GONE["unreadable"].split("{")[0]))
        self.assert_unavailable("unreadable", row["reason"])

    def test_access_denied(self):
        real = Path.read_bytes

        def deny(p):
            if p.name.endswith(".why.txt"):
                raise PermissionError(13, "denied")
            return real(p)
        with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=deny):
            row = self.parked()
        self.assertEqual(row["reason"], self.GONE["unreadable"].format(why="PermissionError"))

    def test_gone_between_the_look_and_the_read(self):
        real = Path.read_bytes

        def vanish(p):
            if p.name.endswith(".why.txt"):  # exists() said yes; it went before the read
                raise FileNotFoundError(2, "gone")
            return real(p)
        with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=vanish):
            row = self.parked()
        self.assertEqual((row["reason"], row["reason_problem"]), (self.GONE["gone"], "gone"))
        w(self.review, self.WHY, "PARKED gate failed twice\n")
        self.assertNotIn("reason_problem", self.parked())

    def test_waiting_list_that_raises_costs_only_do_next_its_needs(self):
        with mock.patch.object(board.snapshot, "waiting_items", side_effect=RuntimeError("bug")):
            d = self.live.collect()
        cards = {c["key"]: c["html"] for c in d["board"]["cards"]}
        line = board.e(WORDS["cant_needs"].format(why="RuntimeError"))
        self.assertIn(line, cards["do_next"])
        self.assertNotIn(board.e(WORDS["cant_build"].format(why="RuntimeError")), cards["do_next"])
        for k, html in cards.items():
            if k != "do_next":
                self.assertNotIn(line, html, k)
        self.assertIn("Kestrel box build", cards["projects"])
        d = self.live.collect()  # the bug gone: the line goes too
        self.assertNotIn(line, {c["key"]: c["html"] for c in d["board"]["cards"]}["do_next"])


class WatchRaceTest(BoardBase):
    """A watched folder that vanishes between the glob and its listing, or denies access, costs
    only its own entries in the change check: /data still answers (cold: built anyway; warm: the
    last good board), the other watches still see changes, the stamp names the folder and turns
    amber, and the next poll lists it again (Codex review, 20 Nov 2026)."""
    FRESH = SHIPPED_LIVE["fresh"]

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        self.broken = {}  # folder name -> the error its listing raises

    def flaky(self):
        """Path.iterdir and the .review glob, failing for the folders in self.broken, only in
        live.fingerprint (the race is between its glob and its listing; collect reads on its own)."""
        real_iter, real_glob, live = Path.iterdir, Path.glob, self.live

        def from_fingerprint() -> bool:
            import sys
            f = sys._getframe(1)
            while f:
                if f.f_code.co_name in ("fingerprint", "listing") and f.f_globals.get("__name__") == live.__name__:
                    return True
                f = f.f_back
            return False

        def iterdir(p):
            if p.name in self.broken and from_fingerprint():
                raise self.broken[p.name]
            return real_iter(p)

        def glob(p, pat, *a, **k):
            if pat in self.broken and from_fingerprint():
                raise self.broken[pat]
            return real_glob(p, pat, *a, **k)
        return mock.patch.multiple(Path, iterdir=iterdir, glob=glob)

    def test_cold_build_with_a_folder_denied(self):
        self.broken = {"queue": PermissionError(13, "Access is denied")}
        hub = self.live.Hub()
        with self.flaky():
            v, d = hub.get()
        self.assertEqual(v, 1)
        self.assertIn("board", d)
        self.assertEqual(hub.stamp()["unwatched"], self.FRESH["words"]["unwatched"].format(what="queue"))

    def test_cold_build_is_served_while_a_folder_is_gone(self):
        self.broken = {"archive": FileNotFoundError(2, "gone")}
        srv = self.serve()
        with self.flaky():
            code, _, body = self.get(srv, "/data")
        self.assertEqual(code, 200)
        self.assertIn("archive", json.loads(body)["fresh"]["unwatched"])

    def test_warm_board_survives_and_the_folder_comes_back(self):
        hub = self.live.Hub()
        v, good = hub.get()
        self.assertEqual(hub.stamp()["unwatched"], "")
        self.broken = {"queue": FileNotFoundError(2, "gone")}
        with self.flaky(), mock.patch.object(self.live, "collect", side_effect=RuntimeError("mid-race")):
            self.assertEqual(hub.get(), (v, good))  # the last good board, not a raise
            self.assertIn("queue", hub.stamp()["unwatched"])
        with self.flaky():  # the other watches still see a change, and the build lands
            fp = hub.fp
            w(self.review, "runner.log", "changed\n")
            hub.get()
            self.assertNotEqual(hub.fp, fp)
            self.assertIn("queue", hub.stamp()["unwatched"])
        built = hub.built
        hub.get()  # listed again: counted as a change, rebuilt, and the stamp clears
        self.assertEqual(hub.built, built + 1)
        self.assertEqual(hub.stamp()["unwatched"], "")

    def test_a_denied_glob_and_a_vanished_subfolder(self):
        day = str(self.now.date())
        w(self.review, f"archive/{day}/t.md", "x")
        self.broken = {"state.json": PermissionError(13, "denied"), day: FileNotFoundError(2, "gone")}
        miss = []
        with self.flaky():
            fp = self.live.fingerprint(miss)
        self.assertEqual(miss, ["state.json", f"archive/{day}"])
        self.assertIn(str(self.review / "runner.log"), [s[0] for s in fp])  # the unaffected watches

    def test_more_than_the_cap_are_counted(self):
        f = self.FRESH
        cap = f["unwatched_max"]
        names = [f"f{i}" for i in range(cap + 2)]
        what = f["unwatched_more"].format(what=f["unwatched_join"].join(names[:cap]), n=2)
        self.assertEqual(self.live.unwatched_text(names), f["words"]["unwatched"].format(what=what))
        self.assertEqual(self.live.unwatched_text([]), "")

    def test_a_fingerprint_that_raises_keeps_the_board(self):
        hub = self.live.Hub()
        v, good = hub.get()
        with mock.patch.object(self.live, "fingerprint", side_effect=RuntimeError("bug")):
            self.assertEqual(hub.get(), (v, good))
        with mock.patch.object(self.live, "fingerprint", side_effect=RuntimeError("bug")):
            v2, d = self.live.Hub().get()  # cold: built anyway
        self.assertIn("board", d)

    def test_the_settings_are_config_with_defaults(self):
        defaults = json.loads((Path(board.__file__).parent / "config_defaults.json").read_text(encoding="utf-8"))
        df = defaults["live"]["fresh"]
        for k in ("unwatched_max", "unwatched_join", "unwatched_more"):
            self.assertEqual(self.FRESH[k], df[k])
        self.assertEqual(self.FRESH["words"]["unwatched"], df["words"]["unwatched"])
        js = (Path(board.__file__).parent / SHIPPED_LIVE["page_dir"] / "app.js").read_text(encoding="utf-8")
        self.assertIn("f.unwatched", js)


if __name__ == "__main__":
    import unittest
    unittest.main()
