"""python -m unittest atrium.test_fresh -v

Robustness (atrium/ROADMAP.md "Fix what's broken, part 3", Chuen 18 Nov 2026: the page needed a
manual reload after the server restarted). Here: every copy of the data says which server run
built it, when, and what the page's own files are, so a page that meets another run starts afresh
and one whose files changed reloads; the stream tells the browser how long to wait before asking
again and sends a quiet stamp between updates; a build that fails leaves the 'last updated' time
where it was (the page turns it amber); the header has the stamp's place; the page script keeps
its own retry, its silence check and a guard around every step of a redraw; and the settings are
config, with the same keys in the defaults file.
Temp .review, temp vault, a fixed clock (noon, 15 Jun 2026); no browser, no Ollama, no network."""
import http.client
import json
import re
import shutil
import time
from pathlib import Path
from unittest import mock

from atrium import conf
from atrium.test_board import BoardBase, fixture
from atrium.test_live import SHIPPED, w

FRESH = SHIPPED["live"]["fresh"]
HERE = Path(__file__).resolve().parent
PAGE = HERE / SHIPPED["live"]["page_dir"]


class Base(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def data(self, srv):
        code, _, body = self.get(srv, "/data")
        self.assertEqual(code, 200)
        return json.loads(body)


class StampTest(Base):
    """What /data and the stream say about how fresh the data is."""

    def test_data_carries_the_run_the_build_time_and_the_page_settings(self):
        f = self.data(self.serve())["fresh"]
        self.assertEqual(f["built"], self.now.strftime(FRESH["time_format"]))
        self.assertIsInstance(f["age_s"], int)
        self.assertLess(f["age_s"], 60)
        self.assertEqual(len(f["page"]), FRESH["stamp_chars"])
        self.assertTrue(f["boot"])
        for k in FRESH["page"]:  # what app.js reads: the waits, the limits and the words, all the config's
            self.assertEqual(f[k], FRESH[k], k)

    def test_nothing_built_yet_has_no_time(self):
        s = self.live.Hub().stamp()
        self.assertEqual((s["built"], s["age_s"]), ("", None))

    def test_a_failed_build_leaves_the_time_where_it_was(self):
        hub = self.live.Hub()
        hub.get()
        first = hub.stamp()
        hub.at -= 500  # as if that build was 500 s ago
        w(self.review, "runner.log", "changed\n")  # a new fingerprint: it tries to rebuild
        with mock.patch.object(self.live, "collect", side_effect=RuntimeError("bug")):
            hub.get()
            late = hub.stamp()
        self.assertEqual(late["built"], first["built"])
        self.assertGreaterEqual(late["age_s"], 500)
        self.assertGreater(late["age_s"], FRESH["amber_after_s"])  # the page shows it amber
        hub.get()  # the bug is gone: built again, fresh again
        self.assertLess(hub.stamp()["age_s"], 60)

    def test_each_server_run_has_its_own_id(self):
        a, b = self.live.Hub(), self.live.Hub()
        self.assertNotEqual(a.boot, b.boot)
        self.assertEqual(a.stamp()["boot"], a.boot)

    def test_a_restarted_server_is_another_run_with_the_same_version(self):
        """The bug behind the manual reload: a new server counts its versions from 1 again, so the
        page could not tell its data from the old server's. The run's id is what differs."""
        one, two = self.data(self.serve()), self.data(self.serve())
        self.assertEqual(one["version"], two["version"])
        self.assertNotEqual(one["fresh"]["boot"], two["fresh"]["boot"])
        self.assertEqual(one["fresh"]["page"], two["fresh"]["page"])  # same page files: no reload

    def test_the_page_stamp_changes_when_a_page_file_does(self):
        copy = self.tmp / "app"
        shutil.copytree(PAGE, copy / SHIPPED["live"]["page_dir"])
        with mock.patch.object(self.live, "HERE", copy):
            before = self.live.page_stamp()
            self.assertEqual(before, self.live.page_stamp())
            with open(copy / SHIPPED["live"]["page_dir"] / "app.js", "a", encoding="utf-8") as f:
                f.write("\n// changed\n")
            self.assertNotEqual(self.live.page_stamp(), before)

    def test_a_broken_run_in_claude_costs_its_button_not_the_page(self):
        from atrium import run_claude
        srv = self.serve()
        with mock.patch.object(run_claude, "page_cfg", side_effect=RuntimeError("bug")):
            d = self.data(srv)
        self.assertIsNone(d["run"])
        self.assertIn("board", d)


class StreamTest(Base):
    def lines(self, srv, seconds):
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("GET", "/events")
        r = c.getresponse()
        out, deadline = [], time.monotonic() + seconds
        while time.monotonic() < deadline:
            line = r.fp.readline()
            if not line:
                break
            out.append(line.decode("utf-8"))
        c.close()
        return out

    def test_the_stream_starts_with_the_retry_wait(self):
        self.assertEqual(self.lines(self.serve(), 0.3)[0], f'retry: {FRESH["retry_ms"]}\n')

    def test_a_quiet_stream_sends_the_stamp_and_not_the_board_again(self):
        lines = self.lines(self.serve(), 1.2)  # past keepalive_s (0.5 in these tests)
        at = lines.index("event: stamp\n")
        self.assertEqual(lines[at - 1], ": keepalive\n")
        beat = json.loads(lines[at + 1][len("data: "):])
        self.assertEqual(sorted(beat), ["age_s", "boot", "built", "code", "day", "now_h", "page", "unwatched"])
        self.assertEqual(beat["built"], self.now.strftime(FRESH["time_format"]))
        self.assertEqual(beat["day"], self.now.date().isoformat())
        first = json.loads(next(l for l in lines if l.startswith("data: "))[len("data: "):])
        self.assertEqual(beat["boot"], first["fresh"]["boot"])


class ConfigTest(Base):
    def test_defaults_file_has_the_same_keys(self):
        d = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["fresh"]
        real = {k: v for k, v in FRESH.items() if not k.startswith("_")}
        self.assertEqual(sorted(d), sorted(real))
        self.assertEqual(sorted(d["words"]), sorted(real["words"]))
        self.assertLess(SHIPPED["live"]["keepalive_s"], real["silent_s"])  # a quiet stream is not a dead one
        self.assertLess(SHIPPED["live"]["refresh_s"], real["amber_after_s"])  # nor is a normal wait old data

    def test_a_config_without_the_keys_uses_the_defaults(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        del cfg["live"]["fresh"]
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        f = self.data(self.serve())["fresh"]
        self.assertEqual(f["retry_ms"], FRESH["retry_ms"])
        self.assertEqual(f["words"], FRESH["words"])

    def test_config_wins_over_the_defaults(self):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["live"]["fresh"] = {"amber_after_s": 7, "words": {"updated": "built {time}"}}
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        f = self.data(self.serve())["fresh"]
        self.assertEqual(f["amber_after_s"], 7)
        self.assertEqual(f["words"]["updated"], "built {time}")
        self.assertEqual(f["words"]["old"], FRESH["words"]["old"])


class PageTest(Base):
    """The header has the stamp's place; app.js fills it, reconnects by itself and guards each step."""

    def setUp(self):
        super().setUp()
        self.js = (PAGE / "app.js").read_text(encoding="utf-8")

    def test_the_header_has_one_empty_stamp(self):
        header = self.live.collect()["board"]["header"]
        self.assertEqual(header.count('<span id="stamp"></span>'), 1)

    def test_the_time_is_not_in_the_board_so_a_rebuild_alone_is_no_update(self):
        hub = self.live.Hub()
        v, _ = hub.get()
        hub.at -= self.live._c()["refresh_s"] + 1  # refresh_s passed: it builds again, nothing changed
        with mock.patch.object(self.live, "collect", wraps=self.live.collect) as col:
            self.assertEqual(hub.get()[0], v)
            self.assertEqual(col.call_count, 1)

    def test_the_page_reconnects_by_itself(self):
        for needle in ("function again()", "f.retry_grow", "f.retry_ms", "f.retry_max_ms", "f.silent_s",
                       "mine.onerror = () => { if (es === mine) again(); }", 'addEventListener("stamp"',
                       "f.boot !== was.boot", "f.reload_on_new_page && f.page !== loaded", "location.reload()",
                       'addEventListener("online"'):
            self.assertIn(needle, self.js, needle)

    def test_a_new_stream_is_not_judged_by_the_last_ones_silence(self):
        """Found on review, 18 Nov 2026: after a silent stream was dropped, the next one was opened
        with the old 'last heard' time, so the silence check closed it again on the next tick."""
        connect = self.js.split("function connect()")[1].split("\n}\n")[0]
        opened = connect.index('new EventSource("events")')
        self.assertIn("heard = Date.now();", connect[opened:].split("\n")[1])

    def test_the_stamp_and_its_amber_come_from_the_data(self):
        for needle in ('$("stamp")', "f.amber_after_s", "f.amber_in_game_mode", "f.words.old", "f.words.updated",
                       'classList.toggle("warn", old)'):
            self.assertIn(needle, self.js, needle)
        for word in FRESH["words"].values():  # no word of its own
            self.assertNotIn(word.split("{")[0].strip(), self.js)
        for n in (FRESH["retry_max_ms"], FRESH["amber_after_s"]):  # nor a number
            self.assertIsNone(re.search(rf"\b{n}\b", self.js), n)

    def test_every_step_of_a_redraw_is_guarded(self):
        draw = self.js.split("function draw()")[1].split("\n}\n")[0]
        for step in ("theme", "rings", "cards", "dress", "favicon", "clock", "timers", "place", "stamp", "live"):
            self.assertRegex(draw, rf"guard\({step}\b|\[[^\]]*\b{step}\b[^\]]*\]\) guard\(step\)", step)
        self.assertIn("guard(card, el, c)", self.js)  # one card that fails: the others are still drawn
        tick = self.js.split("function tick()")[1].split("\n}\n")[0]
        self.assertIn("guard(step)", tick)  # a clock or timer that throws does not stop the ticking
        self.assertIn("setTimeout(tick", tick)


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=2)
