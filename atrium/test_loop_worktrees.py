"""python -m unittest atrium.test_loop_worktrees -v

Every Claude Code loop, worktree copies included (atrium/ROADMAP.md "Show every Claude Code loop,
including worktree copies", Chuen 25 Nov 2026; atrium/loop.py projects()). On 25 Nov five
sessions were working, three of them in worktree copies, and the card showed two. The loops
are now the config's projects plus each of their repos' `git worktree list` entries holding a
.claude-loop/loop.log; each row says its folder and branch, and the Claude lane counts the
running ones as working. git's answer is always a made-up one here (Base patches
loop._git_worktrees), as is the process list; a temp repo and its temp copies, the fixed clock."""
import datetime as dt
import html
import re
import shutil
import unittest

from atrium import loop
from atrium.test_board import BOARD, section
from atrium.test_loop import BUILDING, ITEM_A, ITEM_D, Base, loop_proc

C = BOARD["loop"]


def porcelain(*trees) -> str:
    """`git worktree list --porcelain` text: (path, branch or None for detached, prunable)."""
    out = []
    for path, branch, *gone in trees:
        out += [f"worktree {path}", "HEAD 0123456789abcdef0123456789abcdef01234567",
                f"branch refs/heads/{branch}" if branch else "detached"]
        if gone and gone[0]:
            out.append("prunable gitdir file points to non-existent location")
        out.append("")
    return "\n".join(out)


DONE = ["2026-06-15 09:00:00 loop started; waiting for nothing", f"2026-06-15 09:00:00 session 1: {ITEM_A}",
        "2026-06-15 09:30:00 session 1 ended rc=0; item done", "2026-06-15 09:30:20 roadmap done; stopping"]
OLD = ["2026-06-13 09:00:00 loop started; waiting for nothing", f"2026-06-13 09:00:00 session 1: {ITEM_D}"]


class ParseTest(unittest.TestCase):
    def test_porcelain_blocks_with_branch_detached_and_prunable(self):
        text = porcelain(("C:/r/main", "master"), ("C:/r/wt-a", "loop/a"), ("C:/r/wt-b", None), ("C:/r/gone", "x", True))
        got = loop.parse_worktrees(text.replace("\n", "\r\n"))  # git on Windows may end lines either way
        self.assertEqual([(t["path"], t["branch"], t["detached"], t["prunable"]) for t in got],
                         [("C:/r/main", "master", False, False), ("C:/r/wt-a", "loop/a", False, False),
                          ("C:/r/wt-b", "", True, False), ("C:/r/gone", "x", False, True)])
        self.assertEqual(loop.parse_worktrees(""), [])


class WorktreeBase(Base):
    def setUp(self):
        super().setUp()
        self.copies = {}

    def copy(self, folder: str, branch: str | None, lines=None):
        """A worktree copy of the demo repo beside it, with its own loop log (lines; None: no log)."""
        path = self.tmp / folder
        path.mkdir()
        if lines is not None:
            (path / C["dir"]).mkdir()
            (path / C["dir"] / C["log_file"]).write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.copies[folder] = (path, branch)
        return path

    def git(self, *extra):
        trees = [(self.repo, "master")] + [(p, b) for p, b in self.copies.values()] + list(extra)
        self.trees = loop.parse_worktrees(porcelain(*[(str(p).replace("\\", "/"), b, *g) for p, b, *g in trees]))

    def keys(self, card: str) -> list[str]:
        return [html.unescape(k) for k in re.findall(r'<div class="proj loop"[^>]*data-loop="([^"]*)"', card)]


class WorktreeCardTest(WorktreeBase):
    def test_a_running_copy_is_its_own_row_with_folder_branch_item_and_since_when(self):
        self.log(BUILDING)
        wt = self.copy("demo-wt-page", "loop/page-fixes", BUILDING)
        self.procs = [loop_proc(self.repo), loop_proc(wt, pid=777)]
        self.git()
        self.loops(self.demo())
        card = self.card()
        self.assertEqual(self.keys(card), ["demo", "demo-demo-wt-page"])
        lc, words = loop.cfg(), loop.cfg()["words"]
        self.assertIn(html.escape(lc["worktrees"]["name"].format(name="Demo project", folder="demo-wt-page")), card)
        self.assertIn(html.escape(words["where_line"].format(folder="demo-wt-page", branch="loop/page-fixes")), card)
        self.assertIn(html.escape(words["where_copy"]), card)
        self.assertIn(html.escape(words["where_line"].format(folder="demo", branch="master")), card)  # the checkout too
        copy_row = card.split('data-loop="demo-demo-wt-page"')[1]
        self.assertIn(f'{C["words"]["state"]["building"]}</span>', copy_row)
        self.assertIn(html.escape(C["words"]["since"].format(time="11:20", dur=C["words"]["dur_min"].format(m=39))), copy_row)
        self.assertNotIn('data-loop-act="start"', copy_row)  # a copy has no Start of its own

    def test_the_claude_lane_counts_running_loops_as_working(self):
        self.log(BUILDING)
        wt = self.copy("demo-wt-keats", "loop/keats", BUILDING)
        self.procs = [loop_proc(self.repo), loop_proc(wt, pid=778)]
        self.git()
        self.loops(self.demo())
        page = self.page()
        lane = section(page, f'lane:{loop.cfg()["lane"]["lane"]}')
        words = BOARD["words"]
        self.assertIn(f'>{words["state_working"]}', lane)
        self.assertNotIn(words["no_task"], lane)
        task = html.escape(loop.cfg()["words"]["lane_task"].format(name="Demo project"))
        self.assertEqual(lane.count(f'<div class="task">{task}'), 2)  # the checkout's loop and the copy's
        self.assertIn("Delta", lane)  # the item it is on
        self.assertIn("demo-wt-keats", lane)
        self.assertNotIn(" idle", lane.split(">")[0])  # the card is not drawn idle
        for other in (a["lane"] for a in self.live.collect()["agents"] if a["lane"] != loop.cfg()["lane"]["lane"]):
            self.assertNotIn("demo-wt-keats", section(page, f"lane:{other}"), other)

    def test_a_finished_copy_shows_roadmap_done_and_is_not_working(self):
        self.procs = []
        wt = self.copy("demo-wt-done", "loop/done", DONE)
        self.git()
        self.loops(self.demo())
        card = self.card()
        row = card.split('data-loop="demo-demo-wt-done"')[1]
        self.assertIn(C["words"]["state"]["done"], row)
        self.assertEqual(loop.working(loop.observing({"now": self.now}), "claude"), [])
        self.assertTrue(wt.is_dir())

    def test_a_stale_copy_is_left_out_and_a_quiet_one_with_its_process_stays(self):
        hide = loop.cfg()["worktrees"]["hide_after_h"]
        self.assertLess(hide, 24)  # OLD's last line is two days before the clock
        self.copy("demo-wt-old", "loop/old", OLD)
        self.copy("demo-wt-done", "loop/done", DONE)
        self.procs = []
        self.git()
        self.loops(self.demo())
        self.assertEqual(self.keys(self.card()), ["demo", "demo-demo-wt-done"])
        old = self.copies["demo-wt-old"][0]
        self.procs = [loop_proc(old, pid=31, created=dt.datetime(2026, 6, 13, 8, 59, 59))]  # still running, however quiet
        loop._TREES.clear()
        self.assertIn("demo-demo-wt-old", self.keys(self.card()))

    def test_a_removed_folder_or_a_copy_with_no_loop_is_left_out(self):
        self.copy("demo-wt-noloop", "feature", None)  # a worktree no loop ran in (an orchestra review copy)
        gone = self.copy("demo-wt-gone", "loop/gone", BUILDING)
        shutil.rmtree(gone)  # its folder removed by hand: git still lists it
        self.git((self.tmp / "demo-wt-pruned", "loop/pruned", True))
        self.loops(self.demo())
        self.assertEqual(self.keys(self.card()), ["demo"])

    def test_git_that_cannot_answer_or_a_broken_block_leaves_the_configs_loops(self):
        self.log(BUILDING)
        self.copy("demo-wt-page", "loop/page-fixes", BUILDING)
        self.trees = None
        self.loops(self.demo())
        self.assertEqual(self.keys(self.card()), ["demo"])
        self.git()
        loop._TREES.clear()
        self.loops(self.demo(), worktrees={"key": "{nope}"})  # a broken key template: only the copies are lost
        self.assertEqual(self.keys(self.card()), ["demo"])

    def test_off_in_config_shows_only_the_configs_loops(self):
        self.copy("demo-wt-page", "loop/page-fixes", BUILDING)
        self.git()
        self.loops(self.demo(), worktrees=dict(loop.cfg()["worktrees"], on=False))
        self.assertEqual(self.keys(self.card()), ["demo"])

    def test_a_copy_listed_under_two_projects_shows_once_and_the_key_is_an_anchor(self):
        self.copy("demo wt (2)", "loop/x", BUILDING)
        self.git()
        self.loops(self.demo(), self.demo(key="again", name="Again"))
        keys = self.keys(self.card())
        self.assertEqual(len(keys), 3)
        self.assertEqual(keys[2], "demo-demo-wt-2-")  # what an id cannot hold became '-'

    def test_the_copys_log_is_watched_and_stop_writes_its_stop_file(self):
        wt = self.copy("demo-wt-page", "loop/page-fixes", BUILDING)
        self.git()
        self.loops(self.demo())
        self.assertIn(wt / C["dir"] / C["log_file"], loop.watch_files())
        self.buttons(True)
        from atrium import run_claude
        got = loop.act({"action": "stop", "key": "demo-demo-wt-page", "token": run_claude.TOKEN})
        self.assertTrue(got["ok"])
        self.assertTrue((wt / C["dir"] / C["stop_file"]).is_file())
        self.assertFalse((self.dir / C["stop_file"]).exists())  # not the main checkout's
        with self.assertRaises(ValueError):  # a copy has no start command
            loop.act({"action": "start", "key": "demo-demo-wt-page", "token": run_claude.TOKEN})

    def test_git_is_asked_once_per_repo_within_cache_s(self):
        self.copy("demo-wt-page", "loop/page-fixes", BUILDING)
        self.git()
        self.loops(self.demo())
        self.card()
        self.card()
        self.assertEqual(loop._git_worktrees.call_count, 1)


if __name__ == "__main__":
    unittest.main()
