"""python -m unittest atrium.test_autopilot_grill -v

The autopilot's sessions source (atrium/autopilot_sessions.py), spec grilling
(atrium/autopilot_spec.py, through atrium/autopilot.py refill) and the morning summary
(atrium/digest.py morning). A temp vault, a temp .review and fakes for the classifier, the
planner and task creation: no model, no network, never the real vault or queue."""
import copy
import datetime as dt
import importlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atrium import autopilot as AP
from atrium import autopilot_sessions as AS
from atrium import autopilot_spec as SP
from atrium.test_atrium_config import full_config

ROOT = Path(__file__).resolve().parent.parent
AT = dt.datetime(2026, 12, 16, 9, 0)
ASK = "Add a dark mode toggle to the Atrium hub page"


def shipped() -> dict:
    text = (ROOT / "orchestra" / "config.json").read_text(encoding="utf-8")
    return {k: v for k, v in json.loads(text).items() if not k.startswith("_")}


def w(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def session(vault: Path, day: str, name: str, *asks: str, heading="Asked") -> Path:
    body = "".join(f"- {a}\n" for a in asks)
    return w(vault, f"Calendar/Sessions/{day[:7]}/{day} {name}.md",
             f"---\nname: s\ntype: session\n---\n\n# {name}\n\n## {heading}\n{body}\n## Last answers\n- ok\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="grill-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault, self.repo = self.tmp / "vault", self.tmp / "repo"
        self.review = self.repo / ".review"
        self.review.mkdir(parents=True)
        self.vault.mkdir()
        self.cfg = shipped()


# ---------------------------------------------------------------- the sessions source

class SessionsSourceTest(Base):
    def test_only_frontmatter_can_override_the_filename_date(self):
        path = Path("2026-12-10 session.md")
        body = "---\ntype: session\n---\n\ndate: 2020-01-01\n"
        self.assertEqual(AS.note_date(path, body), dt.date(2026, 12, 10))
        header = "\ufeff---\nname: " + "a" * 2100 + "\ndate: '2026-12-12'\n---\n"
        self.assertEqual(AS.note_date(path, header), dt.date(2026, 12, 12))

    def ideas(self):
        return AS.from_sessions(self.vault, self.review, self.cfg, AT)

    def test_repeated_unfinished_ask_is_one_idea_with_its_source_links(self):
        a = session(self.vault, "2026-12-10", "claude hub a", ASK, "Explain this traceback to me please")
        b = session(self.vault, "2026-12-14", "claude hub b", "Please " + ASK.lower() + " later")
        session(self.vault, "2026-12-15", "codex c", "Something else entirely about exams revision")
        got = self.ideas()
        self.assertEqual(len(got), 1)
        c = got[0]
        self.assertEqual(c.source, "sessions")
        self.assertIn("dark mode toggle", c.text.lower())
        self.assertEqual(c.origin, "[[Calendar/Sessions/2026-12/2026-12-14 claude hub b]]")  # the latest note
        self.assertGreater(c.line, 0)
        self.assertIn("[[Calendar/Sessions/2026-12/2026-12-10 claude hub a]]", c.context)
        self.assertIn("2 session note(s)", c.context)
        self.assertTrue(a.exists() and b.exists())

    def test_the_key_is_the_idea_not_the_note(self):
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        k1 = self.ideas()[0].key
        session(self.vault, "2026-12-15", "c", ASK)
        self.assertEqual(self.ideas()[0].key, k1)

    def test_asked_once_is_not_an_idea(self):
        session(self.vault, "2026-12-10", "a", ASK)
        self.assertEqual(self.ideas(), [])

    def test_chat_notes_count_and_their_escapes_are_undone(self):
        session(self.vault, "2026-12-10", "a", ASK)
        w(self.vault, "Calendar/Chats/2026-12/2026-12-12 codex x.md",
          "---\ntype: chat\ndate: 2026-12-12\n---\n\n# x\n\n## What was asked\n\n- Add a dark mode toggle to the Atrium hub page \\(soon\\)\n")
        got = self.ideas()
        self.assertEqual(len(got), 1)
        self.assertIn("Calendar/Chats/2026-12/2026-12-12 codex x", got[0].context)

    def test_done_or_struck_item_is_not_reproposed(self):
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        session(self.vault, "2026-12-15", "c", f"~~{ASK}~~ done")
        self.assertEqual(self.ideas(), [])

    def test_done_in_a_vault_note_is_not_reproposed(self):
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        w(self.vault, "hot.md", f"# Hot\n\n## Active right now\n- [x] {ASK}\n")
        self.assertEqual(self.ideas(), [])

    def test_dedupe_across_queue_parked_and_archive(self):
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        self.assertEqual(len(self.ideas()), 1)
        for rel in ("queue/2026-12-15T1000-x.md", "parked/2026-12-15T1000-x.md", "archive/2026-12-01/2026-12-01T1000-x.md"):
            p = w(self.review, rel, f"# {ASK}\nQueue: auto\n")
            self.assertEqual(self.ideas(), [], rel)
            p.unlink()
        w(self.review, "archive/2026-12-01/2026-12-01T1000-x.report.md", f"# {ASK}\n")  # a report is not a task
        self.assertEqual(len(self.ideas()), 1)

    def test_an_idea_the_ledger_decided_is_not_reproposed(self):
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        AP.save_ledger(self.review, {"entries": [{"at": "2026-12-15T10:00:00", "key": "x", "status": "dropped",
                                                  "text": ASK}]}, AT, 14)
        self.assertEqual(self.ideas(), [])

    def test_machine_preambles_and_old_notes_are_not_asks(self):
        pre = "You are running one Orchestra task, unattended, in your own git worktree of Denisse."
        session(self.vault, "2026-12-10", "a", pre)
        session(self.vault, "2026-12-14", "b", pre)
        session(self.vault, "2026-10-01", "old1", ASK)
        session(self.vault, "2026-10-02", "old2", ASK)
        self.assertEqual(self.ideas(), [])

    def test_orchestra_worktree_session_notes_are_skipped(self):
        session(self.vault, "2026-12-10", "2026-12-10T0100-some-task 1a2b", ASK)
        session(self.vault, "2026-12-14", "2026-12-14T0100-other-task 3c4d", ASK)
        self.assertEqual(self.ideas(), [])

    def test_ranked_by_recurrence_then_recency(self):
        other = "Make the tray icon show when Ollama is down"
        for d in ("2026-12-03", "2026-12-04", "2026-12-05"):
            session(self.vault, d, f"o{d}", other)
        session(self.vault, "2026-12-14", "a", ASK)
        session(self.vault, "2026-12-15", "b", ASK)
        self.assertEqual([c.text for c in self.ideas()], [other, ASK])
        self.cfg["autopilot_sessions"] = {**self.cfg["autopilot_sessions"], "weights": {"count": 0, "notes": 0, "recent": 1}}
        self.assertEqual([c.text for c in self.ideas()], [ASK, other])
        self.cfg["autopilot_sessions"]["min_recurrence"] = 3
        self.assertEqual([c.text for c in self.ideas()], [other])

    def test_candidates_reads_the_source_when_switched_on(self):
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        cfg = {**self.cfg, "autopilot_sources": ["sessions"], "autopilot_sources_off": []}
        self.assertEqual([c.source for c in AP.candidates(cfg=cfg, review=self.review, vault=self.vault, state={}, at=AT)],
                         ["sessions"])
        cfg["autopilot_sources_off"] = ["sessions"]
        self.assertEqual(AP.candidates(cfg=cfg, review=self.review, vault=self.vault, state={}, at=AT), [])


# ---------------------------------------------------------------- spec grilling

class SpecTest(Base):
    def setUp(self):
        super().setUp()
        w(self.vault, "hot.md", "# Hot\n\n## Active right now\n- The hub dark mode should follow the Windows theme setting\n")
        w(self.repo, "atrium/live_page/app.js", "// the page\nconst theme = 'light';  // the dark mode toggle goes here\n")
        self.c = AP.Candidate("hot_active", "hot.md", ASK, line=4)
        self.cls = {"title": "Dark mode toggle", "files": ["atrium/live_page/app.js"]}

    def answer(self, *decisions, done="the page test sees a dark class after the toggle", question=""):
        return {"goal": "A dark mode toggle", "done_when": done, "files": ["atrium/live_page/app.js"],
                "gate": [], "risks": ["the page's colours are hardcoded"], "question": question,
                "decisions": [dict(zip(("question", "answer", "source", "quote"), d)) for d in decisions]}

    def grill(self, answer):
        self.prompts = []

        def ask(prompt, cfg):
            self.prompts.append(prompt)
            return answer
        return SP.grill(self.c, self.cls, self.cfg, vault=self.vault, repo=self.repo, gate=["g"], ask=ask)

    BACKED = ("Follow the OS theme?", "yes", "hot.md", "should follow the Windows theme setting")
    IN_REPO = ("Where is the theme?", "app.js", "atrium/live_page/app.js", "const theme = 'light'")

    def test_backed_decisions_build_and_the_evidence_reaches_the_planner(self):
        spec = self.grill(self.answer(self.BACKED, self.IN_REPO))
        self.assertEqual([d["backed"] for d in spec["decisions"]], [True, True])
        self.assertFalse(spec["waiting"])
        self.assertIn("hot.md:4:", self.prompts[0])
        self.assertIn("const theme", self.prompts[0])
        text = SP.render(spec, self.cfg)
        self.assertIn("Done when: the page test sees a dark class", text)
        self.assertNotIn("(GUESS", text)
        self.assertIn('(from hot.md: "should follow the Windows theme setting")', text)

    def test_an_unbackable_decision_is_marked_guess(self):
        made_up = ("Which shade?", "#111", "hot.md", "use #111 for the background")  # quote not in the note
        no_source = ("Store it where?", "localStorage", "", "")
        spec = self.grill(self.answer(self.BACKED, made_up, no_source))
        self.assertEqual([d["backed"] for d in spec["decisions"]], [True, False, False])
        self.assertEqual(spec["guesses"], 2)
        text = SP.render(spec, self.cfg)
        self.assertIn("Which shade? -> #111 (GUESS: quote not in source)", text)
        self.assertIn("(GUESS: no quote)", text)

    def test_mostly_guessed_goes_to_the_waiting_list_as_one_question(self):
        spec = self.grill(self.answer(("Which shade?", "#111", "", ""), ("Store it where?", "localStorage", "", "")))
        self.assertTrue(spec["waiting"])
        self.assertEqual(SP.waiting_title(spec, self.cfg), "Question for Chuen: Which shade?")
        spec = self.grill(self.answer(self.BACKED, question="Should it be per-device?", done=""))
        self.assertTrue(spec["waiting"])  # no done-when check: not buildable
        self.assertEqual(SP.waiting_title(spec, self.cfg), "Question for Chuen: Should it be per-device?")

    def test_a_note_cited_as_a_wikilink_with_its_heading_backs(self):
        # the vault_ideas context shows a note as [[note#heading]]; the planner cites it the same way
        quote = "should follow the Windows theme setting"
        spec = self.grill(self.answer(("Follow?", "yes", "[[hot#Active right now]]", quote),
                                      ("Follow 2?", "yes", "[[hot#Active right now|the hot note]]", quote),
                                      ("Follow 3?", "yes", "[[hot]]", quote)))
        self.assertEqual([d["backed"] for d in spec["decisions"]], [True, True, True])
        self.assertEqual(SP.resolve("[[../elsewhere#x]]", self.vault, self.repo), None)

    def test_a_classifier_file_that_is_not_text_does_not_stop_the_spec(self):
        self.cls = {"title": "Dark mode toggle", "files": ["atrium/live_page/app.js", None, 3]}
        spec = self.grill(self.answer(self.BACKED))
        self.assertIn("atrium/live_page/app.js", self.prompts[0])
        self.assertFalse(spec["waiting"])

    def test_a_cited_file_outside_the_vault_and_repo_backs_nothing(self):
        outside = w(self.tmp, "elsewhere.md", "should follow the Windows theme setting")
        spec = self.grill(self.answer(("Follow?", "yes", str(outside), "should follow the Windows theme setting"),
                                      ("Follow 2?", "yes", "../elsewhere.md", "should follow the Windows theme setting")))
        self.assertEqual([d["backed"] for d in spec["decisions"]], [False, False])

    def test_thresholds_are_config(self):
        guess = ("Which shade?", "#111", "", "")
        self.assertFalse(self.grill(self.answer(self.BACKED, guess))["waiting"])  # 1 of 2: not mostly
        self.cfg["autopilot_spec"] = {**self.cfg["autopilot_spec"], "max_guess_share": 0.4}
        self.assertTrue(self.grill(self.answer(self.BACKED, guess))["waiting"])


# ---------------------------------------------------------------- refill with the grill

class RefillGrillTest(Base):
    def setUp(self):
        super().setUp()
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        w(self.vault, "hot.md", "# Hot\n\n## Active right now\n- The hub dark mode should follow the Windows theme setting\n")
        self.cfg.update({"autopilot_sources": ["sessions"], "autopilot_sources_off": []})
        self.made, self.logs = [], []

    def create(self, title, *, body, gate, kind, lane, auto, source, review, weight, headers=None):
        p = Path(review) / "queue" / f"2026-12-16T0900-{AP.slug_of(title)}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {title}\nQueue: {'auto' if auto else 'draft'}\n\n{body}\n", encoding="utf-8")
        self.made.append({"title": title, "body": body, "auto": auto})
        return p

    def refill(self, answer):
        return AP.refill(cfg=self.cfg, review=self.review, repo=self.repo, vault=self.vault, state={"tasks": {}},
                         available={"claude": None}, power={"ac": True}, busy={}, files_of=lambda t: set(),
                         log=self.logs.append, at=AT, create=self.create, grill=lambda prompt, cfg: answer,
                         classify=lambda c, cfg: {"actionable": True, "repo_only": True, "bugfix": False,
                                                  "title": "", "files": [], "why": "fake"})

    def test_spec_becomes_the_task_body(self):
        made = self.refill({"goal": "A toggle", "done_when": "a test sees the dark class", "files": [], "gate": [],
                            "risks": [], "question": "",
                            "decisions": [{"question": "Follow the OS?", "answer": "yes", "source": "hot.md",
                                           "quote": "should follow the Windows theme setting"}]})
        self.assertEqual(len(made), 1)
        body = self.made[0]["body"]
        self.assertTrue(body.startswith("Source: autopilot ([[Calendar/Sessions/2026-12/2026-12-14 b]] line "))
        self.assertIn("## Spec", body)
        self.assertIn("Done when: a test sees the dark class", body)
        self.assertIn("[[Calendar/Sessions/2026-12/2026-12-10 a]]", body)
        entry = AP.load_ledger(self.review)["entries"][-1]
        self.assertEqual((entry["status"], entry["spec"], entry["source"]), ("created", "grilled", "sessions"))

    def test_mostly_guess_goes_to_waiting_not_built_and_is_not_asked_twice(self):
        guess = {"goal": "A toggle", "done_when": "a test", "files": [], "gate": [], "risks": [], "question": "",
                 "decisions": [{"question": "Which shade of dark?", "answer": "#111", "source": "", "quote": ""}]}
        made = self.refill(guess)
        self.assertEqual(len(made), 1)
        self.assertEqual(self.made[0]["title"], "Question for Chuen: Which shade of dark?")
        self.assertFalse(self.made[0]["auto"])
        self.assertIn("GUESS", self.made[0]["body"])
        entry = AP.load_ledger(self.review)["entries"][-1]
        self.assertEqual(entry["spec"], "waiting")
        self.assertIn("waiting on Chuen", entry["why"])
        self.assertEqual(self.refill(guess), [])  # the same idea: decided, and its question is queued

    def test_no_planner_answer_is_a_draft(self):
        # once the retries are used up (atrium/test_autopilot_retry.py has the tries before that)
        self.cfg["autopilot_spec"] = {**self.cfg["autopilot_spec"], "max_planner_retries": 1}

        def broken(prompt, cfg):
            raise ValueError("no answer")
        made = AP.refill(cfg=self.cfg, review=self.review, repo=self.repo, vault=self.vault, state={"tasks": {}},
                         available={"claude": None}, power={"ac": True}, busy={}, files_of=lambda t: set(),
                         log=self.logs.append, at=AT, create=self.create, grill=broken,
                         classify=lambda c, cfg: {"actionable": True, "repo_only": True, "title": "", "files": []})
        self.assertEqual(len(made), 1)
        self.assertFalse(self.made[0]["auto"])
        self.assertIn("planner could not write a spec", " ".join(self.logs))

    def test_spec_off_keeps_the_old_body(self):
        self.cfg["autopilot_spec"] = {**self.cfg["autopilot_spec"], "on": False}
        self.refill({})
        self.assertNotIn("## Spec", self.made[0]["body"])


# ---------------------------------------------------------------- the morning summary

class MorningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="morning-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.v, self.r = self.tmp / "vault", self.tmp / "repo"
        self.v.mkdir()
        self.cfg_path = self.tmp / "atrium.json"
        self.cfg = copy.deepcopy(full_config())
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        env = mock.patch.dict(os.environ, {"DENISSE_VAULT": str(self.v), "ATRIUM_CONFIG": str(self.cfg_path)})
        env.start()
        self.addCleanup(env.stop)
        from atrium import handoff, chatlog, digest
        importlib.reload(handoff); importlib.reload(chatlog)
        self.d = importlib.reload(digest)
        self.addCleanup(lambda: [importlib.reload(m) for m in (handoff, chatlog, digest)])
        rv = self.r / ".review"
        w(rv, "archive/2026-12-16/2026-12-15T2300-fix-the-tray.md", "# Fix the tray\nQueue: auto\n")
        w(rv, "archive/2026-12-16/2026-12-15T2300-fix-the-tray.report.md", "RESULT: PASS\nGATE: ok\n")
        w(rv, "queue/2026-12-16T0200-question-for-chuen-which-shade.md", "# Question for Chuen: Which shade?\nQueue: draft\n")
        entries = [
            {"at": "2026-12-15T23:00:00", "status": "created", "slug": "2026-12-15T2300-fix-the-tray", "source": "sessions",
             "origin": "[[Calendar/Sessions/2026-12/2026-12-14 b]]", "why": "auto: repo-only, gate runnable", "auto": True},
            {"at": "2026-12-16T02:00:00", "status": "created", "slug": "2026-12-16T0200-question-for-chuen-which-shade",
             "source": "inbox", "origin": "Atlas/Task Ideas.md", "why": "waiting on Chuen", "auto": False, "spec": "waiting"},
            {"at": "2026-12-15T12:00:00", "status": "created", "slug": "2026-12-15T1200-daytime", "source": "inbox",
             "origin": "x", "why": "w", "auto": True},  # yesterday's daytime: not the night
            {"at": "2026-12-16T01:00:00", "status": "dropped", "source": "inbox", "origin": "x", "why": "not actionable"},
        ]
        w(rv, "autopilot.json", json.dumps({"entries": entries}))

    def morning(self, now):
        return self.d.morning(repo=self.r, vault=self.v, now=now, commit=False)

    def note(self, day="2026-12-16"):
        return self.v / "Calendar" / "Chats" / day[:7] / f"{day} claude hub.md"

    def test_written_once_after_a_night_with_idle_refills(self):
        self.assertIn("not before", self.morning(dt.datetime(2026, 12, 16, 6, 0)))
        self.assertFalse(self.note().exists())
        out = self.morning(dt.datetime(2026, 12, 16, 8, 0))
        self.assertIn("saved", out)
        text = self.note().read_text(encoding="utf-8")
        self.assertEqual(text.count("## Autopilot overnight"), 1)
        self.assertIn("2 task(s) from idle refills", text)
        self.assertIn("- Fix the tray: from sessions ([[Calendar/Sessions/2026-12/2026-12-14 b]]); why: auto: repo-only, "
                      "gate runnable; result: RESULT: PASS", text)
        self.assertIn("Question for Chuen: Which shade?: from inbox", text)
        self.assertIn("a question for Chuen", text)
        self.assertNotIn("daytime", text)
        self.assertNotIn("not actionable", text)
        self.assertIn("already", self.morning(dt.datetime(2026, 12, 16, 11, 0)))
        self.assertEqual(self.note().read_text(encoding="utf-8").count("## Autopilot overnight"), 1)

    def test_a_long_line_is_cut_with_the_configs_ellipsis(self):
        self.cfg["digest"]["ellipsis"] = " [cut]"
        self.cfg["digest"]["morning"]["line_chars"] = 40
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        m = self.cfg["digest"]["morning"]
        entries = [{"slug": "2026-12-15T2300-fix-the-tray", "source": "sessions", "origin": "o", "why": "y" * 80}]
        line = self.d.morning_lines(entries, self.r / ".review", m)[0]
        self.assertEqual(len(line), 40)
        self.assertTrue(line.endswith(" [cut]"), line)

    def test_a_stray_byte_in_the_days_note_does_not_stop_the_summary(self):
        marker = self.cfg["digest"]["morning"]["marker"].format(date="2026-12-16")
        self.note().parent.mkdir(parents=True)
        self.note().write_bytes(b"caf\xe9 \x97 not utf-8\n" + marker.encode("utf-8") + b"\n")
        self.assertIn("already", self.morning(dt.datetime(2026, 12, 16, 8, 0)))

    def test_a_quiet_night_writes_nothing(self):
        self.assertIn("no idle refills", self.morning(dt.datetime(2026, 12, 18, 8, 0)))
        self.assertFalse(self.note("2026-12-18").exists())

    def test_dry_run_writes_nothing(self):
        out = self.d.morning(repo=self.r, vault=self.v, now=dt.datetime(2026, 12, 16, 8, 0), dry=True)
        self.assertIn("Fix the tray", out)
        self.assertFalse(self.note().exists())


if __name__ == "__main__":
    unittest.main()
