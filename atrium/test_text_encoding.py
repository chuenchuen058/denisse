"""python -m unittest atrium.test_text_encoding -v

The live page's text arrives as it was written (roadmap: fix what's broken, part 1). Read outside
the browser on 18 Nov 2026, /data showed "Limits &amp; resets", "who&#x27;s", "�" for the middle
dot and the ellipsis, and "??" for the Needs a look icon. The page in a browser was right: the
entities are the one HTML escape inside each card's html, and the rest was UTF-8 bytes decoded as
something else. These tests hold all of it in place: the board escapes once (a reader sees
"&", "'", the dot, the ellipsis and the icon), nothing on it is U+FFFD or "??", and what the
server sends is ASCII-only JSON, so no reader can decode it wrongly.
Temp .review, temp vault, a fixed clock; no Ollama, no GPU, no network beyond loopback."""
import html
import http.client
import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

from atrium import board, conf
from atrium.test_board import BOARD, BoardBase, fixture, read
from atrium.test_live import SHIPPED, task, w

HERE = Path(__file__).resolve().parent
BAD = "�"  # what a wrong decode leaves behind
ENTITY = re.compile(r"&(?:[a-zA-Z][a-zA-Z0-9]*|#[0-9]+|#[xX][0-9a-fA-F]+);")  # an entity shown as text
AWKWARD = "Tom & Jerry's \"café\" <b> · wait… ⚠︎ naïve 日本"  # everything that has gone wrong, in one title


class Attrs(HTMLParser):
    """Every attribute value on the page, as a browser reads it (entities decoded once)."""

    def __init__(self):
        super().__init__()
        self.values = []

    def handle_starttag(self, tag, attrs):
        self.values += [v for _, v in attrs if v]


def strings(node):
    """Every string in a JSON value, keys included."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


def enclosing_call(src: str, pos: int) -> str:
    """The whole call around src[pos], from its "(" to the matching ")", however many lines it spans.
    Falls back to the rest of the line when pos is not inside a call."""
    depth, start = 0, None
    for i in range(pos - 1, -1, -1):
        if src[i] == ")":
            depth += 1
        elif src[i] == "(":
            if depth == 0:
                start = i
                break
            depth -= 1
    if start is None:
        end = src.find("\n", pos)
        return src[pos:] if end < 0 else src[pos:end]
    depth = 0
    for i in range(start, len(src)):
        depth += {"(": 1, ")": -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]
    return src[start:]


def text_calls_without_encoding(src: str) -> list[str]:
    """Each call that passes text=True without naming an encoding (the whole call is read, so an
    encoding= on a later line of the same call counts; one in a different call does not)."""
    return [call for call in (enclosing_call(src, m.start()) for m in re.finditer(r"\btext=True\b", src))
            if "encoding" not in call]


def awkward(review: Path, vault: Path, now) -> None:
    """The board fixture, with the awkward title in a queued task, a parked task and its reason, and hot.md."""
    fixture(review, vault, now)
    w(review, "queue/t-awk.md", task(AWKWARD))
    w(review, "parked/t-parked.md", task(AWKWARD + " parked"))
    w(review, "parked/t-parked.why.txt", f"PARKED {AWKWARD}\n")
    hot = (vault / "hot.md").read_text(encoding="utf-8")
    w(vault, "hot.md", hot.replace("- Sign the heron permit", f"- Sign the heron permit\n- {AWKWARD}"))


class RenderedTextTest(BoardBase):
    """The rendered board: escaped once, no U+FFFD, the config's own characters intact."""

    def setUp(self):
        super().setUp()
        awkward(self.review, self.vault, self.now)

    def test_no_entity_is_shown_as_text_and_nothing_is_garbled(self):
        page = self.page()
        seen = read(page)
        attrs = Attrs()
        attrs.feed(page)
        self.assertTrue(seen.chunks)
        for text in [*seen.chunks, *attrs.values]:
            self.assertIsNone(ENTITY.search(text), f"escaped twice: {text!r}")
            self.assertNotIn("&amp;", text)
            self.assertNotIn("&#x27;", text)
        self.assertNotIn(BAD, page)
        self.assertNotIn("??", page)
        self.assertNotIn("&amp;amp;", page)
        self.assertNotIn("&amp;#", page)

    def test_headings_read_as_the_config_wrote_them(self):
        seen = read(self.page())
        # a lane card's heading is its agent's label; the Dive card is drawn only while config turns
        # it on (live.board.dive.on; atrium/test_dive.py reads its heading)
        on_page = {c["id"] for c in BOARD["cards"]} - {"lanes", "dive"}
        self.assertTrue(on_page)
        for cid in on_page:
            self.assertIn(" ".join(BOARD["headings"][cid].split()), seen.chunks, cid)
        # the ones the report named: "&" and "'" are in the shipped headings, so this is a real check
        shipped = "".join(BOARD["headings"].values())
        self.assertIn("&", shipped)
        self.assertIn("'", shipped)

    def test_awkward_text_reaches_the_reader_unchanged(self):
        page = self.page()
        seen = " ".join(read(page).chunks)
        cut = AWKWARD[:20]  # rows are cut to a length; the start has the "&", the "'" and the quote
        self.assertIn(cut, seen)
        self.assertIn(html.escape(cut, quote=True), page)  # escaped once in the HTML itself
        attrs = Attrs()
        attrs.feed(page)
        self.assertIn(AWKWARD, attrs.values)  # the whole bullet, in the row's data-text

    def test_every_card_in_the_data_is_escaped_once(self):
        d = self.live.collect()
        for s in strings(d):
            self.assertNotIn(BAD, s)
            self.assertNotIn("&amp;amp;", s)
            self.assertNotIn("&amp;#", s)
            self.assertNotIn("&amp;quot;", s)
        cursors = next(c for c in d["board"]["cards"] if c["key"] == "cursors")
        self.assertEqual(cursors["heading"], BOARD["headings"]["cursors"])  # app.js sets it as text: raw


class ServedBytesTest(BoardBase):
    """What leaves the server: ASCII-only JSON with a utf-8 charset, the same text under any decode."""

    def setUp(self):
        super().setUp()
        awkward(self.review, self.vault, self.now)

    def test_data_is_ascii_json_and_decodes_the_same_everywhere(self):
        srv = self.serve()
        code, ctype, body = self.get(srv, "/data")
        self.assertEqual(code, 200)
        self.assertIn("charset=utf-8", ctype.lower())
        body.decode("ascii")  # raises on any byte a console or a script could misread
        d = json.loads(body.decode("utf-8"))
        self.assertEqual(d, json.loads(body.decode("cp1252")))
        self.assertEqual(d, json.loads(body.decode("latin-1")))
        text = " ".join(strings(d))
        self.assertNotIn(BAD, text)
        self.assertNotIn("??", text)
        for ch in ("·", "…", "⚠"):  # the characters the report saw as "�" and "??"
            self.assertIn(ch, json.dumps(SHIPPED["live"], ensure_ascii=False))
            self.assertIn(ch, text)
        cards = {c["key"]: c for c in d["board"]["cards"]}
        for cid in ("limits", "needs_look", "funds"):
            self.assertIn(f'<h3>{html.escape(BOARD["headings"][cid], quote=True)}</h3>', cards[cid]["html"])
        self.assertIn(html.escape(SHIPPED["live"]["board"]["interactive"]["filter"]["quick"]["placeholder"], quote=True),
                      cards["tree"]["html"])

    def test_the_event_stream_and_the_drawer_are_ascii_too(self):
        srv = self.serve()
        c = http.client.HTTPConnection(*srv.server_address[:2], timeout=10)
        c.request("GET", "/events")
        r = c.getresponse()
        self.assertIn("charset=utf-8", r.getheader("Content-Type").lower())
        head = [r.fp.readline() for _ in range(2)]  # the stream's retry: line and the blank after it
        head[0].decode("ascii")
        self.assertTrue(head[0].startswith(b"retry: "), head[0])
        lines = [r.fp.readline() for _ in range(2)]
        c.close()
        self.assertEqual(lines[0], b"event: update\n")
        lines[1].decode("ascii")
        self.assertIn(AWKWARD[:20], " ".join(strings(json.loads(lines[1][len(b"data: "):]))))
        path = SHIPPED["live"]["board"]["interactive"]["drawer"]["path"]
        code, ctype, body = self.get(srv, f"{path}?id=t-awk")
        self.assertEqual(code, 200)
        self.assertIn("charset=utf-8", ctype.lower())
        body.decode("ascii")
        drawer = json.loads(body)["html"]
        self.assertNotIn(BAD, drawer)
        self.assertNotIn("&amp;amp;", drawer)
        self.assertIn(AWKWARD, " ".join(read(drawer).chunks))

    def test_page_files_are_sent_as_utf8_and_say_so(self):
        srv = self.serve()
        for name in ("/", "/app.js", "/style.css"):
            code, ctype, body = self.get(srv, name)
            self.assertEqual(code, 200)
            self.assertIn("charset=utf-8", ctype.lower(), name)
            self.assertNotIn(BAD, body.decode("utf-8"), name)  # strict: raises on a byte that is not UTF-8
        self.assertIn('<meta charset="utf-8">', self.get(srv, "/")[2].decode("utf-8"))


class SourceFilesTest(unittest.TestCase):
    """The words' own files: valid UTF-8, no U+FFFD, no "??" where a character was lost, no entity
    written into a word (the board escapes; a word that arrives escaped would be escaped twice)."""

    def test_config_files_hold_real_characters(self):
        for p in (conf.DEFAULT, conf.DEFAULT.with_name("config_defaults.json")):
            text = p.read_bytes().decode("utf-8-sig")  # strict
            self.assertNotIn(BAD, text, p.name)
            for s in strings(json.loads(text)):
                self.assertNotIn("??", s, p.name)
                self.assertIsNone(ENTITY.search(s), f"{p.name}: an HTML entity in a config word: {s!r}")

    def test_page_and_code_are_utf8_without_lost_characters(self):
        files = [*HERE.glob("*.py"), *(HERE / SHIPPED["live"]["page_dir"]).iterdir()]
        self.assertTrue(files)
        for p in files:
            if p.is_file() and p.suffix in (".py", ".js", ".css", ".html") and p != Path(__file__).resolve():
                self.assertNotIn(BAD, p.read_bytes().decode("utf-8"), p.name)  # strict

    def test_no_text_is_read_or_run_in_the_machines_own_codepage(self):
        """Every Path.read_text / write_text and every subprocess text=True names its encoding."""
        # a Path's own read_text / write_text; snapshot.read_text(p) is this package's reader (utf-8 inside)
        calls = re.compile(r"(?<!snapshot)\.(read_text|write_text)\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
        for p in HERE.glob("*.py"):
            if p.name.startswith("test_"):
                continue
            src = p.read_text(encoding="utf-8")
            for m in calls.finditer(src):
                self.assertIn("encoding", m.group(2), f"{p.name}: {m.group(0)[:80]}")
            for call in text_calls_without_encoding(src):
                self.fail(f"{p.name}: text=True without an encoding: {call[:120]}")

    def test_the_text_true_guard_reads_the_whole_call(self):
        """Found 3 Dec 2026: the guard read one line, so a call naming encoding= on its next line failed."""
        named = [
            'subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")',
            'subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,\n'
            '               shell=shell, encoding="utf-8", errors="replace")',
            'subprocess.run(\n    cmd,\n    text=True,\n    env=dict(os.environ, X="1"),\n    encoding="utf-8",\n)',
        ]
        for src in named:
            with self.subTest(src=src):
                self.assertEqual(text_calls_without_encoding(src), [])
        missing = [
            'subprocess.run(cmd, capture_output=True, text=True)',
            'subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,\n'
            '               shell=shell, errors="replace")',
            # an encoding in the next, separate call doesn't excuse this one
            'a = subprocess.run(cmd, text=True)\nb = open(p, encoding="utf-8")',
            'subprocess.run(cmd, text=True, env=dict(os.environ, X="1"))\nencoding = "utf-8"',
        ]
        for src in missing:
            with self.subTest(src=src):
                self.assertEqual(len(text_calls_without_encoding(src)), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
