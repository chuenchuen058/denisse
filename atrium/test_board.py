"""python -m unittest atrium.test_board -v

The v3 mission board (atrium/board.py, shown by atrium/live_page/): the page is rendered from a
fixture .review and vault and checked section by section; nothing from the reference mock
(atrium/design/mission-board-reference.html, sample data) may appear on it; an empty .review
gives empty states and no numbers; words, colours and lanes follow atrium/config.json.
Temp .review, temp vault, a fixed clock; no Ollama, no GPU, no network."""
import copy
import html
import datetime as dt
import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from atrium import board, conf
from atrium.test_live import SHIPPED, LiveBase, task, w

HERE = Path(__file__).resolve().parent
MOCK = HERE / "design" / "mission-board-reference.html"
BOARD = SHIPPED["live"]["board"]
_NW = BOARD["needs"]["words"]
NEEDS_SUB = _NW["count_join"].join([_NW["count"]["parked"].format(n=1), _NW["count"]["draft"].format(n=1)])
BARE_COUNT = re.compile(r"^[0-9]+( of [0-9]+)?$")


class Text(HTMLParser):
    """The text a reader sees: every text node outside <script>/<style>, plus the <title>."""

    def __init__(self):
        super().__init__()
        self.chunks, self.sections, self._skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        self._skip += tag in ("script", "style")
        self.sections += [v for k, v in attrs if k == "data-section"]

    def handle_endtag(self, tag):
        self._skip -= tag in ("script", "style")

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.chunks.append(" ".join(data.split()))


def read(html_text: str) -> Text:
    p = Text()
    p.feed(html_text)
    return p


def strings(node) -> set[str]:
    """Every string in a config subtree, lower-cased: the page's own labels."""
    if isinstance(node, str):
        return {node.strip().lower()}
    if isinstance(node, dict):
        return set().union(*[strings(v) for k, v in node.items() if not k.startswith("_")] or [set()])
    if isinstance(node, list):
        return set().union(*[strings(v) for v in node] or [set()])
    return set()


def unsourced(card: str) -> str:
    """A card's HTML without its source line (atrium/freshness.py): times and counts of its
    sources, not figures of its own."""
    return re.sub(r'<details class="src[^"]*".*?</details>', "", card, flags=re.S)


def section(page: str, key: str) -> str:
    """One card's HTML, by its data-key."""
    m = re.search(rf'<div class="w [^"]*" data-key="{re.escape(key)}".*?(?=<div class="w |</div></body>)', page, re.S)
    return m.group(0) if m else ""


def fixture(review: Path, vault: Path, now: dt.datetime) -> None:
    """One of everything the board reads: finished runs with tokens, a running task with its
    START line, a merge, a consult, a limited lane, a queue, a draft, a parked task, the exam
    and digest state files, and a hot.md with open, done and Orchestra-owned lines."""
    day = now.date().isoformat()
    at = lambda h, m=0: f"{day}T{h:02d}:{m:02d}:00"
    started = (now - dt.timedelta(minutes=20)).isoformat(timespec="seconds")
    state = {"tasks": {
        "t-pass": {"history": [{"end": at(9, 30), "seconds": 1800, "result": "PASS", "lane": "claude", "spent": "$3.21",
                                "tokens": {"in": 1200, "out": 34000, "cache_read": 7000000, "cache_write": 150000}}]},
        "t-partial": {"history": [{"end": at(10), "seconds": 600, "result": "PARTIAL", "lane": "copilot",
                                   "spent": "unknown", "tokens": None}]},
        "t-old": {"history": [{"end": "2026-05-02T08:00:00", "seconds": 60, "result": "PASS", "lane": "claude",
                               "spent": "$0.10", "tokens": {"in": 100, "out": 900, "cache_read": 0, "cache_write": 0}}]},
        "t-run": {"history": [], "last_start": started}},
        "days": {day: {"cost_usd": 17.4, "work_s": 2400}},
        "lanes": {"codex": {"limited_until": (now + dt.timedelta(hours=3)).isoformat(timespec="seconds"),
                            "since": (now - dt.timedelta(hours=1)).isoformat(timespec="seconds")},
                  "copilot": {"limited_until": (now + dt.timedelta(hours=5)).isoformat(timespec="seconds")}}}
    w(review, "state.json", json.dumps(state))
    w(review, "campaign.json", json.dumps({"enabled": True, "overrides": {
        "daily_spend_cap_usd": 58, "lane_slots": {"claude": 2, "codex": 1}}}))
    w(review, f"archive/{day}/t-pass.md", task("Zebra crossing repaint"))
    w(review, f"archive/{day}/t-partial.md", task("Quartz import tidy", lane="copilot"))
    w(review, "queue/t-run.md", task("Heron nest survey"))
    w(review, "queue/t-next.md", task("Otter holt census", priority="urgent"))
    w(review, "queue/t-codex.md", task("Lynx den audit", lane="codex"))
    w(review, "queue/t-draft.md", task("Vole run sketch", queue="draft"))
    w(review, "parked/t-parked.md", task("Badger sett repair"))
    w(review, "parked/t-parked.why.txt", "PARKED gate failed twice\n")
    w(review, "runner.claude.lock", json.dumps({"task": "t-run", "since": started}))
    w(review, "runner.log", "\n".join([
        f"{at(9)} START t-pass lane=claude weight=light timeout=1200s attempt=1",
        f"{at(9, 30)} PASS t-pass after 1800s (attempt 1, $3.21) prompt abc tokens in 1200 out 34000",
        f"{at(9, 31)} merge review/t-pass: merged",
        f"{at(9, 32)} hot.md waiting list updated (3 item(s))",
        f"{at(10, 5)} LIMITED t-codex lane=codex until 15:00",
        f"{at(11, 40)} START t-run lane=claude weight=heavy timeout=2700s attempt=1",
        f"{at(11, 41)} CONSULT t-run: Don asked (every task) path=model -> high confidence by local after 29s",
    ]) + "\n")
    w(review, "exams/last_run.json", json.dumps({"finished": at(8, 15), "results": {
        "codex": "1/1", "local:modelx:7b": "3/4", "local:modely:9b": "2/2"}}))
    w(vault, SHIPPED["digest"]["state_file"], json.dumps({"last": at(11, 2)}))
    w(vault, "hot.md", "\n".join([
        "## Active right now", "- 2026-06-14 [Chuen] Kestrel box build is under way", "- TODO not shown",
        "## Waiting on Chuen", "- Sign the heron permit", "- ~~Order the otter tags~~ done",
        "<!-- orchestra:waiting -->", "- Approve draft task \"Vole run sketch\"", "<!-- /orchestra:waiting -->", ""]))


class BoardBase(LiveBase):
    def setUp(self):
        super().setUp()
        board._cache.clear()
        self.addCleanup(board._cache.clear)
        board._work_due.clear()
        self.addCleanup(board._work_due.clear)
        # read_roadmap: the tree's roadmap group reads a real project's ROADMAP.md (test_roadmap_tree covers it)
        for name, value in (("_gpu_line", ""), ("_ollama", None),
                            ("read_roadmap", {"items": [], "error": None, "why": ""})):
            p = mock.patch.object(board, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(board, "dt", self.live.dt)  # the same fixed clock as live.py
        p.start()
        self.addCleanup(p.stop)
        # With Ollama faked as up, the Do next card ranks in a daemon thread through the real
        # local model; whether it reached 127.0.0.1:11434 before the process exited was a race
        # (the checks guard flagged it about 1 run in 3 under -j 8, 15 Nov 2026). Never asked here:
        # rank() falls back to the rules ranking, which is what these tests already see. The ranking
        # runs inline, so no thread outlives this patch and finds the real ask_model again.
        from atrium import suggest

        def refuse(*_a, **_k):
            raise RuntimeError("real local model refused in tests")

        class Inline:
            def __init__(self, target, args=(), kwargs=None, daemon=None):
                self.run = lambda: target(*args, **(kwargs or {}))

            def start(self):
                self.run()
        for name, value in (("ask_model", refuse), ("threading", mock.Mock(Thread=Inline))):
            p = mock.patch.object(suggest, name, value)
            p.start()
            self.addCleanup(p.stop)

    def page(self) -> str:
        return board.render(self.live.collect())

    def edit(self, change) -> None:
        cfg = json.loads((self.tmp / "atrium.json").read_text(encoding="utf-8"))
        change(cfg["live"])
        (self.tmp / "atrium.json").write_text(json.dumps(cfg), encoding="utf-8")


class BoardFixtureTest(BoardBase):
    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)
        for name, value in (("_gpu_line", "37, 5120, 8192"),
                            ("_ollama", {"models": [{"name": "modelx:7b", "vram": 3 * 1073741824}]})):
            p = mock.patch.object(board, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_all_twelve_sections_are_on_the_page_with_real_data(self):
        # the shipped all-time start (1 Sep 2026) is after this fixture's clock; start it at the oldest run here
        cfg = copy.deepcopy(board._b())
        cfg["tokens"]["all_from"] = "2026-05-01"
        p = mock.patch.object(board, "_b", return_value=cfg)
        p.start()
        self.addCleanup(p.stop)
        page = self.page()
        seen = read(page)
        words, lw = BOARD["words"], SHIPPED["live"]["words"]
        # 1 title (page title and big heading); the favicon is built from the agents and the verdict
        self.assertIn(f"<title>{BOARD['title']}</title>", page)
        self.assertIn(f'<h1 data-section="title">{BOARD["title"]}</h1>', page)
        d = self.live.collect()
        fav = d["board"]["favicon"]
        self.assertEqual(fav["arcs"], [a["colour"] for a in SHIPPED["live"]["agents"]])
        # two lanes are limited, two can still take work: said in the verdict, not a warning
        self.assertEqual(fav["dot"], BOARD["theme"][BOARD["favicon"]["scheme"]]["ok"])
        # 2 header: the verdict line and the pill with working/stuck counts and battery
        self.assertIn("header", seen.sections)
        until = (self.now + dt.timedelta(hours=3)).strftime(BOARD["limits"]["time_today"])
        later = (self.now + dt.timedelta(hours=5)).strftime(BOARD["limits"]["time_today"])
        self.assertEqual(d["board"]["verdict"], {  # the limited lanes, in the config's order
            "level": "ok", "text": words["verdict_some_limited"].format(
                free=sum(a["state"] != "bad" for a in d["agents"]), total=len(d["agents"]),
                names=words["verdict_names_join"].join(["Copilot", "Codex"])),
            "pill": words["pill"].format(working=1, stuck=0) + words["pill_power"].format(icon=lw["battery"], pct=64)})
        self.assertIn(d["board"]["verdict"]["text"], seen.chunks)
        self.assertIn(d["board"]["verdict"]["pill"], seen.chunks)
        self.assertIn('id="state"', page)  # Live / Reconnecting goes here
        # 3 the rings: pass rate, slots, agents ready, spend against the cap; no loop configured here,
        # so the loops tile would say nothing and is a phrase in the quiet line (test_layout)
        drawn = [r["key"] for r in BOARD["rings"] if r["key"] != "loops"]
        self.assertEqual(re.findall(r'data-ring="(\w+)"', page), drawn)
        rings = dict(zip(drawn, re.findall(r'<div class="v">(.*?)</div>', page)))
        self.assertEqual(rings, {"pass": "50%", "slots": "1 of 3", "ready": "1 of 4", "spend": "$17"})
        loops = next(r for r in BOARD["rings"] if r["key"] == "loops")
        self.assertIn(loops["empty"], page.split('id="grid"')[0].split("data-ring-quiet")[1])
        self.assertIn(BOARD["counts"]["labels"]["ring_pass"].format(v=1, m=2), seen.chunks)  # runs, and says so
        self.assertIn("of $58 today · notional", seen.chunks)
        # 4 one card per configured lane
        self.assertEqual(seen.sections.count("lane"), len(SHIPPED["live"]["agents"]))
        claude = section(page, "lane:claude")
        self.assertIn(f'>{words["state_working"]}', claude)
        self.assertIn("Heron nest survey", claude)
        self.assertIn('data-timeout-s="2700"', claude)  # the timeout the runner logged at START
        start_h = float(re.search(r'data-start-h="([\d.]+)"', claude).group(1))
        self.assertAlmostEqual(start_h, 12 - 20 / 60, places=2)
        self.assertIn(words["slots"].format(busy=1, slots=2), claude)
        self.assertIn(words["slot_tag"].format(n=1), claude)  # show_all_slots: each busy slot named
        self.assertIn(lw["queued"].format(n=1), claude)
        codex = section(page, "lane:codex")
        self.assertIn(f'>{words["state_limited"]}', codex)
        self.assertIn(words["resets"].format(time=until), codex)
        self.assertIn(words["resets"].format(time=later), section(page, "lane:copilot"))
        self.assertIn(f'>{words["state_down"]}', section(page, "lane:local"))  # no Ollama in the usage table
        # 5 who's editing what: the running task's pointer, in its agent's colour
        cur = section(page, "cursors")
        self.assertIn('data-seat="claude:1"', cur)
        self.assertIn(SHIPPED["live"]["agents"][0]["colour"], cur)
        self.assertIn('class="layer"', cur)
        # 6 merged today, needs a look, up next
        self.assertIn('<div class="big">1</div>', section(page, "merged"))
        self.assertIn(BOARD["counts"]["labels"]["merged_of"].format(runs=2, tasks_done=1, merged=1, passed=1, tasks=2,
                                                                     tasks_today=5), section(page, "merged"))
        look = section(page, "needs_look")
        self.assertIn('<div class="big">2</div>', look)  # one row each: the parked task and the draft
        self.assertIn(html.escape(NEEDS_SUB), look)
        self.assertIn('<li data-task="t-parked"', look)
        self.assertIn(" alert", look)
        nxt = section(page, "up_next")
        self.assertLess(nxt.index("Otter holt census"), nxt.index("Lynx den audit"))  # urgent first
        self.assertNotIn("Heron nest survey", nxt)  # running, not next
        self.assertIn(lw["why_limited"], nxt)
        # 7 what to work on: hot.md and the queue
        tr = section(page, "tree")
        for text in ("Sign the heron permit", "Otter holt census", "Badger sett repair", "Vole run sketch"):
            self.assertIn(text, tr)
        self.assertNotIn("Order the otter tags", tr)  # struck through = done, not waiting on you
        self.assertEqual(tr.count("Vole run sketch"), 1)  # Orchestra's own block in hot.md is not repeated
        self.assertIn('class="nd u"><i></i>Otter holt census', tr)
        # 8 local agents: Ollama, GPU, Don, local evals, digest
        loc = section(page, "local")
        lo = BOARD["local"]["words"]
        for text in (lo["ollama_up"], "modelx:7b", lo["vram"].format(used=3.0), lo["gpu_busy"].format(pct=37),
                     lo["gpu_mem"].format(used=5.0, total=8.0), lo["consults"].format(n=1),
                     lo["last_consult"].format(time="11:41", confidence="high"), lo["evals"].format(v=5, m=6),
                     "modely:9b 2/2", lo["evals_last"].format(time="08:15"), lo["digest_last"].format(time="11:02")):
            self.assertIn(text, loc)
        self.assertNotIn("codex 1/1", loc)  # not a local model
        # 9 tokens spent and credits per task
        tok = section(page, "tokens")
        self.assertEqual(re.findall(r'<div class="big mid">(.*?)</div>', tok), ["7.2 Mil", "7.2 Mil", "7.2 Mil", "7.2 Mil"])
        self.assertIn("today · 35.2k fresh", tok)
        self.assertIn("all time · since 01 May (data from 02 May)", tok)
        self.assertIn("Claude 7.2 Mil", tok)
        self.assertIn("Copilot n/a", tok)  # reports no tokens: unknown, not 0
        cr = section(page, "credits")
        self.assertIn("Zebra crossing repaint", cr)
        self.assertIn("Claude · 7.2 Mil tokens · $3.21", cr)
        self.assertIn(BOARD["credits"]["row_no_tokens"].format(label="Copilot", spent=BOARD["credits"]["spent_unknown"]), cr)
        # 10 limits and resets, from the runner's lane record
        # (the lane rows only: the allowance rows after them: test_tokens.AllowanceCard)
        lim = section(page, "limits").split('<div class="why allow">')[0]
        self.assertIn(words["limit_until"].format(time=until), lim)
        self.assertIn("width:25%", lim)  # an hour into a four-hour limit
        self.assertIn(words["limit_until"].format(time=later), lim)
        self.assertEqual(lim.count("width:0%"), len(SHIPPED["live"]["agents"]) - 1)  # no "since": no bar invented
        self.assertEqual(lim.count(words["limit_none"]), len(SHIPPED["live"]["agents"]) - 2)
        # 11 live activity: runner.log events, newest first, real ones only
        act = re.findall(r"<li><span class=\"t\">(.*?)</span><span>(.*?)</span></li>", section(page, "activity"))
        self.assertEqual(act, [("11:41", f"{conf.names()['tutor']} gave an opinion (high confidence): Heron nest survey"),
                               ("11:40", "Claude started: Heron nest survey"),
                               ("10:05", "Codex limited until 15:00"),
                               ("09:31", "Merged: Zebra crossing repaint"),
                               ("09:30", "PASS: Zebra crossing repaint"),
                               ("09:00", "Claude started: Zebra crossing repaint")])
        # 12 today and projects
        today = section(page, "today")
        self.assertLess(today.index("Heron nest survey"), today.index("Quartz import tidy"))
        self.assertIn(words["result_running"], today)
        self.assertIn("<b>09:00</b>", today)
        proj = section(page, "projects")
        self.assertIn("<b>Chuen</b><span>Kestrel box build is under way</span>", proj)
        self.assertNotIn("not shown", proj)
        for name in ("pill", "rings", "cursors", "merged", "needs_look", "up_next", "tree", "local", "tokens",
                     "credits", "limits", "activity", "today", "projects"):
            self.assertIn(name, seen.sections)

    def test_no_sample_text_from_the_mock_is_on_the_page(self):
        sample, own = read(MOCK.read_text(encoding="utf-8")), strings(SHIPPED["live"])
        self.assertGreater(len(sample.chunks), 150)  # the mock was read
        for page in (self.page(), self._empty_page()):
            seen = read(page)
            chunks = set(seen.chunks)
            for chunk in sample.chunks:
                if chunk.lower() in own:  # a label the config names (a heading, a lane, a state)
                    continue
                if BARE_COUNT.match(chunk):  # "5", "3 of 4": a real count can equal a sample one
                    continue
                self.assertNotIn(chunk, chunks)
                if len(chunk) >= 12:  # nor as part of a longer line
                    self.assertEqual([c for c in chunks if chunk in c], [])

    def _empty_page(self) -> str:
        import shutil
        shutil.rmtree(self.review)
        shutil.rmtree(self.vault)
        board._cache.clear()
        with mock.patch.object(board, "_gpu_line", return_value=""), \
                mock.patch.object(board, "_ollama", return_value=None):
            return self.page()

    def test_a_task_past_its_timeout_is_stuck(self):
        started = (self.now - dt.timedelta(minutes=50)).isoformat(timespec="seconds")  # timeout=2700s = 45 min
        st = json.loads((self.review / "state.json").read_text(encoding="utf-8"))
        st["tasks"]["t-run"]["last_start"] = started
        w(self.review, "state.json", json.dumps(st))
        v = self.live.collect()["board"]
        self.assertEqual(v["verdict"]["level"], "bad")
        self.assertEqual(v["verdict"]["text"], BOARD["words"]["verdict_stuck"].format(n=1))
        self.assertEqual(v["favicon"]["dot"], BOARD["theme"][BOARD["favicon"]["scheme"]]["bad"])

    def test_words_colours_cards_and_lanes_follow_the_config(self):
        def change(c):
            c["agents"] = [{"lane": "codex", "label": "Cx", "colour": "#123456"}]
            b = c["board"]
            b["title"] = "Control room"
            b["headings"]["tree"] = "Do this"
            b["words"]["state_limited"] = "Resting"
            b["words"]["empty"] = "nothing here"
            b["theme"]["light"]["warn"] = "#abcdef"
            b["cards"] = [x for x in b["cards"] if x["id"] != "local"]
            b["rings"] = b["rings"][:1]
            b["activity"]["events"] = [{"pattern": "^merge review/(?P<task>[^:]+): merged", "text": "landed {title}"}]
        self.edit(change)
        d = self.live.collect()
        page = board.render(d)
        seen = read(page)
        self.assertIn('<h1 data-section="title">Control room</h1>', page)
        self.assertEqual(seen.sections.count("lane"), 1)
        self.assertIn(">Resting", section(page, "lane:codex"))
        self.assertIn("--c:#123456", page)
        self.assertNotIn("lane:claude", page)
        self.assertIn("<h3>Do this</h3>", page)
        self.assertNotIn("local", seen.sections)
        self.assertEqual(len(re.findall("data-ring=", page)), 1)
        self.assertEqual(d["board"]["favicon"]["arcs"], ["#123456"])
        self.assertEqual(d["board"]["favicon"]["dot"], "#abcdef")
        self.assertEqual(d["board"]["theme"]["light"]["warn"], "#abcdef")
        self.assertIn("landed Zebra crossing repaint", section(page, "activity"))
        self.assertNotIn("started:", section(page, "activity"))

    def test_the_board_is_served_and_json(self):
        srv = self.serve()
        code, _, body = self.get(srv, "/data")
        self.assertEqual(code, 200)
        b = json.loads(body)["board"]
        self.assertEqual(b["title"], BOARD["title"])
        self.assertEqual([c["key"] for c in b["cards"]][:len(SHIPPED["live"]["agents"])],
                         [f"lane:{a['lane']}" for a in SHIPPED["live"]["agents"]])
        cursors = next(c for c in b["cards"] if c["key"] == "cursors")
        self.assertIn(cursors["rows"], cursors["html"])  # app.js keeps the pointer layer, swaps the rows


class CrossCheckTest(BoardBase):
    """The 15 Nov 2026 cross-check of the hub against state.json, runner.log, the queue and hot.md:
    one test per number that was wrong or misleading (the tokens one is in test_tokens)."""

    def setUp(self):
        super().setUp()
        fixture(self.review, self.vault, self.now)

    def state(self, change) -> None:
        st = json.loads((self.review / "state.json").read_text(encoding="utf-8"))
        change(st)
        w(self.review, "state.json", json.dumps(st))

    def test_1_a_limit_that_is_not_today_shows_its_day(self):
        until = self.now + dt.timedelta(days=3, hours=4)
        self.state(lambda st: st.update(lanes={"codex": {"limited_until": until.isoformat(timespec="seconds")}}))
        d = self.live.collect()
        day = until.strftime(BOARD["limits"]["time_other"])
        self.assertIn("Codex", d["board"]["verdict"]["text"])
        codex = next(a for a in d["agents"] if a["lane"] == "codex")
        self.assertEqual(codex["status"], SHIPPED["live"]["words"]["until"].format(time=day))
        self.assertIn(BOARD["words"]["limit_until"].format(time=day), section(board.render(d), "limits"))

    def test_2_needs_a_look_counts_parked_tasks_not_their_side_files(self):
        for side in ("t-parked.report.md", "t-parked.review.md"):
            w(self.review, f"parked/{side}", "# a side file\n")
        w(self.review, f"archive/{self.now.date().isoformat()}/t-pass.review.md", "# review\n")
        page = self.page()
        look = section(page, "needs_look")
        self.assertIn('<div class="big">2</div>', look)  # the parked task once, and the draft
        self.assertIn(html.escape(NEEDS_SUB), look)
        self.assertEqual(look.count('data-task="t-parked"'), 1)
        ids = [t["id"] for t in self.snap.tables(["tasks"])["tasks"]]
        self.assertEqual(sorted(i for i in ids if i.startswith("t-p")), ["t-parked", "t-partial", "t-pass"])

    def test_3_every_card_counts_the_day_from_one_helper(self):
        day = self.now.date().isoformat()

        def more(st):  # a merge-only rerun in the runner's own lane, and a second PASS of t-pass
            st["tasks"]["t-pass"]["history"].append({"end": f"{day}T10:30:00", "seconds": 60, "result": "PASS",
                                                     "lane": "runner"})
        self.state(more)
        d = self.live.collect()
        n = board.day_counts(json.loads((self.review / "state.json").read_text(encoding="utf-8")), self.now,
                             board.log_lines(), *board._open_ids(self.snap.tables(["tasks", "running"])))
        self.assertEqual((n["runs"], n["passed"], n["tasks"], n["tasks_done"], n["merged"]), (3, 2, 2, 1, 1))
        page = board.render(d)
        labels = BOARD["counts"]["labels"]
        self.assertIn(labels["ring_pass"].format(v=2, m=3), read(page).chunks)  # every lane's runs, runner too
        self.assertIn(labels["merged_of"].format(**n), section(page, "merged"))
        tasks = next(p for p in d["progress"] if p["key"] == "tasks")
        self.assertEqual(tasks["text"], next(b for b in SHIPPED["live"]["progress"]["bars"]
                                             if b["key"] == "tasks")["text"].format(v=n["tasks_done"], m=n["tasks_today"]))

    def test_4_struck_and_done_lines_are_not_waiting_on_you(self):
        w(self.vault, "hot.md", "\n".join([
            "## Waiting on Chuen", "- Sign the heron permit", "- ~~Resume the night run when done gaming~~ (resumed)",
            "- <s>Feed the owls</s>", "- Book the van (done 10 Nov)", ""]))
        d = self.live.collect()
        tr = section(board.render(d), "tree")
        self.assertIn("Sign the heron permit", tr)
        needs = " ".join(n["item"] for n in d["needs"]) + " ".join(r["item"] for r in self.snap.waiting_items([]))
        for gone in ("Resume the night run", "Feed the owls", "Book the van"):
            self.assertNotIn(gone, tr)
            self.assertNotIn(gone, needs)

    def test_5_up_next_with_only_drafts_says_so(self):
        for name in ("t-next.md", "t-codex.md"):
            (self.review / "queue" / name).unlink()
        nxt = section(self.page(), "up_next")
        self.assertIn(BOARD["words"]["up_next_drafts"].format(n=1), nxt)
        self.assertNotIn(BOARD["words"]["empty"], nxt)

    def test_6_a_lane_whose_last_run_hit_its_quota_is_limited(self):
        day = self.now.date().isoformat()
        msg = "You have exceeded your monthly quota (Request ID: 1)"

        def quota(st):
            st["tasks"]["t-q"] = {"history": [{"end": f"{day}T11:00:00", "seconds": 20, "result": "LIMITED",
                                               "lane": "copilot", "note": f"lane copilot limited until 11:00: {msg}"}]}
            st["lanes"]["copilot"] = {"limited_until": f"{day}T11:30:00", "since": f"{day}T10:30:00", "message": msg}
        self.state(quota)
        d = self.live.collect()
        page = board.render(d)
        q = BOARD["quota"]["unknown"]
        cop = section(page, "lane:copilot")
        self.assertIn(f'>{BOARD["words"]["state_limited"]}', cop)
        self.assertIn(q, cop)
        self.assertNotIn(BOARD["words"]["state_free"], cop)
        lim = section(page, "limits")
        self.assertIn(q, lim)
        self.assertEqual(lim.count(BOARD["words"]["limit_none"]), len(SHIPPED["live"]["agents"]) - 2)
        self.assertEqual(next(a for a in d["agents"] if a["lane"] == "copilot")["state"], "bad")
        # a later run that got through lifts it
        self.state(lambda st: st["tasks"].update({"t-ok": {"history": [
            {"end": f"{day}T11:45:00", "seconds": 60, "result": "PASS", "lane": "copilot"}]}}))
        cop = section(self.page(), "lane:copilot")
        self.assertNotIn(q, cop)


class BoardEmptyTest(BoardBase):
    """Nothing to read anywhere: every section is still there, shows its empty state, and no
    figure is invented."""

    def test_empty_review_and_vault_give_empty_states_not_numbers(self):
        page = self.page()
        seen = read(page)
        words, lw = BOARD["words"], SHIPPED["live"]["words"]
        for key in ("tree", "up_next", "tokens", "activity", "projects"):
            self.assertIn(f'<div class="none">{words["empty"]}</div>', section(page, key), key)
            self.assertIsNone(re.search(r">[^<]*\d[^<]*<", unsourced(section(page, key))), key)
        # the cards about today's runs and the markets say why they are empty, still with no figure
        never = BOARD["idle"]["words"]["never"]
        for key in ("credits", "today", "lane:claude"):
            self.assertIn(never, section(page, key), key)
            self.assertNotIn(words["empty"], section(page, key), key)
        # the hub runs the markets snapshot itself (atrium/markets_job.py): its words, not "nothing runs it"
        from atrium import markets_job
        mw = markets_job.cfg()["words"]
        self.assertIn(html.escape(mw["none_missing"].format(file=SHIPPED["live"]["markets_file"])),
                      section(page, "markets"))
        self.assertIn(html.escape(mw["never"]), section(page, "markets"))
        for key in ("credits", "today", "markets"):
            self.assertIsNone(re.search(r">[^<]*\d[^<]*<", unsourced(section(page, key))), key)
        self.assertIn(lw["nobody_working"], section(page, "cursors"))
        self.assertEqual(seen.sections.count("lane"), len(SHIPPED["live"]["agents"]))
        self.assertIn(f'>{words["state_free"]}', section(page, "lane:claude"))
        self.assertIn(words["no_task"], section(page, "lane:claude"))
        # nothing to count: no tile and no invented figure, the empty words in the one quiet line
        tiles = page.split('id="grid"')[0]
        self.assertNotIn('data-ring="pass"', tiles)
        self.assertIn(BOARD["rings"][0]["empty"], tiles.split("data-ring-quiet")[1])
        self.assertNotIn("stroke-dasharray", tiles.split('data-ring="slots"')[0])  # no arc drawn
        loc = section(page, "local")
        lo = BOARD["local"]["words"]
        self.assertIn(lo["ollama_down"], loc)
        self.assertIn(lo["no_consults"], loc)
        self.assertEqual(loc.count(f'<div class="s">{words["empty"]}</div>'), 3)  # GPU, evals, digest
        self.assertIsNone(re.search(r">[^<]*\d[^<]*<", unsourced(loc)))
        self.assertEqual(section(page, "limits").count(words["limit_none"]), len(SHIPPED["live"]["agents"]))
        self.assertIn('<div class="big">0</div>', section(page, "merged"))  # a count of nothing is 0
        self.assertIn(words["needs_none"], section(page, "needs_look"))
        v = self.live.collect()["board"]["verdict"]
        self.assertEqual((v["level"], v["text"]), ("ok", words["verdict_ok"]))
        json.dumps(self.live.collect())

    def test_garbled_sources_are_an_empty_board_not_an_error(self):
        w(self.review, "state.json", json.dumps({"tasks": {"t": {"history": [{"end": "soon", "tokens": "many"}]}},
                                                 "lanes": {"codex": "limited"}}))
        w(self.review, "runner.log", "not a log line\n\n2026-06-15T09:00:00\nxx START\n")
        w(self.review, "exams/last_run.json", "{half")
        w(self.vault, SHIPPED["digest"]["state_file"], "[1, 2]")
        page = self.page()
        self.assertIn(f'<div class="none">{BOARD["words"]["empty"]}</div>', section(page, "tokens"))
        self.assertIn(f'<div class="none">{BOARD["words"]["empty"]}</div>', section(page, "activity"))


class PageAssetsTest(unittest.TestCase):
    """The static page: no colour, word or sample data of its own; the stream, the Live state,
    the tab-hidden handling, the theme button and the pointer glide are all still there."""

    def setUp(self):
        page = HERE / SHIPPED["live"]["page_dir"]
        self.css = (page / "style.css").read_text(encoding="utf-8")
        self.js = (page / "app.js").read_text(encoding="utf-8")
        self.index = (page / "index.html").read_text(encoding="utf-8")

    def test_no_colour_is_written_in_the_page_files(self):
        for name, text in (("style.css", self.css), ("app.js", self.js), ("index.html", self.index)):
            self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b(?![\w-])|rgba?\(|hsla?\(", text), name)

    def test_the_page_has_no_text_of_its_own(self):
        self.assertEqual(read(self.index).chunks, [])
        self.assertNotIn("FALLBACK", self.js)
        for lane in (a["lane"] for a in SHIPPED["live"]["agents"]):
            self.assertIsNone(re.search(rf"\b{lane}\b", self.js, re.I), lane)
        self.assertNotIn("--agent-", self.css)  # an agent's colour arrives inline, from the config
        for label in strings(BOARD["headings"]) | strings(BOARD["words"]["verdict_ok"]):
            self.assertNotIn(label, self.js.lower())

    def test_stream_state_theme_and_glide_are_kept(self):
        for needle in ('new EventSource("events")', "visibilitychange", "es.close()", '$("state")', "D.words.live",
                       "D.words.stale", "theme_storage_key", ".layer", "translate(", "favicon", "data-timer"):
            self.assertIn(needle, self.js, needle)
        self.assertIn(".layer .cur{position:absolute;left:0;top:0;transition:transform var(--cur-glide)", self.css)
        self.assertIn('id="favicon"', self.index)


class InsidersListTest(unittest.TestCase):
    """The markets card's "Insiders buying" list, from markets.json's insiders block."""

    def card(self, insiders):
        return board._markets({"markets": [], "insiders": insiders, "words": BOARD["words"]})

    def test_rows_render_with_heading_in_given_order(self):
        html_text = self.card({"heading": "Insiders buying", "message": None, "rows": [
            {"ticker": "NVDA", "who": "B Person", "role": "Director", "date": "2026-11-06",
             "shares": 10, "price": 100, "value": 1000},
            {"ticker": "AMD", "who": "J Person", "role": "CFO", "date": "2026-11-03",
             "shares": 2000, "price": 150.25, "value": 300500}]})
        seen = read(html_text).chunks
        self.assertIn("Insiders buying", seen)
        self.assertLess(html_text.index("NVDA"), html_text.index("AMD"))
        self.assertIn("300,500", html_text)
        self.assertIn("150.25", html_text)

    def test_message_shown_when_edgar_is_off(self):
        html_text = self.card({"heading": "Insiders buying", "message": "SEC EDGAR is off", "rows": []})
        self.assertIn("SEC EDGAR is off", html_text)

    def test_no_block_no_list(self):
        self.assertNotIn("<h4", self.card(None))


class FundsCardTest(unittest.TestCase):
    """The "Who's trading what" card: .review/hub/funds.json (markets/funds.py), already worded."""

    def card(self, data):
        return board._funds({"funds": data, "words": BOARD["words"]})

    def payload(self):
        move = {"label": "MLM", "text": "New position · $758 Mil · 9.3% of portfolio", "on_watchlist": True,
                "fund": "Example Fund", "quarter": "Q3 2026", "filed": "2026-11-14"}
        other = {"label": "ZEBRA OBSCURE HLDGS", "text": "New position · $50 Mil", "on_watchlist": False}
        return {"heading": "Who's trading what", "message": None, "small_print": "Filed up to 45 days late.",
                "watch": [move],
                "funds": [{"name": "Example Fund", "latest": {"quarter": "Q3 2026", "filed": "2026-11-14"},
                           "card_moves": [move, other]},
                          {"name": "Quiet Fund", "latest": None, "card_moves": []}],
                "insiders": {"heading": "Insiders buying", "message": None, "rows": [
                    {"ticker": "AMD", "who": "J Person", "role": "CFO", "date": "2026-11-03",
                     "shares": 2000, "price": 150.25, "value": 300500}]}}

    def test_watchlist_moves_funds_insiders_and_small_print(self):
        html_text = self.card(self.payload())
        c = BOARD["funds"]
        seen = " ".join(read(html_text).chunks)
        self.assertIn(c["watch_heading"], seen)
        self.assertIn('<li class="watch"><b>MLM</b>', html_text)
        self.assertIn(c["fund_head"].format(name="Example Fund", quarter="Q3 2026", filed="2026-11-14"), seen)
        self.assertIn("ZEBRA OBSCURE HLDGS", seen)  # no ticker: the issuer name
        self.assertIn(c["fund_none"].format(name="Quiet Fund"), seen)
        self.assertIn("Insiders buying", seen)
        self.assertIn("300,500", html_text)
        self.assertIn("Filed up to 45 days late.", seen)
        self.assertLess(html_text.index(c["watch_heading"]), html_text.index("Insiders buying"))
        self.assertLess(html_text.index("Insiders buying"), html_text.index("Filed up to 45 days late."))

    def test_edgar_off_message_and_fallback_small_print(self):
        html_text = self.card({"message": "SEC EDGAR is off", "funds": [], "watch": []})
        self.assertIn("SEC EDGAR is off", html_text)
        self.assertIn(BOARD["funds"]["small_print"], read(html_text).chunks)

    def test_no_file_is_the_empty_state(self):
        self.assertEqual(self.card(None), f'<div class="none">{BOARD["words"]["empty"]}</div>')

    def test_card_is_on_the_board_with_its_heading(self):
        self.assertIn("funds", [c["id"] for c in BOARD["cards"]])
        self.assertTrue(BOARD["headings"]["funds"])

    def test_wording_is_information_only(self):
        text = json.dumps(BOARD["funds"]).lower() + BOARD["headings"]["funds"].lower()
        for word in ("should", "sell", " hold", "recommend", "signal", "buy"):
            self.assertNotIn(word, text)


class FundsCardPageTest(BoardBase):
    """The card on the served page reads .review/<funds.path>; without the file it is empty."""

    def test_card_reads_the_hub_file(self):
        self.assertIn(f'<div class="none">{BOARD["words"]["empty"]}</div>', section(self.page(), "funds"))
        payload = FundsCardTest.payload(None)
        w(self.review, BOARD["funds"]["path"], json.dumps(payload))
        card = section(self.page(), "funds")
        self.assertIn(f'<h3>{html.escape(BOARD["headings"]["funds"])}</h3>', card)
        self.assertIn("MLM", card)
        self.assertIn("2026-11-14", card)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class MarketsNoFigureTest(unittest.TestCase):
    """A ticker the price feed has no figure for (NaN in markets.json) is not drawn as a number."""

    def card(self, **x):
        return board._markets({"markets": [], "words": BOARD["words"], "now": dt.datetime(2026, 12, 1, 12), **x})

    def test_a_nan_change_or_price_is_left_blank_not_shown_as_a_fall(self):
        rows = json.loads('[{"ticker": "NVDA", "price": NaN, "last_price": 101.5, "day_change_pct": NaN}]')
        html_text = self.card(markets=rows)
        self.assertNotIn("nan", html_text.lower())
        self.assertIn("101.5", html_text)  # the next price key that has a figure
        self.assertIn('<span class="why "></span>', html_text)  # no change, neither up nor down

    def test_a_nan_insider_figure_is_a_question_mark(self):
        html_text = self.card(insiders={"rows": [{"ticker": "AMD", "who": "J Person", "shares": float("nan"),
                                                  "price": float("inf"), "value": 300500}]})
        self.assertNotIn("nan", html_text.lower())
        self.assertNotIn("inf", html_text.lower())
        self.assertIn("300,500", html_text)
