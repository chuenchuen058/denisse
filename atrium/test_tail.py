"""python -m unittest atrium.test_tail -v

Bounded growing-log reads (atrium/ROADMAP.md "Bound growing-log reads", Codex review 20 Nov 2026):
snapshot.tail reads only the end of a log, in snapshot.tail chunk_bytes steps and never more than
max_bytes, keeps only the lines asked for and only cache_files answers, and says when its window
held fewer whole lines than asked rather than passing that off as the whole tail. Rotation,
truncation, long lines, CRLF, a BOM and UTF-8 characters across a chunk edge; then the Loop card
and the board's runner.log cards saying a cut tail. Temp files only, synthetic logs."""
import builtins
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import board, loop, snapshot
from atrium.test_board import BOARD, BoardBase, fixture, section
from atrium.test_hub_robust import keys
from atrium.test_loop import BUILDING, Base as LoopBase, C as LOOP, SESSION
from atrium.test_atrium_config import full_config

SHIPPED = full_config()["snapshot"]["tail"]  # config.json over config_defaults.json


class Counting:
    """open() for snapshot that counts the bytes read from the files it opens."""

    def __init__(self):
        self.read = 0
        self.opened = 0

    def __call__(self, *a, **k):
        f = builtins.open(*a, **k)
        self.opened += 1
        real, outer = f.read, self

        def read(n=-1):
            got = real(n)
            outer.read += len(got)
            return got
        f.read = read
        return f


class TailBase(unittest.TestCase):
    cfg = {"chunk_bytes": 4096, "max_bytes": 65536, "cache_files": 4, "retries": 2,
           "encoding": "utf-8-sig", "errors": "replace"}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        snapshot._tail_cache.clear()
        snapshot._tails.clear()
        self.addCleanup(snapshot._tail_cache.clear)
        self.addCleanup(snapshot._tails.clear)
        p = mock.patch.object(snapshot, "tail_cfg", side_effect=lambda: dict(self.cfg))
        p.start()
        self.addCleanup(p.stop)

    def write(self, name: str, data, mode="wb") -> Path:
        p = self.tmp / name
        with open(p, mode) as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    def counted(self, p: Path, n: int):
        c = Counting()
        with mock.patch.object(snapshot, "open", c, create=True):
            got = snapshot.tail(p, n)
        return got, c


class BoundedReadTest(TailBase):
    def big(self, lines=200_000) -> tuple[Path, list[str]]:
        rows = [f"2026-06-15T{i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d} line {i} " + "x" * (i % 40)
                for i in range(lines)]
        return self.write("runner.log", "\n".join(rows) + "\n"), rows

    def test_a_large_log_reads_only_its_end(self):
        p, rows = self.big()
        self.assertGreater(p.stat().st_size, 10 * self.cfg["max_bytes"])
        got, c = self.counted(p, 400)
        self.assertEqual(got.lines, rows[-400:])
        self.assertTrue(got.complete)
        self.assertLessEqual(c.read, self.cfg["max_bytes"] + 1)  # + the byte before the window
        self.assertEqual(got.read, c.read)
        # what 400 lines take, rounded up to whole chunks, not the file
        need = len("\n".join(rows[-401:]).encode()) + 1
        self.assertLessEqual(c.read, need + self.cfg["chunk_bytes"])

    def test_the_same_file_again_is_not_read(self):
        p, rows = self.big(5000)
        snapshot.tail(p, 100)
        got, c = self.counted(p, 100)
        self.assertEqual((c.read, got.read), (0, 0))
        self.assertEqual(got.lines, rows[-100:])

    def test_an_append_reads_the_end_again_and_sees_the_new_line(self):
        p, rows = self.big(5000)
        snapshot.tail(p, 50)
        with open(p, "ab") as f:
            f.write(b"2026-06-15T12:00:00 appended\n")
        got, c = self.counted(p, 50)
        self.assertEqual(got.lines[-1], "2026-06-15T12:00:00 appended")
        self.assertEqual(got.lines[:-1], rows[-49:])
        self.assertLessEqual(c.read, 2 * self.cfg["chunk_bytes"])

    def test_fewer_lines_than_asked_in_the_window_is_partial(self):
        long = ["L%d " % i + "y" * 1000 for i in range(200)]  # 200 KB of 1 KB lines, 64 KB window
        p = self.write("long.log", "\n".join(long) + "\n")
        got, c = self.counted(p, 150)
        self.assertFalse(got.complete)
        self.assertLessEqual(c.read, self.cfg["max_bytes"] + 1)
        self.assertEqual(got.window, self.cfg["max_bytes"])
        self.assertEqual(got.lines, long[-len(got.lines):])  # every line shown is whole
        self.assertLess(len(got.lines), 150)
        self.assertGreater(len(got.lines), 50)

    def test_a_line_longer_than_the_window_is_never_shown_cut(self):
        p = self.write("one.log", "first\n" + "z" * (3 * self.cfg["max_bytes"]) + "\n")
        got = snapshot.tail(p, 5)
        self.assertEqual(got.lines, [])
        self.assertFalse(got.complete)
        p = self.write("two.log", "z" * (3 * self.cfg["max_bytes"]) + "\nlast one\n")
        got = snapshot.tail(p, 5)
        self.assertEqual(got.lines, ["last one"])
        self.assertFalse(got.complete)

    def test_a_short_file_is_whole_and_complete(self):
        p = self.write("short.log", "a\nb\nc")
        self.assertEqual(snapshot.tail(p, 10), snapshot.Tail(["a", "b", "c"], True, 5, 5))
        self.assertEqual(snapshot.tail(p, 2).lines, ["b", "c"])
        self.assertEqual(snapshot.tail(p, 0), snapshot.Tail([], True, 0, 0))
        self.assertEqual(snapshot.tail(self.write("empty.log", b""), 3), snapshot.Tail([], True, 0, 0))

    def test_a_window_that_starts_on_a_line_start_keeps_that_line(self):
        self.cfg = dict(self.cfg, chunk_bytes=4, max_bytes=8)
        p = self.write("x.log", "000\n111\n222\n")  # the window is "111\n222\n", just after a break
        self.assertEqual(snapshot.tail(p, 2), snapshot.Tail(["111", "222"], True, 9, 8))
        snapshot._tail_cache.clear()
        self.cfg = dict(self.cfg, max_bytes=7)  # "11\n222\n": "111" is cut, so it is not shown
        self.assertEqual(snapshot.tail(p, 2), snapshot.Tail(["222"], False, 8, 7))

    def test_a_missing_file_raises_and_tail_lines_gives_nothing(self):
        with self.assertRaises(OSError):
            snapshot.tail(self.tmp / "nope.log", 3)
        self.assertEqual(snapshot.tail_lines(self.tmp / "nope.log", 3), [])


class ShapeTest(TailBase):
    def test_crlf_lone_cr_and_a_bom(self):
        p = self.write("w.log", b"\xef\xbb\xbfone\r\ntwo\rthree\r\n")
        self.assertEqual(snapshot.tail(p, 5).lines, ["one", "two", "three"])

    def test_crlf_split_at_the_window_edge(self):
        self.cfg = dict(self.cfg, chunk_bytes=5, max_bytes=5)
        p = self.write("w.log", b"aaaa\r\nbb\r\n")  # the window "\nbb\r\n" starts inside the first CRLF
        got = snapshot.tail(p, 3)
        self.assertEqual(got.lines, ["bb"])
        self.assertFalse(got.complete)

    def test_utf8_characters_across_chunk_edges(self):
        rows = [f"{i} café 日本語 ✅ " + "é" * (i % 7) for i in range(3000)]
        p = self.write("u.log", "\n".join(rows) + "\n")
        for chunk in (1, 2, 3, 5, 7, 4096):
            self.cfg = dict(self.cfg, chunk_bytes=chunk)
            snapshot._tail_cache.clear()
            got = snapshot.tail(p, 40)
            self.assertEqual(got.lines, rows[-40:], chunk)
            self.assertNotIn(chr(0xFFFD), "".join(got.lines))  # no character split by a chunk edge

    def test_the_window_edge_inside_a_character_is_dropped_with_its_line(self):
        self.cfg = dict(self.cfg, chunk_bytes=4096, max_bytes=10)
        p = self.write("u.log", ("日本語日本語\nok\n").encode())  # the window starts mid-character
        got = snapshot.tail(p, 5)
        self.assertEqual(got.lines, ["ok"])
        self.assertFalse(got.complete)


class RotateTest(TailBase):
    def test_truncated_then_regrown_is_read_afresh(self):
        p = self.write("r.log", "".join(f"old {i}\n" for i in range(500)))
        self.assertEqual(snapshot.tail(p, 2).lines, ["old 498", "old 499"])
        self.write("r.log", "new 0\n")
        self.assertEqual(snapshot.tail(p, 2), snapshot.Tail(["new 0"], True, 6, 6))

    def test_rotated_to_a_new_file_of_the_same_size_and_time(self):
        p = self.write("r.log", "aaaa\nbbbb\n")
        st = p.stat()
        self.assertEqual(snapshot.tail(p, 1).lines, ["bbbb"])
        os.replace(p, self.tmp / "r.log.1")
        q = self.write("r.log", "cccc\ndddd\n")
        os.utime(q, ns=(st.st_atime_ns, st.st_mtime_ns))
        if q.stat().st_ino == st.st_ino:
            self.skipTest("this file system gives no inode numbers")
        self.assertEqual(snapshot.tail(q, 1).lines, ["dddd"])

    def test_shrinking_while_read_is_read_again(self):
        p = self.write("s.log", "".join(f"line {i}\n" for i in range(100)))
        real = snapshot._read_end
        calls = []

        def once(f, size, n, chunk, cap):
            calls.append(size)
            if len(calls) == 1:
                raise snapshot._Moved(7)
            return real(f, size, n, chunk, cap)
        with mock.patch.object(snapshot, "_read_end", side_effect=once):
            got = snapshot.tail(p, 3)
        self.assertEqual(got.lines, ["line 97", "line 98", "line 99"])
        self.assertEqual(len(calls), 2)
        self.assertGreater(got.read, 7)

    def test_shrinking_under_every_read_is_partial_and_empty(self):
        p = self.write("s.log", "a\nb\n")
        with mock.patch.object(snapshot, "_read_end", side_effect=snapshot._Moved(1)):
            got = snapshot.tail(p, 3)
        self.assertEqual(got, snapshot.Tail([], False, self.cfg["retries"] + 1, 0))
        self.assertEqual(snapshot._tail_cache, {})

    def test_a_real_short_read_is_noticed(self):
        p = self.write("s.log", "a\nb\nc\n")

        class Short:
            def __init__(self, f):
                self.f = f

            def seek(self, n):
                return self.f.seek(n)

            def read(self, n):
                return self.f.read(n)[:-1]
        with open(p, "rb") as f:
            with self.assertRaises(snapshot._Moved):
                snapshot._read_end(Short(f), 6, 3, 4, 100)


class CacheBoundTest(TailBase):
    def test_only_cache_files_answers_are_kept_and_only_their_lines(self):
        big = "".join(f"row {i} " + "q" * 50 + "\n" for i in range(5000))
        paths = [self.write(f"f{i}.log", big) for i in range(10)]
        for p in paths:
            snapshot.tail(p, 3)
        self.assertEqual(len(snapshot._tail_cache), self.cfg["cache_files"])
        self.assertEqual([k[0] for k in snapshot._tail_cache], [str(p) for p in paths[-4:]])
        for _key, kept in snapshot._tail_cache.values():
            self.assertEqual(len(kept.lines), 3)
            self.assertEqual(kept.read, 0)
        self.assertNotIn(str(paths[0]), snapshot._texts)  # the whole text is not kept any more

    def test_a_used_answer_stays_while_others_go(self):
        paths = [self.write(f"f{i}.log", f"{i}\n") for i in range(5)]
        for p in paths[:4]:
            snapshot.tail(p, 1)
        snapshot.tail(paths[0], 1)  # used again: newest
        snapshot.tail(paths[4], 1)
        self.assertIn((str(paths[0]), 1), snapshot._tail_cache)
        self.assertNotIn((str(paths[1]), 1), snapshot._tail_cache)

    def test_tail_chars_is_bounded_too(self):
        paths = [self.write(f"c{i}.log", "abc" * 10_000) for i in range(6)]
        for p in paths:
            c = Counting()
            with mock.patch.object(snapshot, "open", c, create=True):
                self.assertEqual(snapshot.tail_chars(p, 10), ("abc" * 10_000)[-10:])
            self.assertLessEqual(c.read, 40)
        self.assertEqual(len(snapshot._tails), self.cfg["cache_files"])

    def test_zero_cache_files_keeps_nothing(self):
        self.cfg = dict(self.cfg, cache_files=0)
        snapshot.tail(self.write("z.log", "a\n"), 1)
        self.assertEqual(len(snapshot._tail_cache), 0)


class ConfigTest(unittest.TestCase):
    def test_the_defaults_file_and_config_agree(self):
        d = json.loads(Path(__file__).with_name("config_defaults.json").read_text(encoding="utf-8"))["snapshot"]["tail"]
        strip = lambda x: {k: v for k, v in x.items() if not k.startswith("_")}  # noqa: E731
        self.assertEqual(strip(d), strip(SHIPPED))
        for k in ("chunk_bytes", "max_bytes", "cache_files", "retries", "encoding", "errors"):
            self.assertIn(k, SHIPPED)

    def test_an_older_config_copy_without_tail_gets_the_defaults(self):
        with mock.patch.object(snapshot.conf, "load", return_value={"snapshot": {}}):
            c = snapshot.tail_cfg()
        self.assertEqual(c["max_bytes"], SHIPPED["max_bytes"])

    def test_config_wins_key_by_key(self):
        with mock.patch.object(snapshot.conf, "load", return_value={"snapshot": {"tail": {"max_bytes": 5}}}):
            c = snapshot.tail_cfg()
        self.assertEqual((c["max_bytes"], c["chunk_bytes"]), (5, SHIPPED["chunk_bytes"]))


class LoopCardTest(LoopBase):
    """The Loop card says when loop.log or the session log's end was cut short."""

    def setUp(self):
        super().setUp()
        snapshot._tail_cache.clear()
        self.addCleanup(snapshot._tail_cache.clear)

    def small(self, max_bytes):
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["snapshot"]["tail"].update(max_bytes=max_bytes, chunk_bytes=64)
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")

    def word(self, file, lines, kb):
        return board.e(LOOP["words"]["reason"]["log_partial"].format(kb=kb, file=file, lines=lines))

    def test_a_whole_tail_says_nothing(self):
        self.log(BUILDING)
        self.session()
        self.loops(self.demo())
        card = self.card()
        self.assertNotIn(board.e(LOOP["words"]["reason"]["log_partial"].split("{")[0]), card)

    def test_a_cut_loop_log_says_so_and_still_reads_its_last_lines(self):
        self.log(["junk " + "j" * 3000] * 3 + BUILDING)  # long lines before: the window holds the end only
        self.session()
        self.loops(self.demo())
        self.small(2048)
        card = self.card()
        self.assertIn(self.word(LOOP["log_file"], LOOP["log_lines"], 2), card)
        self.assertIn(board.e(LOOP["words"]["state"]["building"]), card)
        self.assertNotIn(self.word("session-0615-1140-03.log", LOOP["session_tail_lines"], 2), card)

    def test_a_cut_session_log_says_so(self):
        self.log(BUILDING)
        self.session(body="x" * 5000 + "\n" + SESSION)
        self.loops(self.demo())
        self.small(1024)
        card = self.card()
        self.assertIn(self.word("session-0615-1140-03.log", LOOP["session_tail_lines"], 1), card)
        self.assertIn('<span class="t">Edit</span>', card)  # the whole lines that were read still count

    def test_a_loop_log_of_one_huge_line_says_no_lines_and_why(self):
        self.log(["z" * 8000])
        self.loops(self.demo())
        self.small(1024)
        card = self.card()
        self.assertIn(self.word(LOOP["log_file"], LOOP["log_lines"], 1), card)


class BoardCardsTest(BoardBase):
    """runner.log's end cut short shows words.cant_tail on runner_log.cards, nowhere else."""

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        snapshot._tail_cache.clear()
        self.addCleanup(snapshot._tail_cache.clear)

    def test_a_cut_runner_log_says_so_on_its_cards_only(self):
        rl, words = BOARD["runner_log"], BOARD["words"]
        log = self.review / rl["file"]
        old = log.read_text(encoding="utf-8") if log.exists() else ""
        log.write_text("x" * 4000 + "\n" + old, encoding="utf-8")
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        cfg["snapshot"]["tail"].update(max_bytes=len(old.encode()) + 100, chunk_bytes=256)
        cfg["live"]["board"]["runner_log"]["lines"] = max(1, len(old.splitlines())) + 5
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")
        page = self.page()
        n = cfg["live"]["board"]["runner_log"]["lines"]
        kb = max(1, round((len(old.encode()) + 100) / 1024))
        line = board.e(words["cant_tail"].format(kb=kb, name=rl["file"], lines=n))
        seen = 0
        for c in BOARD["cards"]:
            for k in keys(c["id"]):
                body = section(page, k)
                if body:
                    (self.assertIn if c["id"] in rl["cards"] else self.assertNotIn)(line, body, k)
                    seen += c["id"] in rl["cards"]
        self.assertGreaterEqual(seen, 3)

    def test_a_whole_runner_log_says_nothing(self):
        page = self.page()
        self.assertNotIn(board.e(BOARD["words"]["cant_tail"].split("{")[0]), page)


if __name__ == "__main__":
    unittest.main()
