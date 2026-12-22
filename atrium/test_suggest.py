"""python -m unittest atrium.test_suggest -v

The Do next card (atrium/suggest.py) against fixture notes in a temp vault and a temp .review:
his Saturday rule, the rules ranking when the model can't answer, bad model JSON, the
never-rules, done/snooze persistence, and the hot.md strike only on an exact match.
No network, no Ollama: every model answer is an injected function."""
import contextlib
import copy
import datetime as dt
import http.client
import importlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from atrium import conf
from atrium.test_atrium_config import full_config

SHIPPED = full_config()  # config.json with its layered blocks filled from config_defaults.json
FRI = dt.datetime(2026, 11, 13, 10, 0)   # a Friday, outside the study slots
SAT = dt.datetime(2026, 11, 14, 10, 0)

HOT = ("## Start here\n- read me\n\n## Waiting on Chuen\n"
       "- Renew the library books\n"
       "- Mock: Day 1 not finished, Q1 open\n"
       "- Hackathon form: apply by 15 Nov\n"
       "- ~~Old thing~~ (done 1 Nov)\n"
       "- Reply to Dr Example about the start date\n"
       "<!-- orchestra:waiting -->\n- Parked \"something\": generated\n<!-- /orchestra:waiting -->\n"
       "\n## Open hazards\n- not a task\n")


def w(root: Path, rel: str, text: str, newline: str = "\n") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.replace("\n", newline).encode("utf-8"))
    return p


def tree(root: Path) -> dict:
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in sorted(root.rglob("*"))}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault, self.review = self.tmp / "vault", self.tmp / "review"
        self.vault.mkdir(), self.review.mkdir()
        cfg = copy.deepcopy(SHIPPED)
        for src in cfg["suggest"]["sources"]:
            src["root"] = "vault"  # the plan file too: everything in the fixture vault
        cfg["suggest"]["orchestra"]["use"] = False
        self.cfg = cfg
        self._write_cfg()
        p = mock.patch.dict(os.environ, {"DENISSE_VAULT": str(self.vault), "ATRIUM_CONFIG": str(self.tmp / "a.json")})
        p.start()
        self.addCleanup(p.stop)
        from atrium import context, snapshot, suggest
        self.addCleanup(lambda: (importlib.reload(context), importlib.reload(snapshot)))
        importlib.reload(context)
        self.snap = importlib.reload(snapshot)
        self.snap.REVIEW = self.review
        self.s = importlib.reload(suggest)
        self.hot = w(self.vault, "hot.md", HOT)
        w(self.vault, "Atlas/Academic/Don/Don - Mod A progress.md",
          "---\nname: x\n---\n# Mod A\n\n## Anki reviews\n\n- Last read on 2026-11-08: 40 card(s), 0 reviewed.\n")
        w(self.vault, "GitHub/robotic-tail/docs/plan.md",
          "# Plan\n\n## Phase 0: unblock (1-5 Nov)\n- old\n\n## Phase 1: build (16-22 Nov)\n- **Gate:** parts ordered\n"
          "\n## Phase 2: test (23 Nov - 6 Dec)\n- later\n")

    def _write_cfg(self):
        (self.tmp / "a.json").write_text(json.dumps(self.cfg), encoding="utf-8")

    def facts(self, now=FRI):
        return self.s.gather(now, [])

    def by_title(self, facts, start):
        return next(f for f in facts if f["title"].startswith(start))


class GatherTest(Base):
    def test_reads_the_waiting_list_notes_and_the_next_plan_phase(self):
        f = self.facts()
        titles = [x["title"] for x in f]
        self.assertIn("Renew the library books", titles)
        self.assertNotIn("Old thing", " ".join(titles))  # struck already
        self.assertFalse(any("generated" in t for t in titles))  # Orchestra's block in hot.md
        self.assertFalse(any("not a task" in t for t in titles))  # another section
        self.assertIn("Study: Mod A", titles)
        self.assertIn("Robotic tail: Phase 1: build (16-22 Nov)", titles)  # phase 0 is past; one phase only
        self.assertFalse(any("Phase 2" in t for t in titles))
        hack = self.by_title(f, "Hackathon")
        self.assertEqual(hack["deadline"], dt.date(2026, 11, 15))
        self.assertTrue(self.by_title(f, "Mock")["behind"])
        self.assertTrue(self.by_title(f, "Study: Mod A")["behind"])
        self.assertEqual(self.by_title(f, "Renew")["line"], "- Renew the library books")
        self.assertEqual(self.by_title(f, "Study")["line"], "")  # only hot.md lines are strikable

    def test_ids_are_stable_across_reads(self):
        self.assertEqual([x["id"] for x in self.facts()], [x["id"] for x in self.facts()])

    def test_orchestra_needs_are_facts(self):
        self.cfg["suggest"]["orchestra"]["use"] = True
        self._write_cfg()
        f = self.s.gather(FRI, [{"item": "Approve draft: X", "kind": "draft"}])
        self.assertEqual(f[-1]["source"], "orchestra")
        self.assertEqual(f[-1]["title"], "Approve draft: X")


class RulesTest(Base):
    def test_deadline_first_then_behind_then_oldest(self):
        r = self.s.rules(self.facts(), FRI)
        titles = [x["title"] for x in r]
        self.assertEqual(titles[0], "Hackathon form: apply by 15 Nov")
        self.assertTrue(titles[1].startswith("Robotic tail: Phase 1"))  # due 22 Nov
        behind = [t for t in titles[2:5]]
        self.assertEqual(behind, ["Mock: Day 1 not finished, Q1 open", "Study: Mod A", "Renew the library books"])

    def test_in_a_study_slot_study_comes_before_other_undated_items(self):
        slot = dt.datetime.combine(FRI.date(), dt.time.fromisoformat(SHIPPED["suggest"]["study_slots"][0]["from"]))
        r = self.s.rules(self.facts(slot), slot)
        undated = [x for x in r if x["title"] not in ("Hackathon form: apply by 15 Nov",)
                   and not x["title"].startswith("Robotic")]
        self.assertEqual(undated[0]["kind"], "study")

    def test_model_down_gives_rules_and_the_label(self):
        def down(*a):
            raise TimeoutError("lease held by another job")
        d = self.s.current(FRI, [], ask=down, wait=True)
        self.assertEqual(d["mode"], "rules")
        self.assertEqual(len(d["items"]), 3)
        self.assertIn(SHIPPED["suggest"]["words"]["mode_rules"], self.s.card(d))

    def test_model_not_up_is_never_asked(self):
        ask = mock.Mock(side_effect=AssertionError("asked"))
        d = self.s.current(FRI, [], model_up=False, ask=ask, wait=True)
        ask.assert_not_called()
        self.assertEqual(d["mode"], "rules")


class ModelTest(Base):
    def reply(self, items):
        return lambda text, c: json.dumps({"items": items})

    def item(self, f, **kw):
        return dict({"title": "Do it", "why": "because", "minutes": 20, "source": f["id"], "kind": "admin"}, **kw)

    def test_good_json_is_used_and_validated(self):
        f = self.facts()
        renew = self.by_title(f, "Renew")
        d = self.s.current(FRI, [], ask=self.reply([self.item(renew, minutes=9999)]), wait=True)
        self.assertEqual(d["mode"], "model")
        self.assertEqual(d["items"][0]["title"], "Do it")
        self.assertEqual(d["items"][0]["minutes"], SHIPPED["suggest"]["minutes"]["max"])
        self.assertEqual(len(d["items"]), 3)  # the model gave one: the rules fill the rest
        self.assertEqual(len({i["id"] for i in d["items"]}), 3)

    def test_the_prompt_carries_his_rules_and_the_fact_ids(self):
        seen = {}

        def ask(text, c):
            seen["t"] = text
            raise ValueError("no")
        f = self.facts()
        self.s.rank(f, FRI, ask)
        for x in f:
            self.assertIn(x["id"], seen["t"])
        self.assertIn("Friday", seen["t"])

    def test_bad_json_falls_back_to_rules(self):
        f = self.facts()
        good = self.item(f[0])
        bad = ["not json at all", json.dumps({"items": []}), json.dumps([good]),
               json.dumps({"items": [dict(good, source="made-up")]}),
               json.dumps({"items": [dict(good, kind="gossip")]}),
               json.dumps({"items": [dict(good, minutes="ten")]}),
               json.dumps({"items": [dict(good, minutes=True)]}),
               json.dumps({"items": [{k: v for k, v in good.items() if k != "why"}]}),
               json.dumps({"items": [good, "x"]})]
        for reply in bad:
            mode, ranked = self.s.rank(f, FRI, lambda t, c, r=reply: r)
            self.assertEqual(mode, "rules", reply)
            self.assertEqual(ranked, self.s.rules(f, FRI), reply)

    def test_never_investment_advice_and_never_sending_as_him(self):
        f = self.facts()
        a, b, c = f[0], f[1], f[2]
        d = self.s.current(FRI, [], wait=True, ask=self.reply([
            self.item(a, title="Buy more NVDA shares"),
            self.item(b, title="Send the email to Dr Example"),
            self.item(c, title="Draft a reply to Dr Example")]))
        titles = [i["title"] for i in d["items"]]
        self.assertFalse(any("NVDA" in t for t in titles))
        self.assertIn(SHIPPED["suggest"]["draft_template"].format(title="Send the email to Dr Example"), titles)
        self.assertIn("Draft a reply to Dr Example", titles)

    def test_a_fresh_model_answer_is_kept_and_a_changed_fact_asks_again(self):
        f = self.facts()
        ask = mock.Mock(return_value=json.dumps({"items": [self.item(f[0])]}))
        self.s.current(FRI, [], ask=ask, wait=True)
        self.s.current(FRI, [], ask=ask, wait=True)
        self.assertEqual(ask.call_count, 1)
        w(self.vault, "hot.md", HOT.replace("Renew the library books", "Renew the library books today"))
        ask.return_value = json.dumps({"items": [self.item(self.facts()[0])]})
        self.s.current(FRI, [], ask=ask, wait=True)
        self.assertEqual(ask.call_count, 2)


class SaturdayTest(Base):
    def test_no_study_on_his_day_off_only_urgent_items(self):
        d = self.s.current(SAT, [], model_up=False)
        self.assertTrue(d["day_off"])
        self.assertEqual([i["title"] for i in d["items"]], ["Hackathon form: apply by 15 Nov"])
        self.assertFalse(any(i["kind"] == "study" for i in d["items"]))

    def test_the_model_cannot_slip_study_in_on_a_day_off(self):
        f = self.facts(SAT)
        study = self.by_title(f, "Study: Mod A")
        reply = json.dumps({"items": [{"title": "Revise", "why": "x", "minutes": 30, "source": study["id"], "kind": "admin"}]})
        d = self.s.current(SAT, [], ask=lambda t, c: reply, wait=True)
        self.assertEqual(d["mode"], "model")
        self.assertNotIn("Revise", [i["title"] for i in d["items"]])

    def test_nothing_urgent_says_day_off(self):
        w(self.vault, "hot.md", HOT.replace("apply by 15 Nov", "apply soon"))
        d = self.s.current(SAT, [], model_up=False)
        self.assertEqual(d["items"], [])
        self.assertIn(SHIPPED["suggest"]["words"]["day_off"], self.s.card(d))

    def test_the_day_off_is_config(self):
        self.cfg["suggest"]["days_off"] = ["Friday"]
        self._write_cfg()
        self.assertTrue(self.s.current(FRI, [], model_up=False)["day_off"])
        self.assertFalse(self.s.current(SAT, [], model_up=False)["day_off"])


class StateTest(Base):
    def state(self):
        return json.loads((self.review / SHIPPED["suggest"]["state_file"]).read_text(encoding="utf-8"))

    def test_done_persists_for_the_day(self):
        # an item not from hot.md: a hot.md one is struck, so it would not come back anyway
        first = next(i for i in self.s.current(FRI, [], model_up=False)["items"] if not i["line"])
        self.s.act("done", first["id"], FRI)
        self.assertIn(first["id"], self.state()["done"])
        later = FRI + dt.timedelta(hours=6)
        importlib.reload(self.s)  # a restarted server reads the file
        self.assertNotIn(first["id"], [i["id"] for i in self.s.current(later, [], model_up=False)["items"]])
        tomorrow = FRI + dt.timedelta(days=1, hours=1)
        self.cfg["suggest"]["days_off"] = []
        self._write_cfg()
        self.assertIn(first["id"], [i["id"] for i in self.s.current(tomorrow, [], model_up=False)["items"]])

    def test_snooze_hides_for_two_hours(self):
        first = self.s.current(FRI, [], model_up=False)["items"][0]
        self.s.act("snooze", first["id"], FRI)
        ids = lambda t: [i["id"] for i in self.s.current(t, [], model_up=False)["items"]]
        self.assertNotIn(first["id"], ids(FRI + dt.timedelta(minutes=SHIPPED["suggest"]["snooze_minutes"] - 1)))
        self.assertIn(first["id"], ids(FRI + dt.timedelta(minutes=SHIPPED["suggest"]["snooze_minutes"] + 1)))

    def test_bad_action_is_refused(self):
        with self.assertRaises(ValueError):
            self.s.act("delete", "x", FRI)
        with self.assertRaises(ValueError):
            self.s.act("done", "", FRI)

    def test_building_the_card_writes_nothing(self):
        before, vb = tree(self.review), tree(self.vault)
        self.s.card(self.s.current(FRI, [], model_up=False))
        self.assertEqual((tree(self.review), tree(self.vault)), (before, vb))


class StrikeTest(Base):
    def items(self, now=FRI):
        return {f["title"]: f for f in self.s.current(now, [], model_up=False)["facts"]}

    def test_done_strikes_the_exact_hot_line_and_keeps_crlf(self):
        w(self.vault, "hot.md", HOT, newline="\r\n")
        f = self.items()["Renew the library books"]
        out = self.s.act("done", f["id"], FRI)
        self.assertTrue(out["struck"])
        raw = self.hot.read_bytes()
        want = SHIPPED["suggest"]["strike"]["template"].format(
            lead="- ", text="Renew the library books", date=SHIPPED["suggest"]["strike"]["date"].format(d=13, mon="Nov"))
        self.assertIn(want.encode() + b"\r\n", raw)
        self.assertEqual(raw.count(b"\r\n"), HOT.count("\n"))  # nothing else changed
        self.assertNotIn("Renew the library books", self.items())  # struck lines are not facts

    def test_no_strike_when_the_line_changed(self):
        f = self.items()["Renew the library books"]
        w(self.vault, "hot.md", HOT.replace("Renew the library books", "Renew the library books (2)"))
        before = self.hot.read_bytes()
        out = self.s.act("done", f["id"], FRI)
        self.assertFalse(out["struck"])
        self.assertEqual(self.hot.read_bytes(), before)
        self.assertIn(f["id"], json.loads((self.review / SHIPPED["suggest"]["state_file"]).read_text())["done"])

    def test_no_strike_for_an_item_not_from_hot(self):
        f = self.items()["Study: Mod A"]
        before = tree(self.vault)
        self.assertFalse(self.s.act("done", f["id"], FRI)["struck"])
        self.assertEqual(tree(self.vault), before)


class TxnTest(Base):
    """Done / Snooze as transactions: presses at once, a note edited while it is struck, a swap
    that fails, a state file that cannot be read, a lock that stays busy."""
    def setUp(self):
        super().setUp()
        self.facts_ = {f["id"]: f for f in self.facts()}
        self.T = SHIPPED["suggest"]["txn"]
        self.W = SHIPPED["suggest"]["words"]
        self.path = self.review / SHIPPED["suggest"]["state_file"]

    def state(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def act(self, action, fid):
        return self.s.act(action, fid, FRI, self.facts_)

    def slow_loads(self, delay=0.05):
        """Every read of the state takes a while: without the lock, presses at once lose writes."""
        real = self.s._load_for_write

        def slow(now, c):
            out = real(now, c)
            time.sleep(delay)
            return out
        return mock.patch.object(self.s, "_load_for_write", side_effect=slow)

    def run_at_once(self, calls):
        errors, outs, gate = [], [None] * len(calls), threading.Barrier(len(calls))

        def go(n, fn):
            gate.wait()
            try:
                outs[n] = fn()
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=go, args=(n, fn)) for n, fn in enumerate(calls)]
        [t.start() for t in ts]
        [t.join(30) for t in ts]
        return outs, errors

    def test_presses_on_different_items_at_once_all_kept(self):
        ids = [f["id"] for f in self.facts_.values() if not f["line"]][:3]
        ids += [f["id"] for f in self.facts_.values() if f["line"]][:2]
        with self.slow_loads():
            outs, errors = self.run_at_once([lambda i=i, n=n: self.act("done" if n % 2 else "snooze", i)
                                             for n, i in enumerate(ids)])
        self.assertEqual(errors, [])
        st = self.state()
        for n, i in enumerate(ids):
            self.assertIn(i, st["done" if n % 2 else "snoozed"])
        self.assertEqual(list(self.review.rglob("*" + self.T["tmp_suffix"])), [])  # no temporary file left

    def test_done_and_snooze_on_one_item_at_once_end_done(self):
        fid = self.by_title(list(self.facts_.values()), "Study: Mod A")["id"]
        with self.slow_loads():
            outs, errors = self.run_at_once([lambda: self.act("done", fid), lambda: self.act("snooze", fid)])
        self.assertEqual(errors, [])
        self.assertIn(fid, self.state()["done"])  # whichever went first, the Done is kept
        later = FRI + dt.timedelta(minutes=SHIPPED["suggest"]["snooze_minutes"] + 1)
        self.assertIn(fid, self.s.hidden(self.s.load_state(FRI), later))
        before = self.path.read_bytes()
        out = self.act("snooze", fid)  # a snooze after a done changes nothing
        self.assertTrue(out["already"])
        self.assertEqual(out["said"], self.W["already_done"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_two_dones_on_one_hot_line_at_once_strike_it_once(self):
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]
        with self.slow_loads():
            outs, errors = self.run_at_once([lambda: self.act("done", fid), lambda: self.act("done", fid)])
        self.assertEqual(errors, [])
        self.assertEqual(sorted(bool(o.get("already")) for o in outs), [False, True])
        self.assertEqual(self.hot.read_text(encoding="utf-8").count("~~Renew the library books~~"), 1)

    def test_a_note_edited_meanwhile_is_read_again_and_his_edit_kept(self):
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]
        real, edits = self.s._read_now, []

        def editor(p):  # Obsidian saves once, between our read and our write
            if not edits:
                edits.append(1)
                p.write_bytes(p.read_bytes() + b"- Added in Obsidian\n")
            return real(p)
        with mock.patch.object(self.s, "_read_now", side_effect=editor):
            out = self.act("done", fid)
        self.assertTrue(out["struck"])
        text = self.hot.read_text(encoding="utf-8")
        self.assertIn("- Added in Obsidian", text)
        self.assertIn("~~Renew the library books~~", text)
        self.assertIn(fid, self.state()["done"])

    def test_a_note_that_keeps_changing_is_a_conflict_and_nothing_is_saved(self):
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]
        real, n = self.s._read_now, []

        def editor(p):
            n.append(1)
            p.write_bytes(p.read_bytes() + f"- edit {len(n)}\n".encode())
            return real(p)
        with mock.patch.object(self.s, "_read_now", side_effect=editor), self.assertRaises(self.s.Conflict) as e:
            self.act("done", fid)
        self.assertEqual(len(n), self.T["note_tries"])
        self.assertEqual(str(e.exception), self.W["note_changed"].format(source="hot.md"))
        text = self.hot.read_text(encoding="utf-8")
        self.assertIn(f"- edit {self.T['note_tries']}", text)  # every edit of his kept
        self.assertNotIn("~~Renew the library books~~", text)
        self.assertFalse(self.path.exists())  # nothing recorded
        self.assertIn(fid, [i["id"] for i in self.s.current(FRI, [], model_up=False)["facts"]])  # the item stays
        self.assertEqual([p for p in self.vault.rglob("*") if p.name.endswith(self.T["tmp_suffix"])], [])

    def asides(self):
        return [p for p in self.vault.rglob("*") if p.name.endswith(self.s._c()["txn"]["aside_suffix"])
                or p.name.endswith(self.T["tmp_suffix"])]

    def test_an_edit_after_the_comparison_is_kept(self):
        """The race this guards: the note compares equal, then Obsidian saves, then the struck text
        must not be swapped in over his save."""
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]
        real, edits = self.s._read_now, []

        def compare_then_edit(p):
            out = real(p)  # what the comparison sees ...
            if not edits:
                edits.append(1)
                p.write_bytes(p.read_bytes() + b"- Saved just after the comparison\n")  # ... then he saves
            return out
        with mock.patch.object(self.s, "_read_now", side_effect=compare_then_edit):
            out = self.act("done", fid)
        self.assertTrue(out["struck"])
        text = self.hot.read_text(encoding="utf-8")
        self.assertIn("- Saved just after the comparison", text)
        self.assertEqual(text.count("~~Renew the library books~~"), 1)
        self.assertIn(fid, self.state()["done"])
        self.assertEqual(self.asides(), [])

    def test_an_edit_while_the_note_is_moved_aside_is_kept(self):
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]
        his = HOT + "- Saved while the hub was writing\n"
        n = []

        def save(p):  # the note is aside: his save makes a new file
            if not n:
                n.append(1)
                self.assertFalse(p.exists())
                p.write_bytes(his.encode("utf-8"))
        with mock.patch.object(self.s, "_moved", side_effect=save):
            out = self.act("done", fid)
        self.assertTrue(out["struck"])  # read again and struck on top of his version
        text = self.hot.read_text(encoding="utf-8")
        self.assertIn("- Saved while the hub was writing", text)
        self.assertEqual(text.count("~~Renew the library books~~"), 1)
        self.assertEqual(self.asides(), [])

    def test_a_failed_state_save_after_the_strike_puts_the_note_back(self):
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]
        before = self.hot.read_bytes()
        for fail in (self.s.Conflict("disk full"), PermissionError("held open")):
            with self.subTest(fail=type(fail).__name__):
                with mock.patch.object(self.s, "_save_state", side_effect=fail), \
                        self.assertRaises(self.s.Conflict) as e:
                    self.act("done", fid)
                self.assertIn(str(fail), str(e.exception))
                self.assertEqual(self.hot.read_bytes(), before)  # nothing changed: the failure is true
                self.assertFalse(self.path.exists())
                self.assertIn(fid, [i["id"] for i in self.s.current(FRI, [], model_up=False)["facts"]])
                self.assertEqual(self.asides(), [])
        self.assertTrue(self.act("done", fid)["struck"])  # and the next press works
        self.assertIn(fid, self.state()["done"])

    def test_a_failed_state_save_after_he_edited_keeps_the_strike_and_says_so(self):
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]

        def edit_then_fail(s, c=None):
            self.hot.write_bytes(self.hot.read_bytes() + b"- Saved after the strike\n")
            raise self.s.Conflict("disk full")
        with mock.patch.object(self.s, "_save_state", side_effect=edit_then_fail), \
                self.assertRaises(self.s.Conflict) as e:
            self.act("done", fid)
        self.assertEqual(str(e.exception), self.s._c()["words"]["struck_not_saved"].format(
            source="hot.md", why="disk full"))
        text = self.hot.read_text(encoding="utf-8")
        self.assertIn("- Saved after the strike", text)  # his edit is never undone
        self.assertIn("~~Renew the library books~~", text)
        self.assertEqual(self.asides(), [])

    def test_a_note_left_aside_by_a_stopped_hub_is_put_back(self):
        fid = self.by_title(list(self.facts_.values()), "Renew")["id"]
        t = self.s._c()["txn"]
        left = self.hot.with_name(t["tmp_prefix"] + self.hot.name + ".abc123" + t["aside_suffix"])
        os.replace(self.hot, left)  # the hub stopped between moving it aside and putting it back
        self.assertTrue(self.act("done", fid)["struck"])
        self.assertIn("~~Renew the library books~~", self.hot.read_text(encoding="utf-8"))
        self.assertFalse(left.exists())

    def test_a_swap_that_keeps_failing_is_a_conflict_and_keeps_the_old_state(self):
        a, b = [f["id"] for f in self.facts_.values() if not f["line"]][:2]
        self.act("done", a)
        before = self.path.read_bytes()
        with mock.patch.object(self.s.os, "replace", side_effect=PermissionError("held open")) as rep, \
                self.assertRaises(self.s.Conflict) as e:
            self.act("snooze", b)
        self.assertEqual(rep.call_count, self.T["replace_tries"])
        self.assertIn("PermissionError: held open", str(e.exception))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.review.rglob("*" + self.T["tmp_suffix"])), [])  # its temporary file cleared
        self.assertNotIn(b, self.s.hidden(self.s.load_state(FRI), FRI))  # the item stays on the card

    def test_a_swap_that_fails_once_is_tried_again(self):
        a = next(f["id"] for f in self.facts_.values() if not f["line"])
        real, n = os.replace, []

        def flaky(src, dst):
            n.append(1)
            if len(n) == 1:
                raise PermissionError("a reader has it open")
            return real(src, dst)
        with mock.patch.object(self.s.os, "replace", side_effect=flaky):
            self.act("done", a)
        self.assertIn(a, self.state()["done"])

    def test_each_write_has_its_own_temporary_file(self):
        names, real = [], tempfile.mkstemp

        def spy(*a, **kw):
            fd, name = real(*a, **kw)
            names.append(name)
            return fd, name
        ids = [f["id"] for f in self.facts_.values() if not f["line"]][:2]
        with mock.patch.object(self.s.tempfile, "mkstemp", side_effect=spy):
            for i in ids:
                self.act("snooze", i)
        self.assertEqual(len(set(names)), 2)
        for n in names:
            self.assertTrue(Path(n).name.startswith(self.T["tmp_prefix"] + self.path.name + "."), n)

    def test_a_state_file_that_cannot_be_read_is_not_written_over(self):
        a, b = [f["id"] for f in self.facts_.values() if not f["line"]][:2]
        self.act("done", a)
        before = self.path.read_bytes()
        real = Path.read_text

        def locked(p, *a, **kw):
            if p == self.path:
                raise PermissionError("locked by a backup")
            return real(p, *a, **kw)
        with mock.patch.object(Path, "read_text", locked), self.assertRaises(self.s.Conflict):
            self.act("done", b)
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_lock_that_stays_busy_is_a_conflict(self):
        self.cfg["suggest"]["txn"]["lock_wait_s"] = 0.1
        self._write_cfg()
        a = next(f["id"] for f in self.facts_.values() if not f["line"])
        held, release = threading.Event(), threading.Event()

        def holder():
            with self.s._held(self.T["state_lock"], self.s._c()):
                held.set()
                release.wait(10)
        t = threading.Thread(target=holder)
        t.start()
        held.wait(10)
        try:
            with self.assertRaises(self.s.Conflict) as e:
                self.act("done", a)
            self.assertEqual(str(e.exception), self.W["busy_state"])
        finally:
            release.set()
            t.join(10)
        self.assertFalse(self.path.exists())
        self.act("done", a)  # free again: saved
        self.assertIn(a, self.state()["done"])


class CardTest(Base):
    def test_card_has_three_items_buttons_link_and_why_these(self):
        d = self.s.current(FRI, [], model_up=False)
        html = self.s.card(d)
        words = SHIPPED["suggest"]["words"]
        self.assertEqual(html.count('data-suggest="done"'), 3)
        self.assertEqual(html.count('data-suggest="snooze"'), 3)
        self.assertIn(words["why_toggle"], html)
        self.assertIn("obsidian://open?vault=vault&amp;file=hot", html)
        self.assertIn(words["minutes"].format(n=SHIPPED["suggest"]["minutes"]["by_kind"]["admin"]), html)
        for f in d["facts"]:
            self.assertIn(f["label"].replace("&", "&amp;"), html)

    def test_cli_dry_run_prints_three(self):
        out = io.StringIO()
        from atrium import board, __main__ as cli
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return FRI
        clock = types.SimpleNamespace(datetime=Clock, date=dt.date, time=dt.time, timedelta=dt.timedelta)
        with mock.patch.object(board, "_ollama", return_value=None), contextlib.redirect_stdout(out), \
                mock.patch.object(out, "reconfigure", create=True), mock.patch.object(self.s, "dt", clock):
            self.assertEqual(cli.main(["suggest", "--dry-run"]), 0)
        lines = [l for l in out.getvalue().splitlines() if l[:2] in ("1.", "2.", "3.")]
        self.assertEqual(len(lines), 3)
        self.assertEqual(tree(self.review), {})


class HttpTest(Base):
    def setUp(self):
        super().setUp()
        from atrium import live
        self.cfg["live"].update(port=0)
        self._write_cfg()
        self.live = importlib.reload(live)
        srv = self.live.make_server()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.srv = srv
        self.fid = self.s.current(dt.datetime.now(), [], model_up=False)["facts"][0]["id"]

    def post(self, path, body, headers=None):
        c = http.client.HTTPConnection(*self.srv.server_address[:2], timeout=10)
        h = {"Content-Type": "application/json"} if headers is None else headers
        c.request("POST", path, body=json.dumps(body), headers=h)
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def test_done_by_post(self):
        code, body = self.post(SHIPPED["suggest"]["http_path"], {"action": "done", "id": self.fid})
        self.assertEqual(code, 200, body)
        self.assertIn(self.fid, json.loads((self.review / SHIPPED["suggest"]["state_file"]).read_text())["done"])

    def test_a_press_not_saved_is_a_conflict_with_the_reason(self):
        why = SHIPPED["suggest"]["words"]["busy_state"]
        with mock.patch.object(self.s, "_save_state", side_effect=self.s.Conflict(why)):
            code, body = self.post(SHIPPED["suggest"]["http_path"], {"action": "snooze", "id": self.fid})
        self.assertEqual(code, SHIPPED["suggest"]["txn"]["conflict_status"])
        self.assertEqual(body.decode("utf-8"), why)
        self.assertFalse((self.review / SHIPPED["suggest"]["state_file"]).exists())

    def test_other_posts_and_foreign_pages_are_refused(self):
        p = SHIPPED["suggest"]["http_path"]
        self.assertEqual(self.post("/", {})[0], 405)
        self.assertEqual(self.post("/data", {})[0], 405)
        self.assertEqual(self.post(p, {"action": "done", "id": self.fid}, headers={"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.post(p, {"action": "done", "id": self.fid},
                                   headers={"Content-Type": "application/json", "Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.post(p, {"action": "explode", "id": self.fid})[0], 400)
        self.assertFalse((self.review / SHIPPED["suggest"]["state_file"]).exists())


NODE = shutil.which("node")
PAGE = Path(__file__).with_name("live_page")
# app.js under node with just enough of a page for the Do next card: two items (A, B), each with
# Done / Snooze and its said line, a fetch the test answers when it likes, and redraws meanwhile.
HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const listeners = {}, answers = [];
let btns = [], saids = [], posts = [];
const li = () => ({cls: new Set(), classList: {toggle(c, on) { on ? this.o.cls.add(c) : this.o.cls.delete(c); }}});
function redraw(ids) {  // the board's HTML replaced: new, enabled buttons, then draw()'s sgShow()
  btns = []; saids = [];
  for (const id of ids) {
    const row = li(); row.classList.o = row;
    for (const a of ["done", "snooze"])
      btns.push({dataset: {suggest: a, id, url: "/suggest"}, textContent: a, disabled: false, attrs: {},
                 setAttribute(k, v) { this.attrs[k] = v; }, closest(s) { return s === "li" ? row : s === "button[data-suggest]" ? this : null; }, row});
    saids.push({dataset: {sgSaid: id, busy: "Saving..."}, textContent: ""});
  }
  ctx.sgShow();
}
const document = {hidden: true, documentElement: {style: {setProperty() {}, removeProperty() {}}, dataset: {}},
  addEventListener(t, f) { (listeners[t] = listeners[t] || []).push(f); },
  getElementById() { return null; },
  querySelectorAll(sel) { return sel === "button[data-suggest]" ? btns : sel === "[data-sg-said]" ? saids : []; }};
const ctx = vm.createContext({document, location: {search: ""}, URLSearchParams, console, setTimeout, clearTimeout,
  matchMedia: () => ({matches: false, addEventListener() {}}), addEventListener() {}, confirm: () => true,
  localStorage: {getItem() { return null; }, setItem() {}}, Date, JSON, Promise, String, Object, Math, Set,
  fetch(url, opt) {
    if (opt && opt.method === "POST") { posts.push(JSON.parse(opt.body)); return new Promise(res => answers.push(res)); }
    return Promise.resolve({ok: false, text: () => Promise.resolve("no data in this test")});
  }});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
ctx.sgShow = vm.runInContext("sgShow", ctx);
const click = (id, a) => listeners.click.filter(f => String(f).includes("data-suggest]")).forEach(
  f => f({target: btns.find(b => b.dataset.id === id && b.dataset.suggest === a)}));
const state = () => Object.fromEntries(["A", "B"].filter(id => btns.some(b => b.dataset.id === id)).map(id => {
  const mine = btns.filter(b => b.dataset.id === id);
  return [id, {disabled: mine.map(b => b.disabled), busy: mine[0].attrs["aria-busy"], gone: mine[0].row.cls.has("gone"),
               said: saids.find(s => s.dataset.sgSaid === id).textContent}];
}));
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); };  // turns, not 0 ms timers (test_fresh's LATE)
(async () => {
  const out = {};
  redraw(["A", "B"]);
  click("A", "done");
  click("A", "snooze");  // Snooze while Done is out on the same item: nothing sent
  click("B", "snooze");  // another item: its own press
  out.pressed = state();
  out.posts = posts.slice();
  redraw(["A", "B"]);  // an update arrives while both are out
  out.redrawn = state();
  answers[0]({ok: false, status: 409, text: () => Promise.resolve("hot.md changed while saving")});
  answers[1]({ok: true, json: () => Promise.resolve({ok: true})});
  await settle();
  out.answered = state();
  redraw(["A", "B"]);  // a redraw that still has B (built before the write): kept dimmed
  out.after = state();
  redraw(["A"]);  // B left the card
  redraw(["A", "B"]);  // and came back later (its snooze ran out): a fresh item
  out.back = state();
  click("A", "done");  // A again, after its conflict
  out.again = state();
  out.posts2 = posts.length;
  console.log(JSON.stringify(out));
})();
"""


@unittest.skipUnless(NODE, "node is not on PATH")
class PageButtonsTest(unittest.TestCase):
    def test_pending_presses_survive_redraws_and_a_conflict_keeps_the_item(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "harness.js"
            script.write_text(HARNESS, encoding="utf-8")
            run = subprocess.run([NODE, str(script), str(PAGE / "app.js")],
                                 capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout.strip().splitlines()[-1])
        busy = {"disabled": [True, True], "busy": "true", "gone": False, "said": "Saving..."}
        for when in ("pressed", "redrawn"):
            self.assertEqual(out[when], {"A": busy, "B": busy}, when)
        self.assertEqual(out["posts"], [{"action": "done", "id": "A"}, {"action": "snooze", "id": "B"}])
        conflict = {"disabled": [False, False], "busy": "false", "gone": False, "said": "hot.md changed while saving"}
        saved = {"disabled": [True, True], "busy": "false", "gone": True, "said": ""}
        for when in ("answered", "after"):
            self.assertEqual(out[when], {"A": conflict, "B": saved}, when)
        self.assertEqual(out["back"]["B"], {"disabled": [False, False], "busy": "false", "gone": False, "said": ""})
        self.assertEqual(out["again"]["A"], busy)  # pressed again: its reason replaced by the press
        self.assertEqual(out["posts2"], 3)


class CardMarkupTest(Base):
    def test_each_item_has_its_said_line_with_the_busy_word(self):
        d = self.s.current(FRI, [], model_up=False)
        html = self.s.card(d)
        for it in d["items"]:
            self.assertIn(f'data-sg-said="{it["id"]}" data-busy="{SHIPPED["suggest"]["words"]["busy"]}"', html)


class ConfigTest(unittest.TestCase):
    def test_defaults_carry_the_same_keys(self):
        d = json.loads((Path(conf.DEFAULT).with_name("config_defaults.json")).read_text(encoding="utf-8"))["suggest"]
        self.assertEqual({k for k in d if not k.startswith("_")}, {k for k in SHIPPED["suggest"] if not k.startswith("_")})


if __name__ == "__main__":
    unittest.main()
