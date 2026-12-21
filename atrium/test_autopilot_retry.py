"""python -m unittest atrium.test_autopilot_retry -v

A spec planner that times out or errors is retried on the next refill, not filed as a permanent
draft (atrium/autopilot.py _Run.retry_planner), and orchestra/respec.py re-plans the drafts filed
that way. Temp .review and vault, fake classifier, planner and task creation: no model, no network,
never the real queue."""
import datetime as dt
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from atrium import autopilot as AP
from atrium.test_autopilot_grill import ASK, Base, session, w

AT = dt.datetime(2026, 12, 16, 9, 0)
GOOD = {"goal": "A toggle", "done_when": "a test sees the dark class", "files": [], "gate": [], "risks": [],
        "question": "", "decisions": [{"question": "Follow the OS?", "answer": "yes", "source": "hot.md",
                                       "quote": "should follow the Windows theme setting", "owner": False}]}


def timed_out(prompt, cfg):
    raise TimeoutError("timed out")


class PlannerRetryTest(Base):
    def setUp(self):
        super().setUp()
        session(self.vault, "2026-12-10", "a", ASK)
        session(self.vault, "2026-12-14", "b", ASK)
        w(self.vault, "hot.md", "# Hot\n\n## Active right now\n- The hub dark mode should follow the Windows theme setting\n")
        w(self.repo, "atrium/board.py", "# the hub page\n")  # a file it names exists: repo code, not an errand
        self.cfg.update({"autopilot_sources": ["sessions"], "autopilot_sources_off": []})
        self.made, self.logs = [], []
        self.n = int(AP.spec_setting(self.cfg, "max_planner_retries"))
        self.assertGreaterEqual(self.n, 2)
        # a gate this temp repo can run, so a repo-only idea with a spec is an auto task
        self.gate = mock.patch.object(AP, "gate_runnable", lambda gate, repo: True)
        self.gate.start()
        self.addCleanup(self.gate.stop)

    def create(self, title, *, body, gate, kind, lane, auto, source, review, weight, headers=None):
        p = Path(review) / "queue" / f"2026-12-16T0900-{AP.slug_of(title)}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        head = "".join(f"{k}: {v}\n" for k, v in (headers or {}).items())
        gate_block = "\n".join(gate)
        p.write_text(f"# {title}\nQueue: {'auto' if auto else 'draft'}\nLane: {lane}\nFrom: {source}\n{head}\n"
                     f"{body}\n\n## Gate\n```\n{gate_block}\n```\n", encoding="utf-8")
        self.made.append({"title": title, "body": body, "auto": auto})
        return p

    def run_refill(self, grill, at=AT):
        return AP.refill(cfg=self.cfg, review=self.review, repo=self.repo, vault=self.vault, state={"tasks": {}},
                         available={"claude": None}, power={"ac": True}, busy={}, files_of=lambda t: set(),
                         log=self.logs.append, at=at, create=self.create, grill=grill,
                         classify=lambda c, cfg: {"actionable": True, "repo_only": True, "bugfix": False,
                                                  "title": "", "files": ["atrium/board.py"], "why": "fake"})

    def queued(self) -> list:
        q = self.review / "queue"
        return sorted(q.glob("*.md")) if q.is_dir() else []

    def tries(self) -> dict:
        return AP.load_planner_retries(self.review)

    def test_a_timeout_files_nothing_and_counts_the_try(self):
        self.assertEqual(self.run_refill(timed_out), [])
        self.assertEqual(self.queued(), [])
        tries = self.tries()
        self.assertEqual(len(tries), 1)
        (entry,) = tries.values()
        self.assertEqual(entry["n"], 1)
        self.assertIn("TimeoutError", entry["why"])
        held = AP.load_ledger(self.review)["entries"][-1]
        self.assertEqual(held["status"], "held")
        self.assertIn("again next refill", held["why"])

    def test_the_nth_failure_files_a_draft(self):
        for i in range(self.n - 1):
            self.assertEqual(self.run_refill(timed_out, AT + dt.timedelta(minutes=i)), [])
        self.assertEqual(list(self.tries().values())[0]["n"], self.n - 1)
        made = self.run_refill(timed_out, AT + dt.timedelta(minutes=self.n))
        self.assertEqual(len(made), 1)
        self.assertFalse(self.made[0]["auto"])
        self.assertIn(AP.spec_setting(self.cfg, "words")["no_planner"].split("{why}")[0], self.made[0]["body"])
        self.assertEqual(self.tries(), {})  # filed: the count is done with
        self.assertEqual(self.run_refill(timed_out, AT + dt.timedelta(minutes=self.n + 1)), [])  # decided now

    def test_a_success_after_a_failure_files_auto(self):
        self.run_refill(timed_out)
        self.assertEqual(len(self.tries()), 1)
        made = self.run_refill(lambda prompt, cfg: GOOD, AT + dt.timedelta(minutes=5))
        self.assertEqual(len(made), 1)
        self.assertTrue(self.made[0]["auto"])
        self.assertIn("## Spec", self.made[0]["body"])
        self.assertEqual(self.tries(), {})

    def test_the_limit_is_config(self):
        self.cfg["autopilot_spec"] = {**self.cfg["autopilot_spec"], "max_planner_retries": 1}
        self.assertEqual(len(self.run_refill(timed_out)), 1)
        self.assertFalse(self.made[0]["auto"])

    def test_an_idea_the_sources_will_not_give_again_is_filed_at_once(self):
        c = AP.Candidate("improve", "review:x", "Make the hub faster")
        run = mock.Mock(rereadable=set(), review=self.review, cfg=self.cfg, at=AT, log=self.logs.append)
        self.assertFalse(AP._Run.retry_planner(run, c, {}, "no spec (planner: TimeoutError: timed out)"))
        self.assertEqual(self.tries(), {})

    # ------------------------------------------------------------ orchestra/respec.py

    def draft(self) -> Path:
        """A real autopilot draft filed after the last failed try."""
        for i in range(self.n):
            self.run_refill(timed_out, AT + dt.timedelta(minutes=i))
        (p,) = self.queued()
        return p

    def test_respec_print_only_changes_no_file(self):
        from orchestra import respec
        p = self.draft()
        other = self.review / "queue" / "2026-12-16T0800-not-ours.md"
        other.write_text("# Not ours\nQueue: draft\n\nSomething Chuen must decide.\n", encoding="utf-8")
        before = {q: q.read_bytes() for q in self.queued()}
        with mock.patch.object(respec.R, "QUEUE", self.review / "queue"), \
                mock.patch.object(respec.R, "load_config", lambda *a, **k: self.cfg), \
                mock.patch.object(respec, "apply", side_effect=AssertionError("print-only must not re-plan")), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(respec.main([]), 0)
        self.assertEqual({q: q.read_bytes() for q in self.queued()}, before)
        self.assertIn("1 draft(s) with no spec; 1 re-plannable", out.getvalue())
        self.assertIn(p.name, out.getvalue())
        self.assertNotIn(other.name, out.getvalue())

    def test_respec_apply_rewrites_only_a_spec_that_needs_nobody(self):
        from orchestra import respec
        p = self.draft()
        drafts = respec.find(self.review / "queue", self.cfg)
        self.assertEqual([d.path for d in drafts], [p])
        c, _cls, gate, _title = respec.candidate(drafts[0], self.cfg)
        self.assertIn("dark mode toggle", c.text.lower())
        self.assertEqual(c.source, "sessions")
        self.assertTrue(gate)
        owner = json.loads(json.dumps(GOOD))
        owner["decisions"][0]["owner"] = True
        before = p.read_bytes()
        self.assertEqual(respec.apply(drafts, self.cfg, vault=self.vault, repo=self.repo, at=AT,
                                      ask=lambda prompt, cfg: owner, say=lambda s: None), [])
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(respec.apply(drafts, self.cfg, vault=self.vault, repo=self.repo, at=AT,
                                      ask=timed_out, say=lambda s: None), [])
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(respec.apply(drafts, self.cfg, vault=self.vault, repo=self.repo, at=AT,
                                      ask=lambda prompt, cfg: GOOD, say=lambda s: None), [p])
        from orchestra import runner
        task = runner.parse_task(p)
        self.assertTrue(task.auto)
        text = p.read_text(encoding="utf-8")
        self.assertIn("## Spec", text)
        self.assertNotIn(respec._mark(self.cfg), text)
        self.assertIn("re-planned", text)
        self.assertEqual(respec.find(self.review / "queue", self.cfg), [])


if __name__ == "__main__":
    unittest.main()
