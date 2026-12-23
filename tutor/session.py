"""A study session: faded worked example, interleaved practice, teach-back, error log.

Chuen (16 Nov 2026): "are there better ways for Don to teach me other than Anki? -> yes".
python -m tutor session MODULE [--week N] is one study block, in the order of session.json "order":

    faded        a worked solution from the week's tutorial/lecture, then similar problems with the
                 last step blank, the last two blank, every step blank (faded.blanks). "stuck"
                 shows only the NEXT step and he carries on from the one after.
    interleave   short problems from different earlier weeks of the module, shuffled and without
                 their topic named, so he has to pick the method. Weeks he slipped in (the error
                 log) come up more often.
    teachback    one "explain X / why does step k work", marked against the notes' key points.

How he is taught (vault Atlas/Concepts/Learning): he tries first, is shown only the next step when
stuck, and every answer is marked right after he gives it, part by part -- never all at the end.

Grounding: the model writes each problem with, for every part, a quote from the week's material;
a part whose quote is not really in the material (cards.backed_by) is "uncovered": it is shown,
never marked and never logged, and the session says so. A week with no material gives no session.
Every part marked partial or wrong is appended to the error log (tutor/errorlog.py).

    material(paths, module, week)        the week's notes and tutorial files, each cited by name
    Faded(parts, blank)                  one problem's steps: which are shown, which are blank, the next one
    pick_weeks(cands, errors, n, rng)    the interleaved draw, weighted by the error log
    mark_parts(...)                      one answer's parts marked, each with its verdict and source
    run(paths, module, week, ...)        the session; run_cli is the command
"""
from __future__ import annotations

import datetime as dt
import os
import random
import re
import sys

from . import cards, conf, don, errorlog, extract, model, rules, sources
from .conf import CONFIG, Module, Paths
from .session_conf import S

_V = S["verdicts"]
_SAY = S["say"]
_P = S["prompt"]
_WEEK_DIR = re.compile(CONFIG["match"]["week_dir"])
UNCOVERED, UNMARKED = "uncovered", "unmarked"


class SessionError(ValueError):
    """Something he can be told in one line."""


class Quit(Exception):
    """He asked to stop (session.json faded.quit_replies, or the input ended)."""


# -- the week's material -------------------------------------------------------------------

def weeks_with_material(module: Module) -> list:
    out = []
    try:
        names = sorted(os.listdir(module.folder))
    except OSError:
        return out
    for name in names:
        m = _WEEK_DIR.match(name)
        full = os.path.join(module.folder, name)
        if m and os.path.isdir(full) and any(extract.wanted(f) and extract.kind(f) not in ("", "audio")
                                             for f in os.listdir(full)):
            out.append(int(m.group(1)))
    return sorted(out)


def _rank(name: str) -> int:
    first = S["material"]["first"]
    for i, key in enumerate(first):
        if re.search(CONFIG["paths"]["in_place"]["files"][key], name):
            return i
    return len(first)


def material(paths: Paths, module: Module, week: int, num_ctx: int | None = None) -> dict:
    """{text, files: [(name, text)]}: the files of the module's Week folder (notes, PDFs, slides),
    tutorial solutions and questions first, each capped, the whole capped to the chunk share."""
    folder = module.week_dir(week)
    found = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for fn in names:
        full = os.path.join(folder, fn)
        stem = os.path.splitext(fn)[0]
        kind = extract.kind(fn)
        if not os.path.isfile(full) or not extract.wanted(fn) or kind in ("", "audio") \
                or any(s in stem for s in S["material"]["skip_stems"]):
            continue
        if fn.lower().endswith(CONFIG["sources"]["note_ext"]):
            text = sources.frontmatter(sources._read(full))[1]
        else:
            text, _why = extract.read(full)
        text = (text or "").strip()
        if text:
            found.append((stem, text[:S["material"]["file_chars"]]))
    found.sort(key=lambda f: (_rank(f[0]), f[0]))
    limit = int(model.chunk_chars(num_ctx) * S["material"]["share"])
    parts = [CONFIG["teach"]["material_heading"].format(name=n) + "\n" + t for n, t in found]
    return {"text": "\n\n".join(parts)[:limit], "files": found}


def _source_of(quote, files: list) -> str:
    """The file whose text really holds the quote ('' when none does)."""
    return next((name for name, text in files if cards.backed_by(quote, text)), "")


def _clip(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


# -- writing problems ------------------------------------------------------------------------

def _ask(calls, system: str, user: str, schema: str, engine: str | None = None, job: str | None = None) -> dict:
    """One JSON call; `engine`/`job` (another mode reusing the marker, e.g. tutor/classroom.py) default to
    session.json's."""
    with model.job(job or S["job"]):
        return cards._ask(cards.engine_call(engine or S["engine"], calls), system, user, schema)


def _parts(raw, key: str, files: list, limit: int, text=None) -> list:
    out = []
    for p in raw if isinstance(raw, list) else []:
        if not isinstance(p, dict):
            continue
        shown = text(p) if text else _clip(p.get(key), limit)
        if not shown:
            continue
        source = _source_of(p.get("quote"), files)
        out.append({"text": _clip(shown, limit), "source": source, "grounded": bool(source)})
    return out


def _context(module: Module, week: int, mat: dict, **more) -> dict:
    return dict(don.ctx(module), code=module.code, week=week, text=mat["text"], **more)


def gen_faded(module: Module, week: int, mat: dict, calls=None) -> list:
    """[{problem, parts}] -- the sequence, one entry per stage of faded.blanks (fewer if the
    model wrote fewer usable problems). SessionError when the material gives none."""
    k = S["faded"]
    c = _context(module, week, mat, stages=len(k["blanks"]), min_steps=k["min_steps"], max_steps=k["max_steps"],
                 schema=_P["faded_schema"])
    data = _ask(calls, _P["system"].format(**c), _P["faded_user"].format(**c), _P["faded_schema"])
    out = []
    for stage in data.get("stages") or []:
        if not isinstance(stage, dict):
            continue
        steps = _parts(stage.get("steps"), "", mat["files"], S["chars"]["part"],
                       text=lambda p: S["step_text"].format(step=_clip(p.get("step"), S["chars"]["part"]),
                                                            result=_clip(p.get("result"), S["chars"]["part"]))
                       if _clip(p.get("step"), 1) else "")
        problem = _clip(stage.get("problem"), S["chars"]["problem"])
        if problem and len(steps) >= k["min_steps"]:
            out.append({"problem": problem, "parts": steps[:k["max_steps"]]})
    if not out or not any(p["grounded"] for s in out for p in s["parts"]):
        raise SessionError(_SAY["thin"].format(what="a worked example", **don.ctx(module), week=week))
    return out[:len(k["blanks"])]


def gen_problem(module: Module, week: int, mat: dict, kind: str, calls=None, asked=()) -> dict:
    """One problem with its reference parts: kind 'interleave' (a short problem, method unnamed)
    or 'teachback' (an explain / why-does-it-work prompt with its key points)."""
    k = S[kind]
    avoid = _P["avoid"].format(asked=_P["avoid_sep"].join(asked)) if asked else ""
    schema = _P["teach_schema" if kind == "teachback" else "problem_schema"]
    user = _P["teach_user" if kind == "teachback" else "problem_user"]
    c = _context(module, week, mat, min_parts=k["min_parts"], max_parts=k["max_parts"], avoid=avoid, schema=schema)
    data = _ask(calls, _P["system"].format(**c), user.format(**c), schema)
    problem = _clip(data.get("problem"), S["chars"]["problem"])
    parts = _parts(data.get("parts"), "part", mat["files"], S["chars"]["part"])
    if not problem or not any(p["grounded"] for p in parts):
        raise SessionError(_SAY["thin"].format(what=kind, **don.ctx(module), week=week))
    return {"problem": problem, "parts": parts[:k["max_parts"]], "week": week}


# -- the faded steps ----------------------------------------------------------------------------

class Faded:
    """One problem of the fading sequence. `blank` of its last steps are hidden (None: all of
    them). The steps shown come first; the hidden ones are worked through in order, and reveal()
    shows the current hidden step -- one step, never more -- and moves on to the next."""

    def __init__(self, problem: str, parts: list, blank):
        self.problem, self.parts = problem, parts
        n = len(parts)
        self.blank = n if blank is None else min(max(int(blank), 0), n)
        self.first_hidden = n - self.blank
        self.cursor = self.first_hidden

    def shown(self) -> list:
        return list(range(self.first_hidden))

    def hidden(self) -> list:
        return list(range(self.first_hidden, len(self.parts)))

    @property
    def done(self) -> bool:
        return self.cursor >= len(self.parts)

    def reveal(self) -> int | None:
        """The current hidden step's index, now shown to him; the next one becomes current."""
        if self.done:
            return None
        k = self.cursor
        self.cursor += 1
        return k

    def answered(self) -> int | None:
        """He answered the current hidden step himself: its index; the next one becomes current."""
        return self.reveal()


# -- marking -----------------------------------------------------------------------------------------

def _mistake(value) -> str:
    types = S["mistake_types"]
    want = str(value or "").strip().casefold()
    return next((t for t in types if t.casefold() == want), types[-1])


def mark_parts(module: Module, problem: str, parts: list, answer: str, calls=None,
               engine: str | None = None, job: str | None = None) -> list:
    """One result per part, in order: {part, state, mistake, comment, fix, source}, state being a
    verdict (right/partial/wrong), uncovered (the notes don't hold it: not marked) or unmarked
    (the marker gave none). Only grounded parts reach the model."""
    results = [{"part": p["text"], "state": UNCOVERED, "mistake": "", "comment": "", "fix": "", "source": p["source"]}
               for p in parts]
    live = [i for i, p in enumerate(parts) if p["grounded"]]
    if not live:
        return results
    c = don.ctx(module, types=", ".join(S["mistake_types"]), **_V)
    reference = "\n".join(_P["reference_line"].format(n=n, part=parts[i]["text"]) for n, i in enumerate(live, 1))
    try:
        data = _ask(calls, _P["mark_system"].format(**c),
                    _P["mark_user"].format(problem=problem, reference=reference,
                                           answer=_clip(answer, S["chars"]["answer"]) or "-", schema=_P["mark_schema"]),
                    _P["mark_schema"], engine, job)
    except Exception as exc:  # noqa: BLE001 -- his answer stands; it just is not marked
        for i in live:
            results[i].update(state=UNMARKED, comment=_clip(exc, S["chars"]["comment"]) or type(exc).__name__)
        return results
    verdicts = {}
    for r in data.get("parts") or []:
        if isinstance(r, dict) and str(r.get("n", "")).strip().isdigit():
            verdicts[int(r["n"])] = r
    words = {v.casefold(): v for v in _V.values()}
    for n, i in enumerate(live, 1):
        r = verdicts.get(n) or {}
        verdict = words.get(str(r.get("verdict") or "").strip().casefold())
        if verdict is None:
            results[i].update(state=UNMARKED)
            continue
        missed = verdict != _V["right"]
        results[i].update(state=verdict, mistake=_mistake(r.get("mistake_type")) if missed else "",
                          comment=_clip(r.get("comment"), S["chars"]["comment"]) if missed else "",
                          fix=_clip(r.get("fix"), S["chars"]["fix"]) if missed else "")
    return results


def _is(reply: str, words: list) -> bool:
    return reply.strip().casefold() in {w.casefold() for w in words}


# -- the interleaved draw -----------------------------------------------------------------------------

def pick_weeks(cands: list, errors: dict, n: int, rng) -> list:
    """`n` candidates [(module, week, weight scale)] drawn without repeat, weighted by
    base_weight + error_weight * the slips the error log holds for that week; shuffled. Fewer
    than n candidates: all of them."""
    k = S["interleave"]
    pool = list(cands)
    out = []
    while pool and len(out) < n:
        weights = [(k["base_weight"] + k["error_weight"] * errors.get((c[0].title.casefold(), c[1]), 0)) * c[2] for c in pool]
        at = rng.choices(range(len(pool)), weights=weights)[0] if sum(weights) > 0 else rng.randrange(len(pool))
        out.append(pool.pop(at))
    rng.shuffle(out)
    return out


def _candidates(paths: Paths, module: Module, week: int) -> list:
    out = [(module, w, 1.0) for w in weeks_with_material(module) if w < week]
    share = float(S["interleave"]["other_modules_share"])
    if share > 0:
        for other in conf.modules(paths):
            if other.folder != module.folder:
                out += [(other, w, share) for w in weeks_with_material(other)]
    return out


# -- the session ---------------------------------------------------------------------------------------

class _Run:
    def __init__(self, paths, module, week, calls, ask, say, rng, today, engine=None, job=None):
        self.paths, self.module, self.week = paths, module, week
        self.engine, self.job = engine, job  # None: session.json's (tutor/classroom.py passes its own)
        self.log_slips = True  # False: marked and said, nothing appended to the error log (a dry run)
        self.calls, self._ask, self.say, self.rng, self.today = calls, ask, say, rng, today
        self.tally = {"marked": 0, _V["right"]: 0, _V["partial"]: 0, _V["wrong"]: 0, UNCOVERED: 0, "logged": 0}

    def ask(self, prompt: str) -> str:
        try:
            reply = self._ask(prompt)
        except EOFError:
            raise Quit from None
        if _is(reply, S["faded"]["quit_replies"]):
            raise Quit
        return reply

    def mark(self, problem: str, parts: list, answer: str, week: int, module: Module | None = None) -> list:
        """Mark now, say each part now, log the slips now."""
        module = module or self.module
        results = mark_parts(module, problem, parts, answer, self.calls, self.engine, self.job)
        rows = []
        for r in results:
            if r["state"] == UNCOVERED:
                self.tally[UNCOVERED] += 1
                self.say(_SAY["uncovered"].format(part=r["part"]))
                continue
            if r["state"] == UNMARKED:
                self.say(_SAY["unmarked"].format(why=r["comment"] or "-"))
                continue
            self.tally["marked"] += 1
            self.tally[r["state"]] += 1
            self.say(_SAY["part"].format(
                part=r["part"], verdict=r["state"], source=r["source"],
                mistake=_SAY["part_mistake"].format(mistake=r["mistake"]) if r["mistake"] else "",
                comment=_SAY["part_comment"].format(comment=r["comment"]) if r["comment"] else "",
                fix=_SAY["part_fix"].format(fix=r["fix"]) if r["fix"] else ""))
            if r["state"] != _V["right"]:
                rows.append({"date": self.today.isoformat(), "module": module.title, "week": week,
                             "problem": _clip(problem, S["chars"]["log_problem"]), "mistake": r["mistake"],
                             "fix": r["fix"] or r["part"]})
        if rows and self.log_slips:
            errorlog.append(self.paths, rows, self.today)
            self.tally["logged"] += len(rows)
        return results

    # 1. faded worked example
    def faded(self, mat: dict) -> None:
        seq = gen_faded(self.module, self.week, mat, self.calls)
        k = S["faded"]
        for n, stage in enumerate(seq, 1):
            f = Faded(stage["problem"], stage["parts"], k["blanks"][n - 1])
            self.say((_SAY["stage_full"] if not f.blank else _SAY["stage"]).format(n=n, of=len(seq), problem=f.problem))
            for i in f.shown():
                self.say(_SAY["shown"].format(k=i + 1, text=f.parts[i]["text"]))
            for i in f.hidden():
                self.say(_SAY["blank"].format(k=i + 1))
            while not f.done:
                at = f.cursor
                reply = self.ask(_SAY["ask_step"].format(k=at + 1))
                if _is(reply, k["stuck_replies"]):  # the next step only; he does the one after
                    f.reveal()
                    part = f.parts[at]
                    self.say(_SAY["revealed"].format(k=at + 1, text=part["text"], source=part["source"] or "-"))
                    continue
                f.answered()
                self.mark(f.problem, [f.parts[at]], reply, self.week)

    # 2. interleaved set
    def interleave(self, mat: dict) -> None:
        k = S["interleave"]
        drawn = pick_weeks(_candidates(self.paths, self.module, self.week),
                           errorlog.slips(self.paths), k["count"], self.rng)
        asked = []
        for module, week, _scale in drawn:
            wk_mat = material(self.paths, module, week)
            try:
                item = gen_problem(module, week, wk_mat, "interleave", self.calls, asked)
            except Exception as exc:  # noqa: BLE001 -- one week's failure leaves the rest of the set
                self.say(_SAY["skipped_block"].format(name=f"{module.title} week {week}",
                                                      why=_clip(exc, S["chars"]["comment"])))
                continue
            asked.append(item["problem"])
            self.say(_SAY["problem"].format(problem=item["problem"]))
            answer = self.ask(_SAY["ask"])
            self.mark(item["problem"], item["parts"], answer, week, module)
            self.say(_SAY["week_was"].format(week=week))

    # 3. teach-back
    def teachback(self, mat: dict) -> None:
        asked = []
        for _ in range(int(S["teachback"]["count"])):
            item = gen_problem(self.module, self.week, mat, "teachback", self.calls, asked)
            asked.append(item["problem"])
            self.say(_SAY["teach"].format(problem=item["problem"]))
            self.mark(item["problem"], item["parts"], self.ask(_SAY["ask"]), self.week)


def run(paths: Paths, module: Module, week: int | None = None, calls=None, ask=input, say=print,
        rng=None, today: dt.date | None = None) -> int:
    """The session. 0 when it ran (or he stopped it), 1 when there was nothing to run it from."""
    today = today or dt.date.today()
    weeks = weeks_with_material(module)
    week = week if week is not None else (weeks[-1] if weeks else None)
    if week is None:
        say(_SAY["no_week"].format(**don.ctx(module)))
        return 1
    mat = material(paths, module, week)
    if not mat["files"]:
        say(_SAY["no_material"].format(week=week, **don.ctx(module)))
        return 1
    rng = rng or random.Random(f'{S["seed"]}|{today.isoformat()}|{module.slug}|{week}')
    r = _Run(paths, module, week, calls, ask, say, rng, today)
    say(_SAY["intro"].format(week=week, files=", ".join(n for n, _t in mat["files"]),
                             stuck=S["faded"]["stuck_replies"][0], **don.ctx(module)))
    blocks = {"faded": r.faded, "interleave": r.interleave, "teachback": r.teachback}
    try:
        for name in S["order"]:
            say(_SAY["block"].format(name=_SAY["names"].get(name, name)))
            try:
                blocks[name](mat)
            except SessionError as exc:  # this block can't be taught from the notes; the next still can
                say(_SAY["skipped_block"].format(name=_SAY["names"].get(name, name), why=exc))
            except model.model_errors() as exc:
                say(_SAY["skipped_block"].format(name=_SAY["names"].get(name, name),
                                                 why=_SAY["gen_failed"].format(why=_clip(exc, S["chars"]["comment"]))))
    except Quit:
        say(_SAY["ended"])
    t = r.tally
    log = errorlog.path(paths)
    say(_SAY["summary"].format(right=t[_V["right"]], partial=t[_V["partial"]], wrong=t[_V["wrong"]],
                               marked=t["marked"], uncovered=t[UNCOVERED], logged=t["logged"],
                               path=os.path.basename(log)))
    if t["logged"]:
        don.commit(paths, [log], S["log_commit"], module, say=say)
    rules.handoff(paths, "session", module=module.title, week=week, parts=t["marked"],
                  missed=t[_V["partial"]] + t[_V["wrong"]])
    return 0


def run_cli(paths: Paths, module: Module, week: int | None = None, calls=None) -> int:
    def ask(prompt: str) -> str:
        return input(prompt)
    return run(paths, module, week, calls=calls, ask=ask)
