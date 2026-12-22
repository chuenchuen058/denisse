"""python -m unittest atrium.test_projects -v

The Projects card (atrium/ROADMAP.md "Projects section", Chuen 18 Nov 2026): one row per project
in atrium/config.json "live" -> "board" -> "roadmaps" -> "projects". Each row reads a ROADMAP.md
checklist (board.read_roadmap, the reading the tree's Roblox branch uses) and the repo's newest
commit: the name, a bar with done of total and the percentage, the item being built now, the last
commit and its time; clicked, it opens its up next / blocked / done lists. A missing roadmap, one
with no checklist, a folder that is no repo and a broken entry each say so on their own row.
Temp .review, temp vault, a temp roadmap and a temp git repo, a fixed clock (noon, 15 Jun 2026);
no real project is read."""
import datetime as dt
import html
import json
import os
import subprocess
from pathlib import Path
from unittest import mock

import testing_git
from atrium import board, conf, interact, loop
from atrium.test_board import BOARD, BoardBase, section
from atrium.test_live import SHIPPED, w

READ_ROADMAP = board.read_roadmap  # the real one: BoardBase swaps it for an empty reading
ROADS = BOARD["roadmaps"]
WORDS = ROADS["words"]
HERE = Path(__file__).resolve().parent
PAGE = HERE / SHIPPED["live"]["page_dir"]
ROADMAP = "\n".join([
    "# Demo roadmap", "",
    "- [x] Alpha: the first thing (commit abc1234)",
    "- [x] Beta - the second thing (commit def5678)",
    "- [!] Gamma (Chuen, 18 Nov) - needs a decision",
    "- [ ] Delta: being built",
    "- [ ] Epsilon: later",
    "- [ ] Zeta: later still", ""])


def text(s: str) -> str:
    return html.unescape(s)


class Base(BoardBase):
    def setUp(self):
        testing_git.hermetic_git(self)  # first: no inherited GIT_* reaches a real repo
        super().setUp()
        p = mock.patch.object(board, "read_roadmap", READ_ROADMAP)
        p.start()
        self.addCleanup(p.stop)
        w(self.review, "state.json", json.dumps({"tasks": {}, "days": {}, "lanes": {}}))
        self.repo = self.tmp / "demo"
        self.road = w(self.repo, "ROADMAP.md", ROADMAP)

    def projects(self, *entries, **over):
        def change(live):
            live["board"]["roadmaps"].update(projects=list(entries), **over)
        self.edit(change)

    def demo(self, **over):
        return dict({"key": "demo", "name": "Demo project", "roadmap": str(self.road), "repo": str(self.repo),
                     "colour": "#123456"}, **over)

    def git(self, *args, when="2026-06-14T09:30:00"):
        env = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=env)

    def commit(self, subject, when="2026-06-14T09:30:00"):
        if not (self.repo / ".git").exists():
            self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", subject, when=when)

    def card(self) -> str:
        return section(self.page(), "roadmaps")


class RowTest(Base):
    def test_a_row_has_the_name_the_bar_the_item_being_built_and_the_last_commit(self):
        self.commit("Add the widget & its test")
        self.projects(self.demo())
        card = self.card()
        self.assertIn(f'<h3>{html.escape(BOARD["headings"]["roadmaps"])}</h3>', card)
        self.assertIn('<b class="pn">Demo project</b>', card)
        self.assertIn('style="--c:#123456"', card)
        self.assertIn('<i style="width:33%"></i>', card)  # 2 of 6
        self.assertIn(WORDS["progress"].format(done=2, total=6, pct=33), text(card))
        # no loop is joined to it: the first open item is up next, never "being built"
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Delta</span>', card)
        self.assertNotIn(WORDS["now"], card)
        self.assertNotIn(f'<span class="k">{WORDS["loop"]}</span>', card)
        self.assertIn(f'<span class="why bad">{WORDS["blocked"].format(n=1)}</span>', card)
        self.assertIn(f'<span class="k">{WORDS["commit"]}</span><span class="x">Add the widget &amp; its test</span>'
                      f'<span class="why ">14 Jun 09:30</span>', card)

    def test_a_commit_made_today_shows_its_time_only(self):
        self.commit("Morning work", when="2026-06-15T08:05:00")
        self.projects(self.demo())
        self.assertIn('<span class="why ">08:05</span>', self.card())

    def test_the_row_opens_to_up_next_blocked_and_done_newest_first(self):
        self.projects(self.demo(repo=""))
        card = self.card()
        self.assertIn('data-open="roadmap:demo"', card)
        more = card[card.index('<div class="more">'):]
        heads = [WORDS["list_head"].format(label=l["label"], n=n)
                 for l, n in zip(ROADS["lists"], (2, 1, 2))]  # todo, blocked, done
        at = [text(more).index(h) for h in heads]
        self.assertEqual(at, sorted(at))
        for title in ("Epsilon", "Zeta", "Gamma", "Alpha", "Beta"):
            self.assertIn(f'<span class="x">{title}</span>', more)
        self.assertNotIn("Delta", more)  # what is being built is on the row itself
        self.assertLess(more.index("Beta"), more.index("Alpha"))  # done: the one ticked last comes first
        self.assertLess(more.index("Epsilon"), more.index("Zeta"))  # up next: the roadmap's order

    def test_a_long_list_is_cut_with_how_many_more(self):
        lists = [dict(l, max=1) for l in ROADS["lists"]]
        self.projects(self.demo(repo=""), lists=lists)
        card = self.card()
        self.assertIn("Epsilon", card)
        self.assertNotIn("Zeta", card)
        self.assertEqual(card.count(html.escape(WORDS["more"].format(n=1))), 2)  # up next and done

    def test_every_item_ticked_is_roadmap_done(self):
        w(self.repo, "ROADMAP.md", "- [x] Alpha\n- [x] Beta\n")
        self.projects(self.demo(repo=""))
        card = self.card()
        self.assertIn('<i style="width:100%"></i>', card)
        self.assertIn(f'<span class="k">{WORDS["all_done"]}</span>', card)
        self.assertNotIn(WORDS["now"], card)

    def test_only_blocked_items_left_is_nothing_open(self):
        w(self.repo, "ROADMAP.md", "- [x] Alpha\n- [!] Beta - needs Chuen\n")
        self.projects(self.demo(repo=""))
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["none_open"]}</span>', card)
        self.assertIn(WORDS["blocked"].format(n=1), card)
        self.assertNotIn(WORDS["all_done"], card)

    def test_text_is_escaped_once(self):
        w(self.repo, "ROADMAP.md", "- [ ] Fish & <chips>: now\n")
        self.projects(self.demo(repo="", name="R&D <lab>"))
        card = self.card()
        self.assertIn('<b class="pn">R&amp;D &lt;lab&gt;</b>', card)
        self.assertIn('<span class="x">Fish &amp; &lt;chips&gt;</span>', card)
        self.assertNotIn("&amp;amp;", card)


class EmptyStatesTest(Base):
    def test_no_roadmap_file_says_so_with_its_path(self):
        gone = str(self.tmp / "nowhere" / "ROADMAP.md")
        self.projects(self.demo(roadmap=gone, repo=""))
        card = self.card()
        self.assertIn(html.escape(WORDS["no_roadmap"].format(path=gone)), card)
        self.assertIn('<b class="pn">Demo project</b>', card)
        self.assertNotIn("data-open", card)
        self.assertNotIn('class="bar"', card)  # no bar is invented

    def test_a_roadmap_without_a_checklist_says_so(self):
        w(self.repo, "ROADMAP.md", "# Only a heading\n\nSome words.\n")
        self.projects(self.demo(repo=""))
        self.assertIn(html.escape(WORDS["no_items"].format(path=str(self.road))), self.card())

    def test_an_unreadable_roadmap_says_why_on_its_own_row(self):
        self.road.write_bytes(b"- [x] Alpha\n- [ ] Beta \xff\n")
        other = self.tmp / "other" / "ROADMAP.md"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes("﻿- [ ] First line item: kept\r\n- [x] Done one\r\n".encode("utf-8"))
        self.projects(self.demo(repo=""), {"key": "other", "name": "Second project", "roadmap": str(other)})
        card = text(self.card())
        why = WORDS["why_bytes"].format(encoding=ROADS["parse"]["encoding"], at=23)
        self.assertIn(WORDS["unreadable"].format(path=str(self.road), why=why), card)
        self.assertIn("Second project", card)  # the BOM'd, CRLF one beside it reads in full
        self.assertIn(WORDS["progress"].format(done=1, total=2, pct=50), card)
        self.assertIn("First line item", card)

    def test_a_folder_that_is_no_repo_has_no_commit_to_show(self):
        self.projects(self.demo())  # self.repo was never `git init`ed
        card = self.card()
        self.assertIn(html.escape(WORDS["no_commit"].format(repo=str(self.repo))), card)
        self.assertIn(WORDS["progress"].format(done=2, total=6, pct=33), text(card))  # the roadmap is still shown

    def test_no_repo_in_the_entry_means_no_commit_line(self):
        self.projects(self.demo(repo=""))
        self.assertNotIn(WORDS["commit"], self.card())

    def test_no_projects_listed_says_so(self):
        self.projects()
        self.assertIn(f'<div class="none">{html.escape(WORDS["none"])}</div>', self.card())

    def test_one_broken_entry_costs_its_own_row_only(self):
        self.projects({"key": "bad", "name": "Broken one"}, self.demo(repo=""))  # no roadmap path at all
        card = self.card()
        self.assertIn('<b class="pn">Broken one</b>', card)
        self.assertIn(html.escape(BOARD["words"]["cant_build"].format(why="KeyError")), card)
        self.assertIn(WORDS["progress"].format(done=2, total=6, pct=33), text(card))


class ConfigTest(Base):
    def test_projects_are_rows_in_the_config_order(self):
        other = w(self.tmp / "other", "ROADMAP.md", "- [x] One\n- [ ] Two\n")
        self.projects(self.demo(repo=""), {"key": "other", "name": "Second project", "roadmap": str(other)})
        card = self.card()
        self.assertEqual(card.count('<div class="proj"'), 2)
        self.assertLess(card.index("Demo project"), card.index("Second project"))
        self.assertIn('data-open="roadmap:other"', card)
        default = BOARD["theme"]["light"].get(ROADS["colour"]) and f'--c:var(--{ROADS["colour"]})'
        self.assertIn(default, card)  # no colour of its own: the card's default

    def test_a_relative_path_is_under_this_checkout_and_a_home_path_is_expanded(self):
        self.assertEqual(board._path("atrium/ROADMAP.md"), self.snap.REPO / "atrium" / "ROADMAP.md")
        self.assertEqual(board._path("~/x/ROADMAP.md"), Path.home() / "x" / "ROADMAP.md")

    def test_the_shipped_config_starts_with_steal_a_specimen(self):
        first = ROADS["projects"][0]
        self.assertIn("steal-a-specimen", first["roadmap"])
        self.assertIn("steal-a-specimen", first["repo"])
        for p in ROADS["projects"]:
            self.assertTrue({"name", "roadmap"} <= set(p), p)
        self.assertIn("roadmaps", [c["id"] for c in BOARD["cards"]])
        self.assertTrue(BOARD["headings"]["roadmaps"])
        self.assertNotEqual(BOARD["headings"]["roadmaps"], BOARD["headings"]["projects"])  # two cards, two names

    def test_the_trees_roblox_branch_is_kept(self):
        groups = [g for g in BOARD["tree"]["groups"] if g["source"] == "roadmap"]
        self.assertTrue(any("steal-a-specimen" in g["path"] for g in groups))
        for k, v in ROADS["parse"].items():  # one reading of a checklist line for the tree and the card
            self.assertEqual({**ROADS["parse"], **groups[0]}[k], v, k)  # a key it leaves out is parse's

    def test_the_defaults_file_carries_the_same_settings(self):
        d = json.loads(conf.DEFAULT.with_name("config_defaults.json").read_text(encoding="utf-8"))["live"]["board"]["roadmaps"]
        self.assertEqual(d["projects"], [])
        for k, v in ROADS.items():
            if k != "projects" and not k.startswith("_"):
                self.assertEqual(d[k], v, k)

    def test_a_config_older_than_the_card_still_serves(self):
        def drop(live):
            live["board"]["roadmaps"] = {"projects": [self.demo(repo="")]}
        self.edit(drop)
        self.assertIn(WORDS["progress"].format(done=2, total=6, pct=33), text(self.card()))
        self.edit(lambda live: live["board"].pop("roadmaps"))
        self.assertIn(html.escape(WORDS["none"]), self.card())

    def test_the_page_opens_a_row_by_the_configs_selector(self):
        rows = BOARD["interactive"]["expand"]["rows"]
        self.assertEqual(interact.page_cfg()["expand_rows"], rows)
        self.assertEqual(rows, "[data-open]")  # what board.project_row puts on a row with lists
        js = (PAGE / "app.js").read_text(encoding="utf-8")
        self.assertIn("ix.expand_rows", js)
        self.assertIn("dataset.open", js)
        css = (PAGE / "style.css").read_text(encoding="utf-8")
        self.assertIn(".proj.open .more", css)


class CommitCacheTest(Base):
    def test_git_is_asked_once_until_the_head_moves(self):
        self.commit("First commit")
        self.projects(self.demo())
        real = board._git_commit
        with mock.patch.object(board, "_git_commit", side_effect=real) as asked:
            self.assertIn("First commit", self.card())
            self.assertIn("First commit", self.card())
            self.assertEqual(asked.call_count, 1)
            self.commit("Second commit", when="2026-06-14T10:00:00")
            card = self.card()
            self.assertEqual(asked.call_count, 2)
        self.assertIn("Second commit", card)
        self.assertNotIn("First commit", card)
        self.assertEqual(len([k for k in board._cache if k.startswith("commit:")]), 1)  # the old answer is dropped

    def test_git_missing_or_slow_is_no_commit_never_an_error(self):
        self.commit("First commit")
        self.projects(self.demo())
        for exc in (FileNotFoundError("git"), subprocess.TimeoutExpired("git", 1)):
            board._cache.clear()
            with mock.patch.object(board.subprocess, "run", side_effect=exc):
                self.assertIn(html.escape(WORDS["no_commit"].format(repo=str(self.repo))), self.card())

    def test_git_runs_without_inherited_git_vars_and_only_reads(self):
        self.commit("First commit")
        self.projects(self.demo())
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.tmp / "elsewhere")}), \
                mock.patch.object(board.subprocess, "run", wraps=subprocess.run) as run:
            self.assertIn("First commit", self.card())  # this repo's commit, not GIT_DIR's
        calls = [c for c in run.call_args_list if c.args[0][0] == "git"]
        self.assertEqual(len(calls), 2)  # the last commit and the working tree (WorkTest)
        for call in calls:
            self.assertNotIn("GIT_DIR", call.kwargs["env"])
            self.assertEqual(call.kwargs["env"]["GIT_OPTIONAL_LOCKS"], "0")
        self.assertIn("log", calls[0].args[0])
        self.assertIn("status", calls[1].args[0])

    def test_output_that_is_not_a_time_and_a_subject_is_no_commit(self):
        g = ROADS["git"]
        for out in ("", "no separator here", f"not-a-number{g['sep']}Subject"):
            done = subprocess.CompletedProcess([], 0, stdout=out, stderr="")
            with mock.patch.object(board.subprocess, "run", return_value=done):
                self.assertIsNone(board._git_commit(self.repo, g), out)


WORK = ROADS["work"]
WW = WORK["words"]


class WorkTest(Base):
    """'Show work awaiting review': each project with a repo says what
    its working tree holds (staged / unstaged / untracked, the branch, the upstream) and, opened,
    which files. Temporary repos only; git's own answers, except where a slow or missing git is made up."""
    # The real git's timeout in these tests. The shipped timeout_s is for a responsive page; on
    # the full suite, eight modules at a time, git status has taken longer than that (master-health
    # 21 Dec 2026: "no answer in 5 s"), which reads as a wrong answer, not a slow one. The timeout
    # path itself is test_a_slow_repo_costs_its_own_line_only, with the shipped value.
    PATIENT_GIT_S = 120

    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "main")
        self.commit("First commit")

    def projects(self, *entries, **over):
        over.setdefault("work", dict(WORK, timeout_s=self.PATIENT_GIT_S))
        super().projects(*entries, **over)

    def line(self, card=None) -> str:
        card = card if card is not None else self.card()
        at = card.index(f'<span class="k">{WW["label"]}</span>')
        return card[at:card.index("</div>", at)]

    def said(self, card=None) -> str:
        return text(self.line(card))

    def test_a_clean_tree_says_clean_on_its_branch_with_no_upstream(self):
        self.projects(self.demo())
        line = self.said()
        self.assertIn(WW["join"].join([WW["branch"].format(branch="main"), WW["clean"]]), line)
        self.assertIn(WW["no_upstream"], line)  # said, never left out
        self.assertNotIn(":changes", self.card())  # no files to open

    def test_dirty_staged_and_untracked_are_counted_apart(self):
        w(self.repo, "a.txt", "one\n")
        w(self.repo, "b.txt", "two\n")
        self.git("add", "a.txt", "b.txt")
        self.commit("Add two files")
        w(self.repo, "a.txt", "one changed\n")  # unstaged
        w(self.repo, "c.txt", "new\n")
        self.git("add", "c.txt")  # staged (added)
        w(self.repo, "b.txt", "two staged\n")
        self.git("add", "b.txt")
        w(self.repo, "b.txt", "two staged then changed\n")  # staged and unstaged both
        w(self.repo / "sub dir", "new file.txt", "x\n")  # untracked, in a folder with a space
        self.projects(self.demo())
        card = self.card()
        line = self.said(card)
        for part in (WW["staged"].format(n=2), WW["unstaged"].format(n=2), WW["untracked"].format(n=1)):
            self.assertIn(part, line)
        self.assertIn(f'class="why {WORK["class"]["dirty"]}"', self.line(card))
        more = text(card[card.index('<div class="more">'):])
        self.assertIn(WW["list_head"].format(n=4), more)
        self.assertIn("sub dir/new file.txt", more)
        codes = WORK["codes"]
        both = WW["file_join"].join([WW["file_staged"].format(what=codes["M"]), WW["file_unstaged"].format(what=codes["M"])])
        self.assertIn(both + '</span><span class="x">b.txt', more)
        self.assertIn(WW["file_staged"].format(what=codes["A"]), more)
        self.assertIn(WW["file_untracked"], more)
        self.assertIn('data-open="roadmap:demo"', card)

    def test_a_detached_head_says_so_and_has_no_upstream(self):
        self.git("checkout", "-q", "--detach")
        self.projects(self.demo())
        line = self.said()
        self.assertIn(WW["detached"].format(oid=""), line)
        self.assertIn(WW["no_upstream_detached"], line)
        self.assertNotIn(WW["branch"].format(branch="main"), line)

    def test_ahead_behind_and_diverged_from_the_upstream(self):
        self.git("branch", "base")
        self.git("branch", "-q", "--set-upstream-to=base")
        self.projects(self.demo())
        self.assertIn(WW["even"].format(upstream="base"), self.said())
        self.commit("Mine", when="2026-06-14T10:00:00")
        board._cache.clear()
        self.assertIn(WW["ahead"].format(n=1, upstream="base"), self.said())
        self.git("checkout", "-q", "base")
        self.commit("Theirs 1", when="2026-06-14T10:01:00")
        self.commit("Theirs 2", when="2026-06-14T10:02:00")
        self.git("checkout", "-q", "main")
        board._cache.clear()
        line = self.line()
        self.assertIn(WW["diverged"].format(ahead=1, behind=2, upstream="base"), text(line))
        self.assertIn(f'class="why {WORK["class"]["diverged"]}"', line)

    def test_an_upstream_git_cannot_find_is_said_not_guessed(self):
        self.git("config", "branch.main.remote", ".")
        self.git("config", "branch.main.merge", "refs/heads/gone")
        self.projects(self.demo())
        line = self.said()
        self.assertIn(WW["upstream_gone"].format(upstream="gone"), line)
        for k in ("even", "ahead", "behind"):
            self.assertNotIn(WW[k].format(n=0, upstream="gone"), line)

    def test_a_repo_with_no_commit_yet(self):
        fresh = self.tmp / "fresh"
        fresh.mkdir()
        subprocess.run(["git", "-C", str(fresh), "init", "-q", "-b", "trunk"], check=True, capture_output=True)
        w(fresh, "x.txt", "x\n")
        self.projects(self.demo(repo=str(fresh)))
        line = self.said()
        self.assertIn(WW["initial"].format(branch="trunk"), line)
        self.assertIn(WW["untracked"].format(n=1), line)

    def test_a_missing_folder_or_no_repo_says_why_on_its_row(self):
        gone = str(self.tmp / "nowhere")
        self.projects(self.demo(repo=gone))
        card = self.card()
        self.assertIn(WW["unavailable"].format(repo=gone), self.said(card))
        self.assertIn(f'<span class="why {WORK["class"]["unavailable"]}">{WW["why_missing"]}</span>', self.line(card))
        plain = self.tmp / "plain"
        plain.mkdir()
        board._cache.clear()
        self.projects(self.demo(repo=str(plain)))
        line = self.said()
        self.assertIn(WW["unavailable"].format(repo=str(plain)), line)
        self.assertIn("rc 128", line)

    def test_a_slow_repo_costs_its_own_line_only(self):
        slow = self.tmp / "slow"
        slow.mkdir()
        subprocess.run(["git", "-C", str(slow), "init", "-q", "-b", "main"], check=True, capture_output=True)
        other = w(self.tmp / "other", "ROADMAP.md", "- [ ] One\n")
        real = subprocess.run

        def run(argv, *a, **k):
            if "status" in argv and str(slow) in argv:
                self.assertEqual(k["timeout"], WORK["timeout_s"])
                raise subprocess.TimeoutExpired(argv, k["timeout"])
            return real(argv, *a, **k)
        self.projects({"key": "slow", "name": "Slow one", "roadmap": str(other), "repo": str(slow)}, self.demo(),
                      work=WORK)
        with mock.patch.object(board.subprocess, "run", side_effect=run):
            card = self.card()
        slow_row, demo_row = card.split('<div class="proj"')[1:3]
        self.assertIn(WW["why_timeout"].format(s=WORK["timeout_s"]), text(slow_row))
        self.assertIn(WW["clean"], text(demo_row))
        self.assertIn("First commit", demo_row)
        with mock.patch.object(board.subprocess, "run", side_effect=FileNotFoundError("git")):
            board._cache.clear()
            self.assertIn(WW["why_no_git"].format(why="FileNotFoundError"), text(self.card()))

    def test_work_paths_count_only_their_part_of_the_repo(self):
        w(self.repo / "mine", "a.txt", "x\n")
        w(self.repo / "theirs", "b.txt", "y\n")
        self.projects(self.demo(work_paths=["mine"]))
        card = self.card()
        line = self.said(card)
        self.assertIn(WW["untracked"].format(n=1), line)
        self.assertIn(WW["scope"].format(paths="mine"), line)
        self.assertIn("mine/a.txt", card)
        self.assertNotIn("theirs/b.txt", card)

    def test_a_long_file_list_is_cut_with_how_many_more(self):
        for i in range(WORK["max_files"] + 3):
            w(self.repo, f"f{i:02}.txt", "x\n")
        self.projects(self.demo())
        card = self.card()
        self.assertEqual(card.count('<div class="lg"><span class="t">'), WORK["max_files"])
        self.assertIn(html.escape(WORDS["more"].format(n=3)), card)

    def test_reading_never_writes_the_index_and_is_cached_until_it_moves(self):
        w(self.repo, "a.txt", "x\n")
        index = self.repo / ".git" / "index"
        before = index.stat().st_mtime_ns
        self.projects(self.demo())
        real = board._git_status
        with mock.patch.object(board, "_git_status", side_effect=real) as asked:
            self.assertIn(WW["untracked"].format(n=1), self.said())
            self.assertIn(WW["untracked"].format(n=1), self.said())
            self.assertEqual(asked.call_count, 1)
            self.assertEqual(index.stat().st_mtime_ns, before)  # git status refreshed nothing
            self.assertFalse((self.repo / ".git" / "index.lock").exists())
            self.git("add", "a.txt")  # the index moved; past min_s it is read again
            with mock.patch.object(board.time, "monotonic", return_value=board.time.monotonic() + WORK["min_s"] + 1):
                line = self.said()
            self.assertEqual(asked.call_count, 2)
        self.assertIn(WW["staged"].format(n=1), line)

    def test_an_index_change_inside_min_s_reaches_the_open_page_once_it_is_owed(self):
        """The index moves inside min_s, so the build that sees the new fingerprint gets the old
        status; the Hub must build again once min_s has passed, not wait
        for refresh_s. A controlled clock, the real Hub, the real git."""
        w(self.repo, "a.txt", "x\n")
        self.projects(self.demo())
        refresh = self.live._c()["refresh_s"]
        self.assertGreater(refresh, WORK["min_s"] + 2)  # else the clock alone would hide the bug
        clock = [1000.0]
        real = board._git_status

        def said(d) -> str:
            card = next(c for c in d["board"]["cards"] if c["key"] == "roadmaps")["html"]
            return self.said(card)
        with mock.patch("time.monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(board, "_git_status", side_effect=real) as asked:
            hub = self.live.Hub()
            v1, d1 = hub.get()
            self.assertIn(WW["untracked"].format(n=1), said(d1))
            self.assertIsNone(board.work_due())
            self.git("add", "a.txt")  # the index moves 1s after the read: inside min_s
            clock[0] += 1
            v2, d2 = hub.get()
            self.assertEqual(asked.call_count, 1)  # deferred: the old answer under the new fingerprint
            self.assertNotIn(WW["staged"].format(n=1), said(d2))
            self.assertEqual(board.work_due(), 1000.0 + WORK["min_s"])
            clock[0] = 1000.0 + WORK["min_s"] - 0.5  # not owed yet: nothing is asked
            self.assertEqual(hub.get()[0], v2)
            self.assertEqual(asked.call_count, 1)
            clock[0] = 1000.0 + WORK["min_s"]  # owed: built and read again, long before refresh_s
            v3, d3 = hub.get()
            self.assertEqual(asked.call_count, 2)
            self.assertGreater(v3, v2)
            self.assertIn(WW["staged"].format(n=1), said(d3))
            self.assertIsNone(board.work_due())
            clock[0] += 1  # settled: no build on every poll after it
            built = hub.built
            self.assertEqual(hub.get()[0], v3)
            self.assertEqual((hub.built, asked.call_count), (built, 2))

    def test_a_deferred_read_for_a_project_no_longer_shown_is_not_owed_forever(self):
        w(self.repo, "a.txt", "x\n")
        self.projects(self.demo())
        clock = [1000.0]
        with mock.patch("time.monotonic", side_effect=lambda: clock[0]):
            hub = self.live.Hub()
            hub.get()
            self.git("add", "a.txt")
            clock[0] += 1
            hub.get()
            self.assertIsNotNone(board.work_due())
            self.projects(self.demo(repo=""))  # the repo leaves the card before its read is owed
            clock[0] = 1000.0 + WORK["min_s"]
            hub.get()
            self.assertIsNone(board.work_due())
            built = hub.built
            clock[0] += 1
            hub.get()
            self.assertEqual(hub.built, built)

    def test_off_or_an_older_config_without_the_block(self):
        self.projects(self.demo(), work=dict(WORK, on=False))
        with mock.patch.object(board.subprocess, "run", wraps=subprocess.run) as run:
            card = self.card()
        self.assertNotIn(WW["label"], card)
        self.assertFalse([c for c in run.call_args_list if "status" in c.args[0]])
        self.assertNotIn(self.repo / WORK["watch"][0], board.project_files())

        def drop(live):
            live["board"]["roadmaps"].pop("work")
        self.edit(drop)
        self.assertIn(WW["clean"], self.said())  # the defaults file serves

    def test_a_broken_work_block_costs_its_line_not_the_row(self):
        self.projects(self.demo(), work={"on": True, "argv": None})  # the rest from the defaults file
        card = text(self.card())
        self.assertIn("First commit", card)
        self.assertIn(WORDS["cant_work"].format(why="TypeError"), card)
        self.assertIn(WORDS["progress"].format(done=2, total=6, pct=33), card)

    def test_the_parser_reads_renames_conflicts_and_odd_headers(self):
        out = "\0".join(["# branch.oid abc", "# branch.head feature", "# branch.upstream origin/feature",
                         "# branch.ab +0 -3", "2 R. N... 100644 100644 100644 h1 h2 R100 new name.txt", "old name.txt",
                         "u UU N... 100644 100644 100644 100644 h1 h2 h3 both.txt", "? a b.txt", "! ignored.txt", ""])
        got = board.parse_status(out)
        self.assertEqual((got["branch"], got["upstream"], got["ahead"], got["behind"]), ("feature", "origin/feature", 0, 3))
        self.assertEqual([(f["path"], f["kind"], f["staged"], f["unstaged"]) for f in got["files"]],
                         [("new name.txt", "change", "R", ""), ("both.txt", "conflict", "U", "U"),
                          ("a b.txt", "untracked", "", "")])

    def test_the_shipped_projects_and_folds(self):
        atrium = next(p for p in ROADS["projects"] if p["key"] == "atrium")
        self.assertEqual(atrium["work_paths"], ["atrium"])  # this checkout holds more than the hub
        self.assertIn("changes", BOARD["compact"]["folds"]["lists"])


LOOP = BOARD["loop"]
STARTED ="2026-06-15 11:00:00 loop started; waiting for nothing"
BORN = dt.datetime(2026, 6, 15, 10, 59, 59)


def loop_proc(repo):
    """A process as loop.processes() lists it: the loop's script run for repo."""
    return {"pid": 4242, "name": "python.exe", "cwd": "C:/elsewhere", "created": BORN,
            "argv": ["C:/py/python.exe", "-u", "tools/fable_loop.py", "--repo", str(repo)]}


class ActivityTest(Base):
    """'Report actual roadmap activity': an item reads as being built only
    while the project's loop runs a session on it; the process list is always a made-up one."""
    def setUp(self):
        super().setUp()
        self.procs = [loop_proc(self.repo)]
        p = mock.patch.object(loop, "processes", side_effect=lambda *a, **k: self.procs)
        p.start()
        self.addCleanup(p.stop)
        loop._PENDING.clear()
        self.addCleanup(loop._PENDING.clear)

        def change(live):
            live["board"]["loop"]["projects"] = [{"key": "demo-loop", "name": "Demo loop", "repo": str(self.repo)}]
            live["board"]["roadmaps"]["projects"] = [self.demo(repo="", loop="demo-loop")]
        self.edit(change)

    def log(self, *lines):
        w(self.repo / LOOP["dir"], LOOP["log_file"], "\n".join([STARTED, *lines]) + "\n")

    def loop_line(self, card) -> str:
        at = card.index(f'<span class="k">{WORDS["loop"]}</span>')
        return text(card[at:card.index("</div>", at)])

    def test_a_running_session_on_the_first_open_item_is_building_now(self):
        self.log("2026-06-15 11:40:00 session 3 (opus): Delta: being built")  # the line as fable_loop writes it
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["now"]}</span><span class="x">Delta</span>', card)
        self.assertNotIn(f'<span class="k">{WORDS["loop"]}</span>', card)

    def test_a_session_on_a_different_item_is_that_item(self):
        self.log("2026-06-15 11:40:00 session 3: Epsilon: later")
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["now"]}</span><span class="x">Epsilon</span>', card)
        more = card[card.index('<div class="more">'):]
        self.assertIn('<span class="x">Delta</span>', more)  # still up next, in the opened list
        self.assertNotIn('<span class="x">Epsilon</span>', more)

    def test_a_stopped_loop_is_up_next_with_its_state(self):
        self.procs = []
        self.log("2026-06-15 11:40:00 session 3: Delta: being built", "2026-06-15 11:50:00 STOP file found; stopping")
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Delta</span>', card)
        self.assertNotIn(WORDS["now"], card)
        self.assertIn(LOOP["words"]["state"]["stopped"], self.loop_line(card))

    def test_a_sleeping_loop_is_up_next_with_when_it_wakes(self):
        self.log("2026-06-15 11:40:00 session 3: Delta: being built",
                 "2026-06-15 11:40:05 usage limit reached (rc=1); sleeping 60 min until the reset, then carrying on")
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Delta</span>', card)
        self.assertIn(LOOP["words"]["state"]["sleeping"].format(time="12:40"), self.loop_line(card))

    def test_between_sessions_is_up_next(self):
        self.log("2026-06-15 11:40:00 session 3: Delta: being built", "2026-06-15 11:59:00 session 3 ended rc=0; item done",
                 "2026-06-15 11:59:30 usage limit reached on fable (rc=1); carrying on with opus")
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Delta</span>', card)
        self.assertIn(WORDS["act_between"], self.loop_line(card))

    def test_an_absent_loop_claims_nothing(self):
        for key in ("", "no-such-loop"):
            self.edit(lambda live: live["board"]["roadmaps"]["projects"][0].update(loop=key))
            self.log("2026-06-15 11:40:00 session 3: Epsilon: later")
            card = self.card()
            self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Delta</span>', card, key)
            self.assertNotIn(f'<span class="k">{WORDS["loop"]}</span>', card)

    def test_an_unchecked_process_or_an_unknown_item_is_said_so(self):
        self.procs = None  # no process list: the log's session is not taken at its word
        self.log("2026-06-15 11:40:00 session 3: Delta: being built")
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Delta</span>', card)
        self.assertIn(WORDS["act_unverified"], self.loop_line(card))
        self.assertIn(f'class="why {ROADS["activity_class"]["unknown"]}"', card)
        self.procs = [loop_proc(self.repo)]
        self.log("2026-06-15 11:40:00 session 3: Omega: not on this roadmap")
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Delta</span>', card)
        self.assertIn(WORDS["act_unknown_item"], self.loop_line(card))

    def test_an_item_the_session_already_ticked_is_finishing(self):
        w(self.repo, "ROADMAP.md", ROADMAP.replace("- [ ] Delta", "- [x] Delta"))
        self.log("2026-06-15 11:40:00 session 3: Delta: being built")
        card = self.card()
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Epsilon</span>', card)
        self.assertIn(WORDS["act_finishing"], self.loop_line(card))

    def test_matching_needs_one_item_and_enough_characters(self):
        items = [{"text": "Delta: being built"}, {"text": "Delta: being built twice"}, {"text": "Eps"}]
        n = ROADS["min_match_chars"]
        self.assertIsNone(board.match_item("Delta: being", items, n))  # two items start so
        self.assertEqual(board.match_item("Delta: being built tw", items, n), 1)
        self.assertEqual(board.match_item("Eps", items, n), 2)  # short, but the whole text
        self.assertIsNone(board.match_item("E", items, n))
        self.assertIsNone(board.match_item("", items, n))

    def test_the_shipped_projects_name_their_loops(self):
        keys = {p["key"] for p in LOOP["projects"]}
        for p in ROADS["projects"]:
            self.assertIn(p.get("loop"), keys, p["name"])
        self.assertIn(next(g for g in BOARD["tree"]["groups"] if g["source"] == "roadmap")["loop"], keys)


class WatchTest(Base):
    def test_a_broken_project_entry_does_not_stop_the_others_being_watched(self):
        self.commit("First commit")
        self.projects("not an object", self.demo())
        self.assertEqual(board.project_files()[:2], [self.road, self.repo / ROADS["git"]["head_file"]])

    def test_a_ticked_item_or_a_new_commit_changes_the_fingerprint(self):
        self.commit("First commit")
        self.projects(self.demo())
        self.assertEqual(board.project_files(), [self.road, self.repo / ROADS["git"]["head_file"],
                                                 *(self.repo / f for f in ROADS["work"]["watch"])])
        before = self.live.fingerprint()
        self.assertEqual(self.live.fingerprint(), before)
        w(self.repo, "ROADMAP.md", ROADMAP.replace("- [ ] Delta", "- [x] Delta"))
        ticked = self.live.fingerprint()
        self.assertNotEqual(ticked, before)
        self.commit("Second commit", when="2026-06-14T10:00:00")
        self.assertNotEqual(self.live.fingerprint(), ticked)

    def test_the_open_page_gets_the_ticked_item(self):
        self.projects(self.demo(repo=""))
        hub = self.live.Hub()
        v1, d1 = hub.get()
        w(self.repo, "ROADMAP.md", ROADMAP.replace("- [ ] Delta", "- [x] Delta"))
        v2, d2 = hub.get()
        self.assertGreater(v2, v1)
        card = next(c for c in d2["board"]["cards"] if c["key"] == "roadmaps")["html"]
        self.assertIn(WORDS["progress"].format(done=3, total=6, pct=50), text(card))
        self.assertIn(f'<span class="k">{WORDS["next"]}</span><span class="x">Epsilon</span>', card)

    def test_a_bad_projects_entry_does_not_stop_the_fingerprint(self):
        self.projects("not an object")
        self.live.fingerprint()  # no raise
        self.assertIn('class="none cant"', self.card())


if __name__ == "__main__":
    import unittest
    unittest.main()
