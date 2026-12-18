"""scripts/vault_distil.py on a throwaway fixture vault, with a fake model: never the real vault,
never Ollama. Every name in here is invented."""
import contextlib
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vault_distil as vd  # noqa: E402

CFG = vd.CFG
NOW = dt.datetime(2026, 12, 2, 21, 43)
TODAY = NOW.strftime(CFG["date_format"])


def note(name, body, protection=None, aliases=None, updated="2026-11-01"):
    fm = [f"name: {name}", "description: fixture", f"updated: {updated}"]
    if aliases:
        fm.append(f"aliases: [{', '.join(aliases)}]")
    if protection:
        fm.append(f"protection: {protection}")
    return "\n".join(["---", *fm, "---", "", f"# {name}", "", body, ""])


ROOT, PROJ = CFG["target_roots"][0], CFG["target_roots"][0] + "/Projects"
LOG_ROOT = CFG["log_roots"][0]
ATLAS = {
    f"{PROJ}/Hackathon/Rover validation data.md":
        note("Rover validation data", "Validation cases for the rover demo.", "open", ["Rovernet"]),
    f"{PROJ}/Kiln/Kiln Controller.md":
        note("Kiln Controller", "Firmware for the kiln.\n\n## Updates\n- 2026-11-20: old line ([[x]])\n\n## Parts\nThermocouple.",
             "append"),
    f"{ROOT}/People/Quillon Marsh.md": note("Quillon Marsh", "Lab partner.", "locked"),
    f"{ROOT}/Clubs/Glider Club.md": note("Glider Club", "Weekend flying."),  # no protection = locked
}
LOG_BODY = ("Rebuilt the Rovernet demo today: public demo case 240 rebuilt READY and 4 push points capped. "
            "The Kiln Controller now holds 950 degrees for an hour. Quillon Marsh joined the Glider Club. "
            "We also talked a lot about the Ferrofluid Clock idea, which has no note yet.")
LOG = f"{LOG_ROOT}/2026-12/2026-12-02 claude hub.md"
HANDOFF = CFG["handoff"].format(date=TODAY)
HANDOFF_TEXT = "\n".join(["---", "name: h", "description: d", "updated: 2026-12-02", "protection: append",
                          "---", "", "# Handoff", "", CFG["handoff_section"], "- 09:00 [claude] earlier line", ""])


def ids(user):
    """name -> N-id from the prompt's KNOWN NOTES list."""
    out = {}
    for m in re.finditer(r"^(N\d+): (.+)$", user, re.M):
        for n in m.group(2).split("; "):
            out[n] = m.group(1)
    return out


class Fake:
    """A model that answers from a script of (note name, text, quote[, sensitive])."""

    def __init__(self, facts, subjects=(), raise_exc=None):
        self.facts, self.subjects, self.raise_exc, self.calls = facts, list(subjects), raise_exc, 0

    def __call__(self, system, user):
        self.calls += 1
        if self.raise_exc:
            raise self.raise_exc
        nid = ids(user)
        facts = []
        for f in self.facts:
            name, text, quote = f[:3]
            facts.append({"log": "L1", "note": nid.get(name, "N99"), "text": text, "quote": quote,
                          "sensitive": f[3] if len(f) > 3 else False})
        return json.dumps({"facts": facts, "new_subjects": self.subjects})


GOOD = ("Rovernet", "public demo case 240 rebuilt READY; 4 push points capped",
        "public demo case 240 rebuilt READY")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="distil-"))
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state" / "distil.json"
        for rel, text in {**ATLAS, LOG: note("2026-12-02 claude hub", LOG_BODY), HANDOFF: HANDOFF_TEXT}.items():
            p = self.vault / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="")
        (self.vault / ".obsidian").mkdir()
        (self.vault / ".obsidian" / "workspace.md").write_text("Rovernet", encoding="utf-8")
        stamp = NOW.timestamp() - 3600
        os.utime(self.vault / LOG, (stamp, stamp))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def text(self, rel):
        return (self.vault / rel).read_text(encoding="utf-8")

    def go(self, fake, **kw):
        kw.setdefault("apply", True)
        return vd.run(self.vault, ask=fake, fallback=False, now=NOW, state_file=self.state,
                      lock=contextlib.nullcontext(), say=lambda *_: None, **kw)


class Routing(Base):
    def test_alias_routes_to_the_note(self):
        res = self.go(Fake([GOOD]))
        rover = self.text(f"{PROJ}/Hackathon/Rover validation data.md")
        self.assertIn("- 2026-12-02: public demo case 240 rebuilt READY; 4 push points capped "
                      "([[2026-12-02 claude hub]])", rover)
        self.assertEqual(res["written"], 1)
        self.assertEqual(res["changed"], [f"{PROJ}/Hackathon/Rover validation data.md"])

    def test_note_not_in_candidates_is_dropped(self):
        res = self.go(Fake([("Nowhere", "public demo case 240 rebuilt READY", "public demo case 240 rebuilt READY")]))
        self.assertEqual(res["written"], 0)
        self.assertEqual(res["unsupported"], 1)

    def test_new_subject_is_suggested_not_created(self):
        before = sorted(p for p in self.vault.rglob("*.md"))
        res = self.go(Fake([], subjects=["Ferrofluid Clock", "Kiln Controller"]))
        self.assertEqual(res["suggested"], ["Ferrofluid Clock"])  # a known note is not suggested
        self.assertEqual(sorted(p for p in self.vault.rglob("*.md")), before)
        self.assertIn("Ferrofluid Clock", self.text(HANDOFF))

    def test_obsidian_folder_never_read_or_written(self):
        self.go(Fake([GOOD]))
        self.assertEqual((self.vault / ".obsidian" / "workspace.md").read_text(encoding="utf-8"), "Rovernet")


class AppendOnly(Base):
    def test_existing_text_kept_and_line_lands_in_section(self):
        kiln = f"{PROJ}/Kiln/Kiln Controller.md"
        old = self.text(kiln)
        self.go(Fake([("Kiln Controller", "holds 950 degrees for an hour", "holds 950 degrees for an hour")]))
        new = self.text(kiln)
        line = "- 2026-12-02: holds 950 degrees for an hour ([[2026-12-02 claude hub]])"
        self.assertEqual(new.replace(line + "\n", ""), old)  # only the one line was added
        self.assertLess(new.index("old line"), new.index(line))
        self.assertLess(new.index(line), new.index("## Parts"))

    def test_section_created_when_missing_and_rerun_adds_nothing(self):
        rover = f"{PROJ}/Hackathon/Rover validation data.md"
        old = self.text(rover)
        self.go(Fake([GOOD]))
        once = self.text(rover)
        self.assertIn(CFG["section"], once)
        self.assertTrue(once.startswith(old.rstrip("\n").replace("2026-11-01", TODAY)))
        self.state.unlink()
        self.go(Fake([GOOD]))
        self.assertEqual(self.text(rover), once)


class Protection(Base):
    def test_locked_and_missing_are_not_written(self):
        locked = [f"{ROOT}/People/Quillon Marsh.md", f"{ROOT}/Clubs/Glider Club.md"]
        before = {r: self.text(r) for r in locked}
        res = self.go(Fake([("Quillon Marsh", "Quillon Marsh joined the Glider Club", "Quillon Marsh joined the Glider Club"),
                            ("Glider Club", "Quillon Marsh joined the Glider Club", "Quillon Marsh joined the Glider Club")]))
        for r in locked:
            self.assertEqual(self.text(r), before[r])
        self.assertEqual(sum(res["locked"].values()), 2)
        self.assertIn("skipped 2 locked", self.text(HANDOFF))

    def test_open_bumps_updated_append_does_not(self):
        self.go(Fake([GOOD, ("Kiln Controller", "holds 950 degrees for an hour", "holds 950 degrees for an hour")]))
        self.assertIn(f"updated: {TODAY}", self.text(f"{PROJ}/Hackathon/Rover validation data.md"))
        self.assertIn("updated: 2026-11-01", self.text(f"{PROJ}/Kiln/Kiln Controller.md"))

    def test_add_lines_refuses_unwritable_text(self):
        t = note("X", "body", "locked")
        self.assertEqual(vd.add_lines(t, ["- new"], TODAY), t)
        self.assertEqual(vd.add_lines(note("X", "body"), ["- new"], TODAY), note("X", "body"))


class NoInvent(Base):
    def test_unsupported_lines_are_dropped(self):
        res = self.go(Fake([
            ("Rovernet", "public demo case 241 rebuilt READY", "public demo case 240 rebuilt READY"),  # number not in log
            ("Rovernet", "demo shipped to customers", "the demo shipped to all customers"),  # quote not in log
            ("Rovernet", "funding approved by the board", "public demo case 240 rebuilt READY"),  # words not in log
            GOOD,
        ]))
        self.assertEqual(res["unsupported"], 3)
        self.assertEqual(res["written"], 1)
        rover = self.text(f"{PROJ}/Hackathon/Rover validation data.md")
        self.assertNotIn("241", rover)
        self.assertNotIn("customers", rover)
        self.assertNotIn("funding", rover)

    def test_sensitive_is_skipped(self):
        res = self.go(Fake([GOOD[:3] + (True,)]))
        self.assertEqual((res["sensitive"], res["written"]), (1, 0))


class DryRunAndState(Base):
    def test_dry_run_writes_nothing(self):
        before = {p: p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}
        res = self.go(Fake([GOOD]), apply=False)
        self.assertEqual(len(res["planned"]), 1)
        self.assertEqual({p: p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}, before)
        self.assertFalse(self.state.exists())

    def test_state_not_advanced_when_model_fails(self):
        res = self.go(Fake([GOOD], raise_exc=TimeoutError("no server")))
        self.assertIsNotNone(res["failed"])
        self.assertFalse(self.state.exists())

    def test_state_advances_on_success_and_log_is_not_read_twice(self):
        self.go(Fake([GOOD]))
        st = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(st["last_success"], NOW.isoformat(timespec="seconds"))
        self.assertIn(LOG, st["read"])
        again = Fake([GOOD])
        res = vd.run(self.vault, ask=again, fallback=False, now=NOW + dt.timedelta(minutes=1),
                     state_file=self.state, lock=contextlib.nullcontext(), say=lambda *_: None)
        self.assertEqual((again.calls, res["logs"]), (0, 0))

    def test_unparseable_reply_leaves_logs_pending(self):
        res = self.go(lambda s, u: "not json")
        self.assertIn(LOG, res["left"])
        st = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn(LOG, st["pending"])
        self.assertNotIn(LOG, st["read"])

    def test_first_run_reads_only_the_last_day(self):
        old = NOW.timestamp() - (CFG["first_run_days"] + 1) * 86400
        os.utime(self.vault / LOG, (old, old))
        os.utime(self.vault / HANDOFF, (old, old))
        fake = Fake([GOOD])
        res = self.go(fake)
        self.assertEqual((fake.calls, res["logs"]), (0, 0))

    def test_first_run_baselines_older_dated_logs_touched_today(self):
        old = f"{LOG_ROOT}/2026-11/2026-11-20 old chat.md"
        (self.vault / old).parent.mkdir(parents=True, exist_ok=True)
        (self.vault / old).write_text(note("old chat", LOG_BODY), encoding="utf-8")  # mtime: now
        res = self.go(Fake([GOOD]))
        self.assertNotIn(old, res["left"])
        st = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn(old, st["read"])  # recorded as seen, not read
        self.assertEqual(res["logs"], 2)  # the dated log and today's handoff

    def test_cap_leaves_the_rest_for_next_night(self):
        cfg = dict(CFG, max_logs_per_night=1)
        res = vd.run(self.vault, ask=Fake([]), fallback=False, now=NOW, state_file=self.state,
                     lock=contextlib.nullcontext(), cfg=cfg, say=lambda *_: None)
        self.assertEqual(res["logs"], 1)
        self.assertEqual(len(res["left"]), 1)


class Parse(unittest.TestCase):
    def test_cut_off_reply_keeps_complete_facts(self):
        reply = ('{"facts": [{"log": "L1", "note": "N1", "text": "a {b} \\"c\\"", "quote": "q", "sensitive": false},'
                 ' {"log": "L1", "note": "N2", "text": "cut off he')
        data = vd.parse(reply)
        self.assertEqual([f["note"] for f in data["facts"]], ["N1"])
        self.assertIsNone(vd.parse("no json here"))

    def test_coursework_notes_are_never_targets(self):
        notes = [f"{ROOT}/Academic/M/Coursework.md", f"{ROOT}/Academic/M/Coursework/Coursework.md",
                 f"{ROOT}/Academic/M/Topic.md"]
        texts = {r: note("x", "y", "open") for r in notes}
        self.assertEqual(list(vd.targets(Path("."), notes, texts)), [f"{ROOT}/Academic/M/Topic.md"])


class Helpers(Base):
    """The pieces `run` is built from, called directly on the fixture vault."""

    def prep(self):
        notes = vd.all_notes(self.vault)
        texts: dict = {}
        tgts = vd.targets(self.vault, notes, texts, CFG)
        logs = vd.select_logs(self.vault, notes, {}, NOW, CFG, {})
        stems = vd.Counter(r.rsplit("/", 1)[-1][:-3] for r in notes)
        return tgts, texts, logs, stems

    def res(self):
        return {"logs": 0, "planned": [], "written": 0, "changed": [], "locked": vd.Counter(),
                "sensitive": 0, "unsupported": 0, "suggested": [], "failed": None, "left": [],
                "commit": "none", "fallback_calls": 0}

    def test_plan_batches_plans_facts_without_writing(self):
        tgts, texts, logs, stems = self.prep()
        res = self.res()
        before = self.text(f"{PROJ}/Hackathon/Rover validation data.md")
        read_ok, suggested = vd._plan_batches(logs, tgts, texts, stems, Fake([GOOD], subjects=["Ferrofluid Clock"]),
                                              False, CFG, NOW, time.monotonic(), res)
        self.assertEqual(len(read_ok), len(logs))
        self.assertEqual(suggested, ["Ferrofluid Clock"])
        self.assertEqual([p["source"] for p in res["planned"]], [LOG])
        self.assertEqual(res["logs"], len(logs))
        self.assertEqual(self.text(f"{PROJ}/Hackathon/Rover validation data.md"), before)

    def test_plan_batches_stops_and_keeps_logs_when_the_model_raises(self):
        tgts, texts, logs, stems = self.prep()
        res = self.res()
        read_ok, _ = vd._plan_batches(logs, tgts, texts, stems, Fake([], raise_exc=RuntimeError("down")),
                                      False, CFG, NOW, time.monotonic(), res)
        self.assertEqual(read_ok, [])
        self.assertIn("RuntimeError: down", res["failed"])
        self.assertEqual(res["left"], [x["rel"] for x in logs])

    def test_plan_fact_counts_rejections(self):
        tgts, texts, logs, stems = self.prep()
        src = logs[0]
        cands = [f"{PROJ}/Hackathon/Rover validation data.md", f"{ROOT}/People/Quillon Marsh.md"]
        res, per = self.res(), vd.Counter()
        quote = "public demo case 240 rebuilt READY"
        vd._plan_fact("junk", [src], cands, stems, texts, per, res, CFG)  # not a dict: ignored
        vd._plan_fact({"log": "L9", "note": "N1", "text": quote, "quote": quote}, [src], cands, stems, texts, per, res, CFG)
        vd._plan_fact({"log": "L1", "note": "N1", "text": quote, "quote": quote, "sensitive": True}, [src], cands, stems, texts, per, res, CFG)
        vd._plan_fact({"log": "L1", "note": "N1", "text": "invented claim", "quote": "not in the log"}, [src], cands, stems, texts, per, res, CFG)
        vd._plan_fact({"log": "L1", "note": "N2", "text": quote, "quote": quote}, [src], cands, stems, texts, per, res, CFG)
        self.assertEqual((res["unsupported"], res["sensitive"], len(res["planned"])), (2, 1, 0))
        self.assertEqual(sum(res["locked"].values()), 1)
        vd._plan_fact({"log": "L1", "note": "N1", "text": quote, "quote": quote}, [src], cands, stems, texts, per, res, CFG)
        vd._plan_fact({"log": "L1", "note": "N1", "text": quote, "quote": quote}, [src], cands, stems, texts, per, res, CFG)
        self.assertEqual(len(res["planned"]), 1)  # the repeat is dropped

    def test_write_vault_writes_note_and_handoff_and_reports(self):
        rover = f"{PROJ}/Hackathon/Rover validation data.md"
        res = self.res()
        res["logs"] = 1
        line = "- 2026-12-02: a fixture fact ([[x]])"
        handoff_hash = vd._write_vault(self.vault, {rover: [line]}, [], [], res, NOW, TODAY,
                                       contextlib.nullcontext(), False, lambda *_: None, CFG)
        self.assertIsNone(handoff_hash)
        self.assertEqual((res["written"], res["changed"]), (1, [rover]))
        self.assertIn(line, self.text(rover))
        self.assertIn(res["report"], self.text(HANDOFF))

    def test_save_state_records_read_logs_and_pending(self):
        res = self.res()
        res["left"] = ["b.md", "a.md", "a.md"]
        vd._save_state(self.state, {"read": {"old.md": "h0"}}, {"base.md": "hb"},
                       [{"rel": "x.md", "hash": "h1"}], "hh", "H.md", res, NOW)
        data = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(data["read"], {"old.md": "h0", "base.md": "hb", "x.md": "h1", "H.md": "hh"})
        self.assertEqual(data["pending"], ["a.md", "b.md"])


class Fallback(unittest.TestCase):
    def test_off_by_default(self):
        self.assertEqual(vd.fallback_allowed(dict(CFG, claude_fallback=dict(CFG["claude_fallback"], on=False))),
                         "off in config")


if __name__ == "__main__":
    unittest.main()
