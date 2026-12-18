"""python -m tutor <command>

  ingest [--dry]          read the KEATS inbox folders, write tutor notes and topic maps
  topics MODULE           print a module's topic map (name, code or alias words)
  cards MODULE            make cards from every vault note of a module (changed notes only)
  cards --note PATH       cards from one study note, in the vault or not (read only), into the
        --deck NAME       deck NAME under the tutor's deck; its own self-check questions kept
                          (tutor/note_cards.py); not on battery, with the shared GPU lease
  anki-sync [MODULE]      write the Anki TSV per module; with AnkiConnect, add/update the
                          cards and read the review stats (weak topics) back
  explain MODULE TOPIC    the tutor's lesson on a topic, from the vault (part 3; also a chat tool)
  quiz MODULE [TOPIC]     a short check from the cards, weak topics first
  weak MODULE             what the Anki stats say he keeps losing
  exam MODULE [TOPIC]     an exam-style problem in the coursework / past-paper style
  mark MODULE ANSWER      mark his answer to the open quiz or exam question
  progress [MODULE]       where he is per module: lectures read vs on KEATS, topics and
                          Anki mastery, weak topics, coursework deadlines, what to study
                          next -- into the vault's study progress note and the hub table
  consult QUESTION...     the tutor's opinion for another agent (part 5): answer, confidence,
  [--module M] [--json]   sources, caveats, who answered -- grounded in the vault, recorded in
  [--notes-only]          the Don area. --json prints the structured opinion. Exit 1 = no answer.
                          --notes-only: no model call, the matching lines of the notes (not recorded).
  dive [--module M]       the daily dive (tutor/dive.py): a few open prompts, a countdown on each, one
  [--status]              answer each, marked straight away from the notes; deeper answers score
                          more. One scored dive a day. --status: where today's stands, no prompt.
  session MODULE          one study block (tutor/session.py): a faded worked example, an
  [--week N]              interleaved set, a teach-back; every answer marked at once, part by
                          part, from the notes; slips appended to the error log in the Don area.
  classroom MODULE        a classroom lesson (tutor/classroom.py): the teacher explains a week's
  [--week N]              material step by step, the working shown and the file named; classmates
  [--topic WORDS]         ask the basic question and the exam twist (answer them yourself first if
                          you like); one check per step marked at once, slips to the error log;
                          a recap and 3 things to revise into the module's lessons note.
  mock MODULE             a timed 30-45 minute paper from the module's real exam material and taught
  [--minutes N]           weeks only (tutor/mock.py); marked part by part, mistakes into the error log,
  [--status]              the score into progress. --status: next mock day, last score, verdict; no model.
  drill MODULE [--week N] a code drill (tutor/drill.py): a snippet with one planted bug, or a half-written
  [--submit FILE|-]       function; --submit runs his code against hidden tests in a temp folder.
  study [--module M]      study mode (tutor/study.py): the page he has open explained step by step from his
  [--file PATH --page N]  notes (about it, each method in numbered steps, a worked example, check-yourself
  [--follow]              questions marked part by part at once); without --file, the PDF or note in front.
                          --follow: the window in front's title, read every few seconds; a new page is explained.
  learned [--days N]      the weekly report of the local model's corrected answers: top failure
                          reasons per job and model (tutor/learn.py). Reads only, no model call.

Every job first reads the rules note in the Don area (tutor/rules.py,
tutor.json "rules"): its text goes into the model prompts, its Exams table
scopes Anki and the quizzes. A module whose cards never reached Anki is
synced first; `cards` ends with an anki-sync; ingest and cards take the
local-model lock; each batch job writes one line in the day's Handoff note.

Every command takes --vault PATH and --state DIR (the old private state
folder, read until its files are moved into the vault). Every vault write is
committed in the vault's own git repo, only the files written.
--dry scans and matches only: no model call, nothing written.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import anki, cards, conf, don, ingest, note_cards, progress, rules, topics
from .conf import CONFIG

CHAT_COMMANDS = ("explain", "quiz", "weak", "exam", "mark")


def _paths(a) -> conf.Paths:
    p = conf.paths() if not (a.vault and a.state) else None
    vault = a.vault or p.vault
    state = a.state or p.state
    shared = p.shared_inboxes if p else []
    return conf.Paths(vault=vault, state=state, shared_inboxes=shared)


def _module(paths, text):
    modules = conf.modules(paths)
    module = conf.find_module(text, modules)
    if module is None:
        print(CONFIG["say"]["no_module"].format(text=text, modules=", ".join(m.title for m in modules) or "-"))
    return module


def _anki_word(slug: str, out: dict) -> str:
    h = CONFIG["rules"]["handoff"]
    if not CONFIG["anki"]["connect"]["enabled"]:
        return h["anki_off"]
    return h["synced"] if slug in out.get("synced", {}) else h["unsynced"]


def _sync(paths, modules, client, learner_core, say=print, commit=True) -> dict:
    """anki-sync for `modules` (None: every one); a module whose cards
    didn't reach Anki is recorded as unsynced, one that did is cleared.
    commit=False leaves the files in out["touched"] for the caller's commit."""
    out = anki.run(paths, modules, client=client, learner_core=learner_core, say=say)
    touched = list(out["touched"])
    if rules.on("sync_after_cards") and CONFIG["anki"]["connect"]["enabled"]:
        missed = [slug for slug in out["decks"] if slug not in out["synced"]]
        changed = rules.mark_synced(paths, list(out["synced"]), missed)
        if changed:
            touched.append(changed)
    out["touched"] = touched
    if commit:
        don.commit(paths, touched, "anki", say=say)
    return out


def _sync_pending(paths, client, learner_core, say=print) -> None:
    """The modules left unsynced last time, synced before this job when
    AnkiConnect answers."""
    c = CONFIG["rules"]["sync_after_cards"]
    if not rules.on("sync_after_cards") or not CONFIG["anki"]["connect"]["enabled"]:
        return
    slugs = rules.pending(paths)
    if not slugs:
        return
    client = client or anki.Connect()
    ok, _why = client.reachable()
    if not ok:
        say(c["say_still"].format(n=len(slugs)))
        return
    say(c["say_pending"].format(n=len(slugs)))
    mods = [m for m in conf.modules(paths) if m.slug in slugs]
    decks = [d for d in note_cards.known(paths) if note_cards.pending_key(d) in slugs]
    gone = [s for s in slugs if s not in {m.slug for m in mods} | {note_cards.pending_key(d) for d in decks}]
    if gone:
        rules.mark_synced(paths, gone, [])
    if mods:
        _sync(paths, mods, client, learner_core, say=say)
    for d in decks:
        result = note_cards.sync(paths, d, client, say=say)
        touched = result["touched"] + [f for f in [note_cards.record_sync(paths, d, result)] if f]
        don.commit(paths, touched, "anki", say=say)


def main(argv=None, anki_client=None, calls=None, learner_core=None, checks=None, power=None, lease=None) -> int:
    """`power`, `lease` (tests): the battery reading and the GPU lease for cards --note (note_cards.guarded)."""
    ap = argparse.ArgumentParser(prog="python -m tutor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("ingest", "topics", "cards", "anki-sync", "progress", "consult", "learned", "dive", "session", "classroom", "mock", "drill", "study") + CHAT_COMMANDS:
        s = sub.add_parser(name)
        s.add_argument("--vault", default=None)
        s.add_argument("--state", default=None)
        if name == "ingest":
            s.add_argument("--dry", action="store_true")
        elif name == "consult":
            s.add_argument("question", nargs="+")
            s.add_argument("--module", default="")
            s.add_argument("--json", action="store_true")
            s.add_argument("--notes-only", action="store_true")
        elif name == "session":
            s.add_argument("module")
            s.add_argument("--week", type=int, default=None)
        elif name == "classroom":
            s.add_argument("module")
            s.add_argument("--week", type=int, default=None)
            s.add_argument("--topic", nargs="+", default=None)
        elif name == "learned":
            s.add_argument("--days", type=int, default=None)
        elif name == "mock":
            s.add_argument("module", nargs="?", default="")
            s.add_argument("--minutes", type=int, default=None)
            s.add_argument("--status", action="store_true")
        elif name == "drill":
            s.add_argument("module")
            s.add_argument("--week", type=int, default=None)
            s.add_argument("--submit", default=None)
        elif name == "study":
            s.add_argument("--module", default="")
            s.add_argument("--file", default=None)
            s.add_argument("--page", type=int, default=None)
            s.add_argument("--follow", action="store_true")
        elif name == "dive":
            s.add_argument("--module", default="")
            s.add_argument("--status", action="store_true")
        elif name in ("anki-sync", "progress"):
            s.add_argument("module", nargs="?", default=None)
        elif name == "cards":
            s.add_argument("module", nargs="?", default=None)
            s.add_argument("--note", default=None)
            s.add_argument("--deck", default=None)
        else:
            s.add_argument("module")
        if name in ("explain", "mark"):
            s.add_argument("text", nargs="+")
        elif name in ("quiz", "exam"):
            s.add_argument("text", nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "cards" and not (a.note or a.module):
        ap.error(CONFIG["cards"]["note"]["say"]["no_target"].format(**don.ctx()))
    if a.cmd == "cards" and a.note and not (a.deck or "").strip():
        ap.error(CONFIG["cards"]["note"]["say"]["no_deck"].format(**don.ctx()))
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    paths = _paths(a)
    if a.cmd == "learned":  # a read of the corrections store: no rules, no sync, no lock
        from . import learn
        print(learn.render_report(learn.report(paths, a.days)))
        return 0
    rules.load(paths, say=lambda line: print(line, file=sys.stderr))  # a log line, never in the output
    if a.cmd not in CONFIG["rules"]["sync_after_cards"]["not_before"] and not getattr(a, "dry", False):
        _sync_pending(paths, anki_client, learner_core)
    try:
        with rules.batch_lock(paths, a.cmd):
            if a.cmd == "cards" and a.note:
                return _note_cards(a, paths, anki_client, calls, checks, power, lease)
            return _run(a, paths, anki_client, calls, learner_core, checks)
    except rules.Busy as busy:
        print(busy.line)
        rules.handoff(paths, "busy", command=a.cmd)
        return 1


def _note_cards(a, paths, anki_client, calls, checks, power, lease) -> int:
    """cards --note: one study note's cards, synced like a module's; the
    battery rule and the GPU lease first (note_cards.guarded)."""
    title = note_cards.deck(a.deck, a.note).title
    try:
        with note_cards.guarded(title, power=power, lease=lease):
            moved = don.migrate(paths)
            if moved:
                don.commit(paths, moved, "migrate")
            rules.check_kinds()
            out = note_cards.run(paths, a.note, a.deck, calls=calls, checks=checks)
    except note_cards.Refused as refused:
        print(refused.line)
        return 1
    if out is None:
        return 1
    module, touched = out["module"], list(out["touched"])
    h = CONFIG["rules"]["handoff"]
    word = h["not_synced"]
    if rules.on("sync_after_cards") and out["cards"]:
        result = note_cards.sync(paths, module, anki_client)
        touched += [f for f in result["touched"] + [note_cards.record_sync(paths, module, result)]
                    if f and f not in touched]
        word = h["anki_off"] if not CONFIG["anki"]["connect"]["enabled"]             else h["synced"] if result["synced"] is not None else h["unsynced"]
    don.commit(paths, touched, "cards", module)  # one job, one commit
    rules.handoff(paths, "cards", module=module.title, cards=len(out["cards"]), made=len(out["made"]),
                  held=len(out["held"]), synced=word)
    return 1 if out["failed"] and not out["cards"] else 0


def _say_err(line):
    print(line, file=sys.stderr)


def _consult(a, paths, calls):
    """The specialist's opinion for another agent: synchronous, recorded in the vault,
    never a failure for the caller -- an answer it couldn't give is said in the result."""
    from . import consult
    if a.notes_only:  # the quick path: no model, nothing recorded (it is not an opinion)
        result = consult.from_notes(paths, " ".join(a.question), a.module)
    else:
        result = consult.consult(paths, " ".join(a.question), a.module, calls=calls)
        if consult.answered(result):
            try:
                rec = consult.record(paths, result, say=_say_err)
                don.commit(paths, rec["touched"], "consult", say=_say_err)
            except Exception as exc:  # noqa: BLE001 -- the opinion stands even when the vault write doesn't
                print(CONFIG["say"]["not_committed"].format(why=exc), file=sys.stderr)
    print(json.dumps(result, ensure_ascii=False) if a.json else consult.render(result))
    return 0 if consult.answered(result) else 1


def _session(a, paths, calls):
    """A study session: interactive, marked answer by answer; slips go to the error log."""
    from . import session
    module = _module(paths, a.module)
    return 1 if module is None else session.run_cli(paths, module, a.week, calls=calls)


def _classroom(a, paths, calls):
    """A classroom lesson: steps, classmates' questions, a check marked after each step."""
    from . import classroom
    module = _module(paths, a.module)
    if module is None:
        return 1
    return classroom.run_cli(paths, module, a.week, " ".join(a.topic or []), calls=calls)


def _mock(a, paths, calls):
    from . import mock
    return mock.run_cli(paths, a.module, a.minutes, a.status, calls=calls)


def _drill(a, paths, calls):
    from . import drill
    return drill.run_cli(paths, a.module, a.week, a.submit, calls=calls)


def _study(a, paths, calls, learner_core):
    """Study mode: the page he is on, explained from his notes; its own file in the Don area."""
    from . import study
    return study.run_cli(paths, a.module, a.file, a.page, a.follow, calls=calls, core=learner_core)


def _dive(a, paths, calls, learner_core):
    """The daily dive: interactive, marked answer by answer; its own file in the Don area."""
    from . import dive
    return dive.run_cli(paths, a.module, status_only=a.status, calls=calls, core=learner_core)


def _chat(a, paths, calls):
    """The chat tools, from the command line: the same functions Denisse calls,
    a Claude job waited for rather than handed to the tray."""
    from . import chat
    chat.PATHS, chat.BACKGROUND = paths, False
    if calls:
        chat.CALLS = calls
    text = " ".join(getattr(a, "text", []) or [])
    fn = {"explain": lambda: chat.explain(text, a.module), "quiz": lambda: chat.quiz(a.module, text),
          "weak": lambda: chat.weak_topics(a.module), "exam": lambda: chat.exam_question(a.module, text),
          "mark": lambda: chat.mark_answer(text, a.module)}[a.cmd]
    print(fn())
    return 0


def _migrate(paths):
    moved = don.migrate(paths)
    if moved:
        don.commit(paths, moved, "migrate")


def _ingest(a, paths, calls):
    if not a.dry:
        _migrate(paths)
    out = ingest.run(paths, call=(calls or {}).get("local"), apply=not a.dry)
    don.commit(paths, out["touched"], "ingest")
    if not a.dry:
        rules.handoff(paths, "ingest", notes=len(out["notes"]), incomplete=len(out["incomplete"]),
                      unchanged=len(out["unchanged"]), failed=len(out["failed"]))
    return 1 if out["failed"] else 0


def _topics(a, paths):
    module = _module(paths, a.module)
    if module is None:
        return 1
    topic_map = topics.load(paths, module)
    if topic_map is None:
        print(CONFIG["say"]["no_topics"].format(module=module.title))
        return 1
    print(json.dumps(topic_map, indent=2, ensure_ascii=False))
    return 0


def _cards(a, paths, anki_client, calls, learner_core, checks):
    module = _module(paths, a.module)
    if module is None:
        return 1
    rules.check_kinds()
    out = cards.run(paths, module, calls=calls, checks=checks)
    synced, touched = {}, list(out["touched"])
    if rules.on("sync_after_cards") and out["cards"]:
        synced = _sync(paths, [module], anki_client, learner_core, commit=False)
        touched += [f for f in synced["touched"] if f not in touched]
    don.commit(paths, touched, "cards", module)  # one job, one commit
    rules.handoff(paths, "cards", module=module.title, cards=len(out["cards"]), made=len(out["made"]),
                  held=len(out["held"]), synced=_anki_word(module.slug, synced) if synced
                  else CONFIG["rules"]["handoff"]["not_synced"])
    return 1 if out["failed"] and not out["cards"] else 0


def _progress(paths, modules, learner_core):
    out = progress.run(paths, modules, learner_core=learner_core)
    don.commit(paths, out["touched"], "progress")
    rules.handoff(paths, "progress", n=len(out["records"]))
    return 0


def _anki_sync(paths, modules, anki_client, learner_core):
    out = _sync(paths, modules, anki_client, learner_core)
    h = CONFIG["rules"]["handoff"]
    rules.handoff(paths, "anki-sync",
                  modules=CONFIG["note"]["list_sep"].join(m.title for m in modules) if modules else h["all_modules"],
                  added=sum(v["added"] for v in out["synced"].values()),
                  updated=sum(v["updated"] for v in out["synced"].values()),
                  suspended=sum(v["suspended"] for v in out["scoped"].values()),
                  unsuspended=sum(v["unsuspended"] for v in out["scoped"].values()),
                  synced=h["anki_off"] if not CONFIG["anki"]["connect"]["enabled"]
                  else h["synced"] if out["reachable"] else h["unsynced"])
    return 0


def _run(a, paths, anki_client, calls, learner_core, checks) -> int:
    """Dispatch one subcommand to its helper; the rest (cards, progress, anki-sync)
    migrate the Don area first, and progress / anki-sync may be scoped to a module."""
    early = {"consult": lambda: _consult(a, paths, calls), "session": lambda: _session(a, paths, calls),
             "classroom": lambda: _classroom(a, paths, calls), "mock": lambda: _mock(a, paths, calls),
             "drill": lambda: _drill(a, paths, calls), "study": lambda: _study(a, paths, calls, learner_core),
             "dive": lambda: _dive(a, paths, calls, learner_core), "ingest": lambda: _ingest(a, paths, calls),
             "topics": lambda: _topics(a, paths)}
    if a.cmd in early:
        return early[a.cmd]()
    if a.cmd in CHAT_COMMANDS:
        return _chat(a, paths, calls)
    _migrate(paths)
    if a.cmd == "cards":
        return _cards(a, paths, anki_client, calls, learner_core, checks)
    modules = None
    if a.module:
        module = _module(paths, a.module)
        if module is None:
            return 1
        modules = [module]
    if a.cmd == "progress":
        return _progress(paths, modules, learner_core)
    return _anki_sync(paths, modules, anki_client, learner_core)


if __name__ == "__main__":
    sys.exit(main())
