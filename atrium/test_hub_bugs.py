"""python -m unittest atrium.test_hub_bugs -v

The hub bugs Chuen saw on 25 Nov 2026 at 19:49 ("the hub is buggy"), 1280x665, after the
blank-space fix 115cc17 (atrium/ROADMAP.md), each pinned at its root:

1. Progress: its value column ran past the card's right edge. The layout's light rule narrowed
   the card to one column for having little text, without checking its rows still fit (they
   have fixed name and value columns). Checked: a narrowed card that overflows widens again
   (layout.fit). Browser checks at 1280x665, 1920x1080 and 844x390: no text runs past its card.
2. What to work on: the branches sat in a grid of equal cells, so a short branch left a hole
   under it and the last one started a row of its own. Checked: they flow down balanced columns,
   no more columns than branches: no hole between a branch and the one above it.
3. Do next: a line due yesterday came back as "you are behind on this" (a past date was read
   as no deadline), and coursework already handed in was suggested. Checked: a deadline whose time
   is past puts its line on an "Overdue - still relevant?" line, never among the 3, and a line
   saying something is submitted leaves out every line naming the same numbered thing.
4. Do next: a different 3 on each reload. A model that was busy on a retry replaced the
   answer it had given, a restart forgot it, and it was asked again every half hour. Checked: the
   model's answer stands, saved, until the facts change.
5. "state.json is 8 d old" on every agent, Merged, Progress, Credits and Today card while
   Orchestra was paused. Checked: those cards say "as of Orchestra's pause" and the age is said once,
   under the header.

Temp .review and vault, a fixed clock, no network, no model; the browser checks use the installed
Edge through Playwright and skip without it."""
import datetime as dt
import html
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from atrium import board
from atrium.test_board import BOARD, section
from atrium.test_compact import BrowserBase, tearDownModule as _close
from atrium.test_freshness import FR, FW, SRC, Base as FreshBase, state_of, summary
from atrium.test_layout import SIZES
from atrium.test_live import w as wr
from atrium.test_suggest import FRI, HOT, SHIPPED, Base as SuggestBase, w

LAY = BOARD["layout"]
PROGRESS = json.loads((Path(board.__file__).parent / "config.json").read_text(encoding="utf-8"))["live"]["progress"]["bars"]
SG = SHIPPED["suggest"]
OD = SG["overdue"]
PAUSED = FR["paused"]


def tearDownModule():
    _close()


# -- 1 and 2: in the browser ---------------------------------------------------------------
# Every element inside a card that reaches past the card's inner edges (a tooltip's ::after is no
# element; hidden and closed things have no box), by card key.
OVERFLOW = """() => [...document.querySelectorAll('#grid > *')].filter(c => c.getClientRects().length).flatMap(card => {
  const r = card.getBoundingClientRect(), s = getComputedStyle(card);
  const left = r.left + parseFloat(s.borderLeftWidth), right = r.right - parseFloat(s.borderRightWidth);
  return [...card.querySelectorAll('*')].filter(el => { const b = el.getBoundingClientRect();
      return b.width && (b.right > right + 1 || b.left < left - 1); })
    .map(el => card.dataset.key + ': ' + (el.className || el.tagName) + ' "' + (el.textContent || '').trim().slice(0, 30) + '"'); })"""
# The tree's branches: each one's box, and the tree's columns as the browser laid them out.
BRANCHES = """() => { const t = document.querySelector('#grid > [data-key=tree] .tree'), tr = t.getBoundingClientRect();
  const s = getComputedStyle(t);
  return {top: tr.top + parseFloat(s.paddingTop), gap: parseFloat(s.columnGap), width: tr.width, count: s.columnCount, colw: s.columnWidth,
          b: [...t.children].filter(u => u.getClientRects().length).map(u => { const r = u.getBoundingClientRect();
            return {left: Math.round(r.left), top: r.top, bottom: r.bottom}; })}; }"""


class LayoutTest(BrowserBase):
    def view(self, width, height, theme="light"):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.add_init_script(f"try {{ localStorage.setItem({json.dumps(BOARD['theme_storage_key'])}, {json.dumps(theme)}); }} catch (e) {{}}")
        page.goto(self.base + "?once")
        page.wait_for_selector("#grid.packed > [data-key=progress]", timeout=20000)
        page.wait_for_timeout(100)  # a ResizeObserver round
        return page

    def test_no_text_runs_past_its_card_at_any_size(self):
        for width, height in SIZES:
            for theme in ("light", "dark"):
                with self.subTest(size=(width, height), theme=theme):
                    page = self.view(width, height, theme)
                    self.assertEqual(page.evaluate(OVERFLOW), [])
                    page.close()

    def as_seen(self, page):
        """The Progress card as Chuen saw it on 25 Nov: three short rows, so the light rule narrows it."""
        rows = [[b["label"], b["text"].format(v=v, m=m)] for b, (v, m) in zip(PROGRESS, [(0, 7), (33, 37), (0, 5)])]
        self.assertLessEqual(sum(len(l) + len(t) for l, t in rows), LAY["light"]["chars"])
        page.evaluate("""rows => { const c = D.board.cards.find(c => c.key === 'progress'), d = document.createElement('div');
          d.innerHTML = c.html; const tpl = d.querySelector('.reset'), h3 = d.querySelector('h3').outerHTML;
          c.html = h3 + rows.map(([l, t]) => { const r = tpl.cloneNode(true); r.querySelector('b').textContent = l;
            r.querySelector('.cd').textContent = t; return r.outerHTML; }).join(''); draw(); }""", rows)
        page.wait_for_timeout(50)

    def progress_over(self, page):
        return [o for o in page.evaluate(OVERFLOW) if o.startswith("progress")]

    def test_progress_fits_at_1280_and_overflowed_before_fit(self):
        page = self.view(1280, 665)
        self.as_seen(page)
        self.assertEqual(self.progress_over(page), [])
        # the light rule did narrow it: fit widened it again, no wider than its own span
        span = int(page.evaluate("getComputedStyle(document.querySelector('#grid > [data-key=progress]')).gridColumnStart").split()[1])
        self.assertGreater(span, LAY["light"]["span"])
        self.assertLessEqual(span, LAY["spans"]["span2"])

    def test_without_fit_progress_runs_past_its_edge_as_chuen_saw(self):
        self.edit(lambda live: live["board"]["layout"].update(fit=False))  # before the hub's first build
        page = self.view(1280, 665)
        self.as_seen(page)
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('#grid > [data-key=progress]')).gridColumnStart"),
                         f"span {LAY['light']['span']}")
        self.assertTrue(self.progress_over(page))  # the value column past the card's right edge

    def test_a_card_that_fits_narrow_stays_narrow(self):
        page = self.view(1280, 665)
        page.evaluate("""() => { const c = D.board.cards.find(c => c.key === 'today');
          c.html = c.html.split('</h3>')[0] + '</h3><div class="none">Orchestra is paused since 14:02 · no runs today</div>'; draw(); }""")
        page.wait_for_timeout(50)
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('#grid > [data-key=today]')).gridColumnStart"),
                         f"span {LAY['light']['span']}")

    def test_the_tree_packs_its_branches_without_holes(self):
        for width, height in SIZES:
            with self.subTest(size=(width, height)):
                page = self.view(width, height)
                m = page.evaluate(BRANCHES)
                self.assertGreater(len(m["b"]), 1, m)
                self.assertEqual(m["count"], str(len(m["b"])))  # no more columns than branches
                cols = {}
                for b in m["b"]:
                    cols.setdefault(b["left"], []).append(b)
                fit = max(1, int((m["width"] + m["gap"]) // (float(m["colw"].rstrip("px")) + m["gap"])))
                self.assertEqual(len(cols), min(len(m["b"]), fit), m)  # every column it has is used
                for col in cols.values():
                    col.sort(key=lambda b: b["top"])
                    self.assertLess(abs(col[0]["top"] - m["top"]), 2, m)  # each column starts at the top
                    for above, below in zip(col, col[1:]):
                        self.assertLess(abs(below["top"] - above["bottom"]), 2, m)  # and has no hole
                page.close()


class TreeHtmlTest(FreshBase):
    def test_the_tree_says_how_many_branches_it_has(self):
        tree = section(self.page(), "tree")
        n = len(re.findall(r'<ul data-group="', tree))
        self.assertGreater(n, 0)
        self.assertIn(f'<div class="tree" style="--tree-n:{n}">', tree)


# -- 5: Orchestra paused, its old sources said once -------------------------------------------
class PausedSourcesTest(FreshBase):
    ORCHESTRA_CARDS = ("lane:claude", "merged", "progress", "credits", "today")

    def pause(self):
        wr(self.review, BOARD["idle"]["control_file"],
           json.dumps({"paused": True, "paused_at": (self.now - dt.timedelta(days=8)).isoformat()}))

    def header(self, page):
        return html.unescape(page.split('id="top"', 1)[1].split('id="rings"', 1)[0])

    def old(self):
        self.age("state.json", 8 * 86400)
        self.age("runner.log", 8 * 86400)

    def test_while_paused_the_age_is_said_once_under_the_header(self):
        self.pause()
        self.old()
        page = self.page()
        for key in self.ORCHESTRA_CARDS:
            card = section(page, key)
            self.assertNotIn("8 d", summary(card), key)  # no card says the age itself
            self.assertNotEqual(state_of(card), "stale", key)
        for key in ("lane:claude", "merged", "progress", "credits"):  # Today also has the loop logs: its own state
            self.assertEqual(state_of(section(page, key)), "paused", key)
            self.assertEqual(summary(section(page, key)), FW["sum_paused"], key)
        idle, paused = board.idle_reason({"now": self.now, "state": {}, "power": {}})
        self.assertTrue(paused)
        names = PAUSED["join"].join([SRC["state"]["name"], SRC["runner_log"]["name"]])
        notice = PAUSED["notice"].format(idle=idle, names=names, age="8 d")
        self.assertEqual(self.header(page).count(notice), 1)
        self.assertEqual(html.unescape(page).count(notice), 1)
        self.assertIn(f'class="{PAUSED["class"]}" data-section="paused_sources"', page)
        # opened, a card's row still gives the source's own time and why it is not newer
        credits = html.unescape(section(page, "credits"))
        self.assertIn(FW["row_paused"], credits)

    def test_running_orchestra_still_flags_an_old_source_on_its_cards(self):
        self.old()
        page = self.page()
        self.assertEqual(state_of(section(page, "credits")), "stale")
        self.assertNotIn("paused_sources", page)

    def test_a_source_that_cannot_be_read_while_paused_still_says_so(self):
        self.pause()
        wr(self.review, "state.json", "{not json")
        page = self.page()
        self.assertEqual(state_of(section(page, "credits")), "failed")
        self.assertNotIn("paused_sources", page)

    def test_a_fresh_source_while_paused_is_its_age(self):
        self.pause()
        self.age("state.json", 20 * 60)
        self.age("runner.log", 20 * 60)
        page = self.page()
        self.assertEqual(state_of(section(page, "credits")), "ok")
        self.assertNotIn("paused_sources", page)


# -- 3: past deadlines and finished things ------------------------------------------------------
LATE = "- EM + Signals coursework due Tue 24 Nov 16:00\n"
THU = dt.datetime(2026, 11, 26, 10, 0)  # two days after it (a Thursday, outside the study slots)


class OverdueTest(SuggestBase):
    def add(self, extra):
        w(self.vault, "hot.md", HOT.replace("- Renew the library books\n", "- Renew the library books\n" + extra))

    def late(self, d):
        return [o for o in d["overdue"] if o["title"].startswith("EM + Signals")]

    def test_a_deadline_past_is_on_the_still_relevant_line_never_among_the_3(self):
        self.add(LATE)
        d = self.s.current(THU, [], model_up=False)
        self.assertFalse(any(i["title"].startswith("EM + Signals") for i in d["items"]))
        self.assertEqual(len(self.late(d)), 1)
        self.assertEqual(self.late(d)[0]["was"], dt.datetime(2026, 11, 24, 16, 0))
        card = html.unescape(self.s.card(d))
        self.assertIn(OD["heading"], card)
        self.assertIn(OD["row"].format(title="EM + Signals coursework due Tue 24 Nov 16:00",
                                       date=dt.date(2026, 11, 24).strftime(SG["why"]["date"])), card)
        self.assertNotIn('<b class="t">EM + Signals', card)  # never one of the 3 ("you are behind on this")
        self.assertEqual(len(d["items"]), SG["count"])  # the 3 are filled from what is still ahead

    def test_the_time_of_day_counts(self):
        self.add(LATE)
        before = self.s.current(dt.datetime(2026, 11, 24, 15, 0), [], model_up=False)
        self.assertEqual(self.late(before), [])
        f = self.by_title(before["facts"], "EM + Signals")
        self.assertEqual(f["deadline"], dt.date(2026, 11, 24))
        after = self.s.current(dt.datetime(2026, 11, 24, 16, 30), [], model_up=False)
        self.assertEqual(len(self.late(after)), 1)

    def test_a_long_past_deadline_is_left_out(self):
        self.add(LATE)
        d = self.s.current(dt.datetime(2026, 11, 24, 16) + dt.timedelta(days=OD["keep_days"], hours=1), [], model_up=False)
        self.assertFalse(any(f["title"].startswith("EM + Signals") for f in d["facts"]))

    def test_a_past_date_without_a_due_word_is_no_deadline(self):
        self.add("- Tidy the notes from the 20 Nov lecture\n")
        f = self.by_title(self.s.gather(THU, []), "Tidy the notes")
        self.assertIsNone(f["overdue"])
        self.assertTrue(f["rank"])

    def test_the_model_never_gets_or_picks_an_overdue_line(self):
        self.add(LATE)
        facts = self.s.gather(THU, [])
        late = self.by_title(facts, "EM + Signals")
        self.assertNotIn(late["id"], self.s.prompt(facts, THU, self.s._c()))
        reply = json.dumps({"items": [{"title": "Finish the coursework", "why": "late", "minutes": 30,
                                       "source": late["id"], "kind": "study"}]})
        d = self.s.current(THU, [], ask=lambda t, c: reply, wait=True)
        self.assertNotIn(late["id"], [i["id"] for i in d["items"]])

    def test_done_on_an_overdue_line_clears_it(self):
        self.add(LATE)
        d = self.s.current(THU, [], model_up=False)
        fid = self.late(d)[0]["id"]
        self.assertIn(f'data-suggest="done" data-id="{fid}"', self.s.card(d))
        self.s.act("done", fid, THU)
        self.assertEqual(self.late(self.s.current(THU, [], model_up=False)), [])
        self.assertIn("~~EM + Signals coursework due Tue 24 Nov 16:00~~", self.hot_text())

    def hot_text(self):
        return (self.vault / "hot.md").read_text(encoding="utf-8")


class FinishedTest(SuggestBase):
    NOTE = "Atlas/Academic/Don/Don - EM progress.md"

    def test_a_submitted_coursework_is_never_suggested_from_any_note(self):
        w(self.vault, "hot.md", HOT.replace("- Renew the library books\n",
                                            "- Renew the library books\n- EM coursework 1 submitted 24 Nov\n"))
        w(self.vault, self.NOTE, "# EM\n\n## Next\n- Read Week 4/coursework1.pdf\n- Revise phasors\n")
        facts = self.s.gather(THU, [])
        text = "\n".join(f["title"] + "\n" + f["text"] for f in facts)
        self.assertNotIn("submitted", text)  # the line saying so is no task
        self.assertNotIn("coursework1", text)  # nor is any line naming the same coursework
        self.assertIn("Revise phasors", self.by_title(facts, "Study: EM")["text"])  # the rest of the note stays

    def test_not_submitted_is_still_a_task(self):
        w(self.vault, "hot.md", HOT.replace("- Renew the library books\n",
                                            "- Renew the library books\n- CW2 not submitted yet\n"))
        self.assertTrue(any(f["title"].startswith("CW2") for f in self.s.gather(THU, [])))

    def test_another_coursework_number_stays(self):
        w(self.vault, "hot.md", HOT.replace("- Renew the library books\n",
                                            "- Renew the library books\n- coursework 1 handed in\n- Start coursework 2\n"))
        titles = [f["title"] for f in self.s.gather(THU, [])]
        self.assertIn("Start coursework 2", titles)
        self.assertFalse(any("coursework 1" in t for t in titles))

    def test_a_note_with_only_finished_things_is_no_fact(self):
        w(self.vault, self.NOTE, "# EM\n\n## Next\n- Lab 3 completed\n")
        self.assertFalse(any(f["title"] == "Study: EM" for f in self.s.gather(THU, [])))


# -- 4: the same 3 on every reload until the facts change ------------------------------------------
class StableTest(SuggestBase):
    def answer(self, f, title="From the model"):
        return json.dumps({"items": [{"title": title, "why": "w", "minutes": 20, "source": f["id"], "kind": "admin"}]})

    def titles(self, d):
        return [i["title"] for i in d["items"]]

    def test_a_busy_model_later_never_takes_back_its_answer(self):
        f = self.facts()
        first = self.s.current(FRI, [], ask=lambda t, c: self.answer(f[0]), wait=True)
        self.assertEqual(first["mode"], "model")
        # long after the refresh time, the model is busy: in an unstable config it is asked again,
        # and its failure must still not bring the rules' 3 back
        self.cfg["suggest"]["stable"] = False
        self._write_cfg()
        later = self.s.time.monotonic() + SG["suggest_refresh_minutes"] * 60 + 1
        with mock.patch.object(self.s.time, "monotonic", return_value=later):
            busy = mock.Mock(side_effect=TimeoutError("lease held"))
            again = self.s.current(FRI, [], ask=busy, wait=True)
        busy.assert_called_once()
        self.assertEqual(again["mode"], "model")
        self.assertEqual(self.titles(again), self.titles(first))

    def test_stable_is_never_asked_again_for_the_same_facts(self):
        f = self.facts()
        ask = mock.Mock(return_value=self.answer(f[0]))
        first = self.s.current(FRI, [], ask=ask, wait=True)
        later = self.s.time.monotonic() + 24 * 3600
        with mock.patch.object(self.s.time, "monotonic", return_value=later):
            for _ in range(3):
                self.assertEqual(self.titles(self.s.current(FRI, [], ask=ask, wait=True)), self.titles(first))
        self.assertEqual(ask.call_count, 1)

    def test_a_restarted_hub_shows_the_same_3_without_asking(self):
        f = self.facts()
        first = self.s.current(FRI, [], ask=lambda t, c: self.answer(f[0]), wait=True)
        self.assertTrue((self.review / SG["keep_file"]).exists())
        self.s._mem.clear()  # what a restart forgets
        ask = mock.Mock(side_effect=AssertionError("asked again"))
        d = self.s.current(FRI, [], ask=ask, wait=True)
        ask.assert_not_called()
        self.assertEqual(d["mode"], "model")
        self.assertEqual(self.titles(d), self.titles(first))

    def test_changed_facts_or_a_study_slot_ask_again(self):
        f = self.facts()
        ask = mock.Mock(return_value=self.answer(f[0]))
        self.s.current(FRI, [], ask=ask, wait=True)
        slot = FRI.replace(hour=int(SG["study_slots"][0]["from"][:2]))  # same day, a study slot begins
        self.assertNotEqual(self.s.fingerprint(self.s.gather(slot, []), slot), self.s.fingerprint(f, FRI))
        self.s.current(slot, [], ask=ask, wait=True)
        self.assertEqual(ask.call_count, 2)
        w(self.vault, "hot.md", HOT.replace("Renew the library books", "Renew the library books today"))
        ask.return_value = self.answer(self.facts()[0])
        self.s.current(FRI, [], ask=ask, wait=True)
        self.assertEqual(ask.call_count, 3)

    def test_a_saved_answer_for_other_facts_is_not_used(self):
        f = self.facts()
        self.s.current(FRI, [], ask=lambda t, c: self.answer(f[0], "Old answer"), wait=True)
        self.s._mem.clear()
        w(self.vault, "hot.md", HOT.replace("Renew the library books", "Renew the library books today"))
        d = self.s.current(FRI, [], model_up=False)
        self.assertEqual(d["mode"], "rules")
        self.assertNotIn("Old answer", self.titles(d))


class ConfigTest(unittest.TestCase):
    def test_both_config_files_carry_the_new_keys(self):
        from atrium import conf
        defaults = json.loads((conf.DEFAULT.parent / "config_defaults.json").read_text(encoding="utf-8"))
        for k in ("stable", "keep_file", "overdue", "finished"):
            self.assertEqual(SG[k], defaults["suggest"][k], k)
        self.assertEqual(FR["paused"], defaults["live"]["board"]["freshness"]["paused"])
        self.assertIn("paused", FR["order"])
        self.assertEqual(LAY["fit"], defaults["live"]["board"]["layout"]["fit"])
        self.assertIn("fit", board.LAYOUT_PAGE_KEYS)


if __name__ == "__main__":
    unittest.main()
