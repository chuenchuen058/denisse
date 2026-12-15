"""python -m unittest atrium.test_needs -v

The Needs a look card as an actionable strip (atrium/ROADMAP.md "Put needs-you actions first",
Codex review 20 Nov 2026; board._needs_look / need_rows): unexpected loop exits, stops at the
usage limit or on a stuck item, running tasks over their timeout and parked / draft tasks, one row
each with its reason and a link (a loop's row on the Loop card, a task's drawer); clean stops and
running loops are not listed; a row shows up once however many sources name it; Restart is the
Loop card's own guarded Start, offered only when that is safe, and never pressed by itself. The
loop logs, process lists and launches are the made-up ones of atrium/test_loop.py."""
import html
import unittest
from unittest import mock

from atrium import board, loop
from atrium.test_board import BOARD, section
from atrium.test_loop import BUILDING, NOW, WORDS as LOOP_WORDS, ButtonBase, loop_proc

N = BOARD["needs"]
NW = N["words"]
EXITED = BUILDING  # a log that ends mid-session: with no process, an unexpected exit
LIMIT = BUILDING + ["2026-06-15 11:50:00 usage limit reached (rc=1); stopping"]
STUCK = BUILDING + ["2026-06-15 11:50:00 same item not done twice in a row; stopping"]
CLEAN = {"stop_file": BUILDING + ["2026-06-15 11:50:00 STOP file found; stopping"],
         "done": BUILDING + ["2026-06-15 11:50:00 roadmap done; stopping"],
         "max": BUILDING + ["2026-06-15 11:50:00 max_sessions reached; stopping"]}


class NeedsBase(ButtonBase):
    def look(self) -> str:
        return section(self.page(), "needs_look")

    def rows(self, look: str) -> list[str]:
        return [html.unescape(r) for r in look.split("<li")[1:]]

    def x(self, tasks=(), agents=({"lane": "claude", "label": "Claude"},)):
        return {"now": NOW, "words": BOARD["words"], "t": {"tasks": list(tasks)}, "agents": list(agents)}


class LoopNeedsTest(NeedsBase):
    def test_an_unexpected_exit_is_listed_with_its_reason_a_link_to_its_loop_row_and_restart(self):
        self.log(EXITED)
        self.procs = []
        self.loops(self.demo())
        page = self.page()
        look = section(page, "needs_look")
        self.assertIn('<div class="big">1</div>', look)
        self.assertIn(html.escape(NW["count"]["loop_exited"].format(n=1)), look)
        self.assertIn(" alert", look)
        self.assertIn(f'<span class="sd {N["class"]["loop_exited"]}"></span><b>{NW["kind"]["loop_exited"]}</b>', look)
        anchor = BOARD["loop"]["anchor"].format(key="demo")
        self.assertIn(f'<a class="t" href="#{anchor}">Demo project</a>', look)
        self.assertIn(f'id="{anchor}"', section(page, "loop"))  # the link lands on the Loop card's row
        self.assertIn(html.escape(LOOP_WORDS["reason"]["exited"].format(time="11:40")), look)
        self.assertIn('data-loop-act="start" data-loop-key="demo"', look)
        self.assertIn(html.escape(NW["confirm_restart"].format(name="Demo project")), look)
        self.assertIn('data-loop-said="demo"', look)  # what the press did shows here too
        self.assertEqual(self.started, [])  # listed, never restarted by itself

    def test_a_usage_limit_stop_and_a_stuck_item_are_listed_in_the_configs_order(self):
        other = self.tmp / "other"
        other.mkdir()
        self.log(STUCK)
        (other / loop.cfg()["dir"]).mkdir()
        (other / loop.cfg()["dir"] / loop.cfg()["log_file"]).write_text("\n".join(LIMIT) + "\n", encoding="utf-8")
        self.procs = []
        self.loops(self.demo(), self.demo(key="other", name="Other project", repo=str(other)))
        rows = self.rows(self.look())
        self.assertEqual(len(rows), 2)
        self.assertIn(NW["kind"]["loop_limit"], rows[0])  # loop_limit comes before loop_stuck in order
        self.assertIn("Other project", rows[0])
        self.assertIn(LOOP_WORDS["reason"]["limit"], rows[0])
        self.assertIn(NW["kind"]["loop_stuck"], rows[1])
        self.assertIn(LOOP_WORDS["reason"]["stuck"], rows[1])
        self.assertTrue(all('data-loop-act="start"' in r for r in rows))

    def test_clean_stops_a_running_loop_and_one_never_run_are_not_listed(self):
        cases = [(name, lines, []) for name, lines in CLEAN.items()]
        cases += [("building", BUILDING, [loop_proc(self.repo)]),
                  ("sleeping", BUILDING + ["2026-06-15 11:40:05 usage limit reached (rc=1); sleeping 257 min until the reset, then carrying on"],
                   [loop_proc(self.repo)]),
                  ("unknown", BUILDING, None)]  # no process list: not a verified exit
        self.loops(self.demo())
        for name, lines, procs in cases:
            with self.subTest(name):
                self.log(lines)
                self.procs = procs
                board._cache.clear()
                look = self.look()
                self.assertIn('<div class="big">0</div>', look)
                self.assertIn(html.escape(BOARD["words"]["needs_none"]), look)
                self.assertNotIn("<li", look)
                self.assertNotIn(" alert", look)
        self.procs = []
        (self.dir / loop.cfg()["log_file"]).unlink()  # never run
        self.assertNotIn("<li", self.look())

    def test_two_entries_for_one_repo_are_one_row(self):
        self.log(EXITED)
        self.procs = []
        self.loops(self.demo(), self.demo(key="again", name="Same repo again", repo=str(self.repo) + "/."))
        look = self.look()
        self.assertIn('<div class="big">1</div>', look)
        self.assertEqual(look.count("<li"), 1)
        self.assertIn("Demo project", look)

    def test_a_loop_whose_state_cannot_be_read_says_so_and_the_others_still_show(self):
        self.log(EXITED)
        self.procs = []
        self.loops("not an object", self.demo())
        look = self.look()
        self.assertIn(html.escape(NW["cant_loop"].format(name="", why="TypeError")), look)
        self.assertIn("Demo project", look)


class RestartTest(NeedsBase):
    def test_restart_is_offered_only_when_the_buttons_are_on_and_start_is_safe(self):
        self.log(EXITED)
        self.procs = []
        self.loops(self.demo())
        self.assertIn('data-loop-act="start"', self.look())
        self.buttons(False)
        look = self.look()
        self.assertIn("Demo project", look)  # still listed
        self.assertNotIn("<button", look)
        self.buttons(True)
        self.loops(self.demo(start=None))  # no start command
        self.assertNotIn("<button", self.look())
        self.loops(self.demo())
        self.log(LIMIT)
        self.procs = [loop_proc(self.repo)]  # its process is still there after the stop line: Start held back
        look = self.look()
        self.assertIn(NW["kind"]["loop_limit"], look)
        self.assertNotIn("<button", look)

    def test_restart_is_the_loop_cards_guarded_start_and_a_launched_one_leaves_the_strip(self):
        self.log(EXITED)
        self.procs = []
        self.loops(self.demo())
        self.assertIn('data-loop-act="start" data-loop-key="demo"', self.look())
        got = self.act("start")  # what the strip's button POSTs: the same route, token and checks
        self.assertTrue(got["ok"], got)
        self.assertEqual(len(self.started), 1)
        self.assertNotIn("<li", self.look())  # pending: starting, not an exit
        self.procs = [loop_proc(self.repo)]
        self.assertNotIn("<li", self.look())
        again = self.act("start")  # a second press once the loop shows: refused by loop.act's own check
        self.assertFalse(again["ok"])
        self.assertEqual(len(self.started), 1)


class TaskNeedsTest(NeedsBase):
    def setUp(self):
        super().setUp()
        self.loops()

    def test_stuck_parked_and_draft_tasks_in_order_with_reasons_and_drawer_links(self):
        runs = [{"id": "t-slow", "lane": "claude", "task": "Slow survey", "start_h": 10.0, "timeout_s": 3600, "stuck": True},
                {"id": "t-ok", "lane": "claude", "task": "Fine", "start_h": 11.5, "timeout_s": 3600, "stuck": False}]
        tasks = [{"id": "t-draft", "status": "draft", "task": "Draft one"},
                 {"id": "t-park", "status": "parked", "task": "Parked one"},
                 {"id": "t-q", "status": "queued", "task": "Queued one"}]
        rows, problems = board.need_rows(self.x(tasks), runs, board.needs_cfg())
        self.assertEqual(problems, [])
        self.assertEqual([r["kind"] for r in rows], ["stuck_run", "parked", "draft"])
        self.assertEqual(rows[0]["reason"], NW["stuck"].format(lane="Claude", dur=NW["dur_h"].format(h=2, m=0),
                                                             limit=NW["dur_h"].format(h=1, m=0)))
        self.assertEqual(rows[2]["reason"], NW["draft_reason"])
        html_out, alert = board._needs_look(self.x(tasks), runs)
        self.assertTrue(alert)
        # an alert kind's row says so (the study focus view keeps those); a draft is not one
        self.assertIn('<li data-task="t-slow" data-status="Stuck" data-need-alert="">', html_out)
        self.assertIn('<li data-task="t-park" data-status="Parked" data-need-alert="">', html_out)
        self.assertIn('<li data-task="t-draft" data-status="Draft">', html_out)
        self.assertNotIn("t-q", html_out)
        self.assertNotIn("t-ok", html_out)

    def test_a_task_named_twice_is_one_row_of_the_earlier_kind(self):
        runs = [{"id": "t-1", "lane": "codex", "task": "Both", "start_h": 11.0, "timeout_s": 60, "stuck": True}]
        rows, _ = board.need_rows(self.x([{"id": "t-1", "status": "parked", "task": "Both"}]), runs, board.needs_cfg())
        self.assertEqual([(r["kind"], r["task"]) for r in rows], [("stuck_run", "t-1")])
        self.assertIn("codex", rows[0]["reason"])  # a lane with no label reads as its name

    def test_order_max_and_alert_kinds_are_the_configs(self):
        tasks = [{"id": f"t-{i}", "status": "parked", "task": f"P{i}"} for i in range(3)] + \
                [{"id": "t-d", "status": "draft", "task": "D"}]
        self.edit(lambda live: live["board"]["needs"].update(order=["draft", "parked"], max=2, alert_kinds=["parked"]))
        html_out, alert = board._needs_look(self.x(tasks), [])
        self.assertTrue(alert)
        self.assertLess(html_out.index('data-task="t-d"'), html_out.index('data-task="t-0"'))
        self.assertEqual(html_out.count("<li data-task"), 2)
        self.assertIn(html.escape(NW["more"].format(n=2)), html_out)
        self.assertIn('<div class="big">4</div>', html_out)
        self.assertFalse(board._needs_look(self.x(tasks[3:]), [])[1])  # a draft alone does not tint the card

    def test_a_broken_parked_reason_keeps_the_task(self):
        with mock.patch.object(board.snapshot, "parked_reason", side_effect=RuntimeError("boom")):
            rows, _ = board.need_rows(self.x([{"id": "t-p", "status": "parked", "task": "P"}]), [], board.needs_cfg())
        self.assertEqual(rows[0]["reason"], NW["no_reason"].format(why="RuntimeError"))

    def test_nothing_is_the_empty_line(self):
        html_out, alert = board._needs_look(self.x(), [])
        self.assertEqual(html_out, f'<div class="big">0</div><div class="why">{html.escape(BOARD["words"]["needs_none"])}</div>')
        self.assertFalse(alert)

    def test_a_config_without_the_needs_block_reads_the_defaults_file(self):
        self.edit(lambda live: live["board"].pop("needs"))
        self.assertEqual(board.needs_cfg()["order"], N["order"])
        self.assertIn("<li", board._needs_look(self.x([{"id": "t-d", "status": "draft", "task": "D"}]), [])[0])

    def test_the_defaults_file_carries_the_same_needs_block(self):
        import json
        from atrium import conf
        d = json.loads(conf.DEFAULTS.read_text(encoding="utf-8"))["live"]["board"]["needs"]
        self.assertEqual(d, {k: v for k, v in N.items() if not k.startswith("_")})


if __name__ == "__main__":
    unittest.main()
