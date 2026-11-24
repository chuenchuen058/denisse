"""python -m unittest atrium.test_loop_observe -v

One look at each loop per board build (atrium/ROADMAP.md "Share loop observations within each
build", Codex review 23 Nov 2026; loop.Observations): the Needs a look, Projects, Tree, Limits,
Today and Loop cards each used to call loop.status() themselves, so a loop that died while the page
was being built could read "building" on one card and "exited" on the next. Now board.build asks
once per canonical repo and every card reads that one frozen answer; Start / Stop still look again
for themselves (status(fresh=True)). The loop logs, process lists and launches are the made-up ones
of atrium/test_loop.py; the roadmap is a temp file."""
import html
import threading
import time
import unittest
from unittest import mock

from atrium import board, loop
from atrium.test_board import BOARD, section
from atrium.test_live import w
from atrium.test_loop import BUILDING, ITEM_D, NOW, WORDS, ButtonBase, loop_proc
from atrium.test_projects import READ_ROADMAP

N = BOARD["needs"]
REAL_STATUS = loop.status


class ObserveBase(ButtonBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(board, "read_roadmap", READ_ROADMAP)  # BoardBase swaps it for an empty one
        p.start()
        self.addCleanup(p.stop)
        self.calls = []  # (repo key, fresh) for every loop.status() asked
        self.after_first = None  # what happens to the loop right after the first look (a transition)
        p = mock.patch.object(loop, "status", side_effect=self._status)
        p.start()
        self.addCleanup(p.stop)
        self.road = w(self.repo, "ROADMAP.md", f"# Demo\n\n- [x] Alpha done\n- [ ] {ITEM_D}aracters and more\n")
        self.log(BUILDING)
        self.session()

    def _status(self, p, c, now, fresh=False):
        self.calls.append((loop.repo_key(p), fresh))
        st = REAL_STATUS(p, c, now, fresh)
        if len(self.calls) == 1 and self.after_first:
            self.after_first()
        return st

    def everywhere(self, *loops):
        """The demo loop on the Loop card, joined to a Projects row, drawn on in the Limits card."""
        self.loops(*(loops or (self.demo(),)))
        self.edit(lambda live: (
            live["board"]["roadmaps"].update(projects=[{"key": "demo", "name": "Demo project", "roadmap": str(self.road),
                                                        "repo": "", "loop": "demo", "colour": "#123456"}]),
            live["board"].setdefault("allowance", {}).update(
                on=True, groups=[{"agent": "claude", "label": "Claude", "lanes": [], "loops": ["demo"]}])))

    def dies(self):
        self.procs = []  # the log still ends mid-session: read again now, an unexpected exit

    def demo_calls(self):
        return [c for c in self.calls if c[0] == loop.repo_key(self.demo())]


class OneLookTest(ObserveBase):
    def test_each_repo_is_read_once_per_build_however_many_cards_ask(self):
        self.everywhere()
        page = self.page()
        self.assertEqual(self.demo_calls(), [(loop.repo_key(self.demo()), False)])
        for cid in ("loop", "needs_look", "roadmaps", "today", "limits"):
            self.assertIn(cid, page)
        # and every card did use it: the Loop card's state, the Projects row's item, Today's running row
        self.assertIn(WORDS["state"]["building"], section(page, "loop"))
        self.assertIn(BOARD["roadmaps"]["words"]["now"], section(page, "roadmaps"))
        self.assertIn(BOARD["today"]["words"]["running"], section(page, "today"))

    def test_two_entries_for_one_repo_are_one_look(self):
        self.everywhere(self.demo(), self.demo(key="again", name="Same repo"))
        self.page()
        self.assertEqual(len(self.demo_calls()), 1)

    def test_a_loop_that_dies_mid_build_reads_the_same_on_every_card(self):
        self.everywhere()
        self.after_first = self.dies
        page = self.page()
        self.assertEqual(len(self.demo_calls()), 1)
        self.assertIn(WORDS["state"]["building"], section(page, "loop"))
        self.assertNotIn(WORDS["state"]["exited"], page)
        look = section(page, "needs_look")
        self.assertNotIn(N["words"]["kind"]["loop_exited"], look)  # not listed as exited beside a building card
        self.assertIn(BOARD["roadmaps"]["words"]["now"], section(page, "roadmaps"))
        self.assertIn(BOARD["today"]["words"]["running"], section(page, "today"))
        # the next build reads it again and every card now says it exited
        self.calls.clear()
        page = self.page()
        self.assertEqual(len(self.demo_calls()), 1)
        self.assertIn(WORDS["state"]["exited"], section(page, "loop"))
        self.assertIn(N["words"]["kind"]["loop_exited"], section(page, "needs_look"))
        self.assertNotIn(BOARD["roadmaps"]["words"]["now"], section(page, "roadmaps"))

    def test_with_per_build_off_each_card_reads_again_and_the_transition_shows(self):
        self.everywhere()
        self.edit(lambda live: live["board"]["loop"].update(observe={"per_build": False}))
        self.after_first = self.dies
        page = self.page()
        self.assertGreaterEqual(len(self.demo_calls()), 4)
        self.assertIn(WORDS["state"]["exited"], page)  # a card that looked later saw the exit: the old way

    def test_a_loop_that_cannot_be_read_is_read_once_and_said_on_each_card(self):
        self.everywhere()

        def broken(p, c, now, fresh=False):
            self.calls.append((loop.repo_key(p), fresh))
            raise PermissionError("locked")
        with mock.patch.object(loop, "status", side_effect=broken):
            page = self.page()
        self.assertEqual(len(self.demo_calls()), 1)
        self.assertIn(html.escape(N["words"]["cant_loop"].format(name="Demo project", why="PermissionError")),
                      section(page, "needs_look"))
        self.assertIn("PermissionError", section(page, "loop"))
        self.assertIn("PermissionError", section(page, "today"))

    def test_start_still_checks_the_processes_now(self):
        self.buttons(True)
        self.everywhere()
        self.log(BUILDING + ["2026-06-15 11:50:00 STOP file found; stopping"])
        self.procs = []
        self.assertIn('data-loop-act="start" data-loop-key="demo"', section(self.page(), "loop"))
        self.procs = [loop_proc(self.repo)]  # a loop started from a console since the page was built
        self.calls.clear()
        said = self.act("start")
        self.assertFalse(said["ok"])
        self.assertEqual(said["said"], WORDS["running"].format(name="Demo project"))
        self.assertEqual(self.calls, [(loop.repo_key(self.demo()), True)])
        self.assertIn(True, self.asked)  # the process list was read fresh, not the page's
        self.assertEqual(self.started, [])


class ObservationsTest(ObserveBase):
    def test_an_observation_is_frozen_all_the_way_down(self):
        self.loops(self.demo())
        ob = loop.Observations(NOW)
        st = ob.of(self.demo())
        with self.assertRaises(TypeError):
            st["state"] = "stopped"
        self.assertIsInstance(st["events"], tuple)
        with self.assertRaises(TypeError):
            st["events"][0]["event"] = "x"
        self.assertIsInstance(st["actions"], tuple)
        self.assertIs(ob.of(self.demo()), st)
        self.assertEqual(len(self.calls), 1)

    def test_threads_of_one_build_share_one_look_and_builds_do_not(self):
        self.loops(self.demo())
        slow = lambda p, c, now, fresh=False: (time.sleep(0.05), self._status(p, c, now, fresh))[1]  # noqa: E731
        got = []
        with mock.patch.object(loop, "status", side_effect=slow):
            ob = loop.Observations(NOW)
            ts = [threading.Thread(target=lambda: got.append(ob.of(self.demo()))) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(len(self.calls), 1)
            self.assertTrue(all(g is got[0] for g in got))
            other = loop.Observations(NOW)  # another build (another thread's x): its own look
            self.assertIsNot(other.of(self.demo()), got[0])
        self.assertEqual(len(self.calls), 2)

    def test_a_card_built_on_its_own_reads_the_loop_itself(self):
        self.loops(self.demo())
        x = {"now": NOW}
        self.assertIsNot(loop.observed(x), loop.observed(x))
        seen = loop.observing(x)
        self.assertIs(loop.observed(seen), seen[loop.SEEN_KEY])
        self.assertNotIn(loop.SEEN_KEY, x)  # the caller's data is not changed

    def test_observing_is_off_when_the_config_says_and_on_for_an_older_config(self):
        self.loops(self.demo())
        self.assertIn(loop.SEEN_KEY, loop.observing({"now": NOW}))  # the test config has no observe block
        self.edit(lambda live: live["board"]["loop"].update(observe={"per_build": False}))
        self.assertNotIn(loop.SEEN_KEY, loop.observing({"now": NOW}))

    def test_the_defaults_file_carries_the_observe_block(self):
        self.assertEqual(loop.cfg()["observe"], {"per_build": True})


if __name__ == "__main__":
    unittest.main()
