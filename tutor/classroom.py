"""A classroom lesson with AI classmates (Chuen, 14 Dec 2026; teaching ideas from OpenMAIC, no code).

python -m tutor classroom MODULE [--week N] [--topic WORDS] turns one week of his KEATS material
into a short lesson he works through, for exam revision:

    1. the teacher explains one step, the working shown, resting on a quote from his own
       material, the file named (as teach.py and session.py insist)
    2. classmates (classroom.json personas) each ask one question drawn from the same material;
       he may answer it himself first (marked), then the teacher answers briefly
    3. one check question to him, marked part by part straight away (session.mark_parts); every
       partial or wrong part goes into the error log before the next step starts
    4. at the end a recap -- what he got wrong, the things to revise -- into the module's lessons
       note (teach.record), where Don already writes lessons

Built on session.py (the week's material, the marker, the error log, the quit vocabulary) and
teach.py (the topic map, the lessons note). Every word, persona, count and limit is
classroom.json (defaults: classroom.defaults.json, the same values); the model is the
model_routing.json job behind tutor.json model.route_jobs[classroom.job].

Coursework: assessed material (classroom.json coursework) is never read, and a request for it is
refused before any model call -- Don does not work through coursework that counts.

    load_config()                       classroom.defaults.json with classroom.json laid over it
    coursework_request(module, topic)   why a topic is assessed coursework ('' when it is not)
    material(paths, module, week)       session.material without the coursework files
    build(module, week, mat, topic)     the lesson: steps, each with its check and its classmates
    run(paths, module, ...)             the class; run_cli is the command
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re

from . import don, errorlog, model, rules, session, sources, teach, topics
from .conf import CONFIG, HERE, Module, Paths
from .session_conf import S as _S

DEFAULTS_FILE, CONFIG_FILE = "classroom.defaults.json", "classroom.json"


def _read_json(name: str) -> dict:
    try:
        with open(os.path.join(HERE, name), encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config() -> dict:
    return _merge(_read_json(DEFAULTS_FILE), _read_json(CONFIG_FILE))


C = load_config()
_SAY, _P, _CH = C["say"], C["prompt"], C["chars"]
_V = _S["verdicts"]


class ClassError(ValueError):
    """Something he can be told in one line; no lesson."""


def _clip(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


# -- coursework -------------------------------------------------------------------------------

def _named_coursework(name: str) -> bool:
    return any(re.search(p, name or "") for p in C["coursework"]["name_patterns"])


def _marked_coursework(path: str) -> bool:
    """A note whose frontmatter marks it assessed (classroom.json coursework.frontmatter)."""
    if not path.lower().endswith(".md"):
        return False
    fm, _body = sources.frontmatter(sources._read(path))
    for key, values in C["coursework"]["frontmatter"].items():
        tokens = {t.casefold() for t in re.split(r"[^\w-]+", str(fm.get(key, ""))) if t}
        if tokens & {str(v).casefold() for v in values}:
            return True
    return False


def coursework_files(module: Module, week: int) -> list:
    """The stems of the Week folder's files that are assessed coursework."""
    folder = module.week_dir(week)
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [os.path.splitext(fn)[0] for fn in names
            if os.path.isfile(os.path.join(folder, fn))
            and (_named_coursework(fn) or _marked_coursework(os.path.join(folder, fn)))]


def coursework_request(module: Module, topic: str) -> str:
    """Why `topic` asks for assessed coursework: the pattern or coursework item it names; '' if not."""
    if not topic:
        return ""
    if _named_coursework(topic):
        return topic
    tw = topics._words(topic)
    for item in topics.coursework_items(module):
        lw = topics._words(item["label"])
        if lw and lw <= tw:
            return item["label"]
    return ""


# -- material ---------------------------------------------------------------------------------

def material(paths: Paths, module: Module, week: int, num_ctx: int | None = None) -> dict:
    """session.material with every coursework file left out: {text, files, left_out}."""
    mat = session.material(paths, module, week, num_ctx)
    assessed = set(coursework_files(module, week))
    left = [n for n, _t in mat["files"] if n in assessed or _named_coursework(n)]
    if not left:
        return dict(mat, left_out=[])
    files = [(n, t) for n, t in mat["files"] if n not in left]
    limit = int(model.chunk_chars(num_ctx) * _S["material"]["share"])  # session.material's cap
    parts = [CONFIG["teach"]["material_heading"].format(name=n) + "\n" + t for n, t in files]
    return {"text": "\n\n".join(parts)[:limit], "files": files, "left_out": left}


def pick_week(paths: Paths, module: Module, week: int | None, topic: str) -> int | None:
    """The week asked for; else the latest lecture week the topic map gives the topic; else the
    latest week with material."""
    if week is not None:
        return week
    weeks = session.weeks_with_material(module)
    if topic:
        entry = teach._topic_entry(paths, module, topic)
        lectured = [w for w in (entry or {}).get("lectures", []) if w in weeks]
        if lectured:
            return max(lectured)
    return weeks[-1] if weeks else None


# -- the model ----------------------------------------------------------------------------------

def _ask(calls, system: str, user: str, schema: str) -> dict:
    with model.think(C["think"]), model.own_model(C["model"]):
        return session._ask(calls, system, user, schema, C["engine"], C["job"])


def _source(quote, files: list) -> str:
    return session._source_of(quote, files)


def personas() -> list:
    return list(C["personas"])


def _seated(n: int) -> list:
    """The classmates for step n (1-based): classmates_per_step personas, in order, wrapping round."""
    ps, k = personas(), int(C["classmates_per_step"])
    if not ps or k <= 0:
        return []
    start = ((n - 1) * k) % len(ps)
    return [ps[(start + i) % len(ps)] for i in range(min(k, len(ps)))]


def _check(raw, files: list) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    parts = session._parts(raw.get("parts"), "part", files, _CH["part"])[:C["check_parts"]["max"]]
    return {"question": _clip(raw.get("question"), _CH["question"]), "parts": parts}


def lesson_steps(module: Module, week: int, mat: dict, topic: str = "", calls=None) -> list:
    """The grounded steps, at most step_count: {title, explain, working, source, check}. A step
    whose quote is not in the material is dropped (never taught as if it were his notes)."""
    c = dict(don.ctx(module), code=module.code, week=week, text=mat["text"], steps=C["step_count"],
             min_parts=C["check_parts"]["min"], max_parts=C["check_parts"]["max"],
             focus=_P["focus"].format(topic=topic) if topic else "", schema=_P["lesson_schema"])
    data = _ask(calls, _P["system"].format(**c), _P["lesson_user"].format(**c), _P["lesson_schema"])
    out = []
    for raw in data.get("steps") or []:
        if not isinstance(raw, dict):
            continue
        source = _source(raw.get("quote"), mat["files"])
        explain = _clip(raw.get("explain"), _CH["explain"])
        if not source or not explain:
            continue
        out.append({"title": _clip(raw.get("title"), _CH["title"]) or explain[:_CH["title"]],
                    "explain": explain, "working": _clip(raw.get("working"), _CH["working"]),
                    "source": source, "check": _check(raw.get("check"), mat["files"])})
    return out[:int(C["step_count"])]


def classmate_questions(module: Module, week: int, mat: dict, step: dict, seated: list, calls=None) -> list:
    """One question per seated classmate, kept only when its answer's quote is in the material:
    [{key, name, role, question, answer, source}]."""
    if not seated:
        return []
    who = "\n".join(_P["classmate_line"].format(**p) for p in seated)
    c = dict(don.ctx(module), code=module.code, week=week, text=mat["text"], who=who,
             title=step["title"], explain=step["explain"],
             working=_SAY["working"].format(working=step["working"]) if step["working"] else "",
             schema=_P["classmates_schema"])
    data = _ask(calls, _P["system"].format(**c), _P["classmates_user"].format(**c), _P["classmates_schema"])
    by_key = {p["key"]: p for p in seated}
    out, seen = [], set()
    for raw in data.get("questions") or []:
        if not isinstance(raw, dict):
            continue
        p = by_key.get(str(raw.get("who") or "").strip())
        question = _clip(raw.get("question"), _CH["question"])
        answer = _clip(raw.get("answer"), _CH["answer"])
        source = _source(raw.get("quote"), mat["files"])
        if p is None or p["key"] in seen or not question or not answer or not source:
            continue
        seen.add(p["key"])
        out.append({"key": p["key"], "name": p["name"], "role": p["role"], "question": question,
                    "answer": answer, "source": source})
    return out


def build(module: Module, week: int, mat: dict, topic: str = "", calls=None) -> list:
    """The whole lesson up front (no answer of his changes it): steps with their classmates."""
    steps = lesson_steps(module, week, mat, topic, calls)
    for n, step in enumerate(steps, 1):
        try:
            step["classmates"] = classmate_questions(module, week, mat, step, _seated(n), calls)
        except model.model_errors():
            step["classmates"] = []
    return steps


# -- the class ------------------------------------------------------------------------------------

class _Class(session._Run):
    """session._Run's ask (quit vocabulary) and mark (say each part now, log the slips now),
    under the classroom's engine and job; it keeps what he got wrong for the recap."""

    def __init__(self, paths, module, week, calls, ask, say, today, write=True):
        super().__init__(paths, module, week, calls, ask, say, None, today, engine=C["engine"], job=C["job"])
        self.log_slips = write
        self.missed = []   # (step n, step title, part result)

    def mark(self, *args, **kwargs) -> list:
        with model.think(C["think"]), model.own_model(C["model"]):
            return super().mark(*args, **kwargs)

    def mark_step(self, n: int, title: str, problem: str, parts: list, answer: str) -> list:
        results = self.mark(problem, parts, answer, self.week)
        self.missed += [(n, title, r) for r in results if r["state"] in (_V["partial"], _V["wrong"])]
        return results

    def step(self, n: int, of: int, step: dict) -> None:
        say = self.say
        say(_SAY["step"].format(n=n, of=of, title=step["title"], explain=step["explain"]))
        if step["working"]:
            say(_SAY["working"].format(working=step["working"]))
        say(_SAY["source"].format(source=step["source"]))
        if not step["classmates"]:
            say(_SAY["no_classmates"])
        for q in step["classmates"]:
            say(_SAY["classmate"].format(**q))
            mine = self.ask(_SAY["ask_classmate"].format(**don.ctx(), **q)).strip()
            if mine and C["mark_classmate_answers"]:
                part = {"text": q["answer"], "source": q["source"], "grounded": True}
                self.mark_step(n, step["title"], q["question"], [part], mine)
            say(_SAY["teacher"].format(**don.ctx(), **q))
        check = step["check"]
        if check["question"] and check["parts"]:
            say(_SAY["check"].format(n=n, question=check["question"]))
            self.mark_step(n, step["title"], check["question"], check["parts"], self.ask(_SAY["ask_check"]))


def revise_items(missed: list, steps: list, count: int) -> list:
    """What to revise, `count` at most: the fixes of wrong parts, then of partial ones, then the
    steps not yet listed -- all from the lesson itself, no model call."""
    out = []

    def add(text):
        text = _clip(text, _CH["recap_item"])
        if text and text not in out and len(out) < count:
            out.append(text)
    for state in (_V["wrong"], _V["partial"]):
        for n, title, r in missed:
            if r["state"] == state:
                add(_SAY["recap_step"].format(n=n, title=title, text=r["fix"] or r["part"]))
    hit = {n for n, _t, _r in missed}
    for n, s in enumerate(steps, 1):
        if n not in hit:
            add(_SAY["recap_step"].format(n=n, title=s["title"], text=s["explain"]))
    return out


def recap_lines(missed: list, revise: list) -> list:
    """The recap for the lessons note (classroom.json note)."""
    N = C["note"]
    wrong = [r for _n, _t, r in missed if r["state"] == _V["wrong"]]
    lines = [N["wrong_heading"]] if wrong else [N["wrong_none"]]
    lines += [N["item"].format(text=_clip(r["comment"] or r["part"], _CH["recap_item"])) for r in wrong]
    lines += ["", N["revise_heading"]] + [N["item"].format(text=t) for t in revise]
    return lines


def record(paths: Paths, module: Module, week: int, topic: str, steps: list, klass: _Class, revise: list,
           links: list, today: dt.date, say=print) -> dict:
    """The lesson and its recap into the module's lessons note (teach.record)."""
    t, N = klass.tally, C["note"]
    lesson = {"summary": N["summary"].format(week=week, topic=_SAY["topic"].format(topic=topic) if topic else "",
                                             right=t[_V["right"]], partial=t[_V["partial"]], wrong=t[_V["wrong"]],
                                             marked=t["marked"]),
              "steps": [N["step"].format(**s) for s in steps], "question": "", "answer": "", "confident": True,
              "recap": recap_lines(klass.missed, revise)}
    name = topic or f"week {week}"
    return teach.record(paths, module, name, lesson, C["engine"], links, today=today, say=say)


def run(paths: Paths, module: Module, week: int | None = None, topic: str = "", calls=None, ask=input,
        say=print, today: dt.date | None = None, write=True) -> int:
    """The class. 0 when it ran (or he stopped it), 1 when it was refused or had nothing to teach from.
    `write` False keeps the vault untouched: no error-log rows, no lessons note, no commit (the recap is still said)."""
    today = today or dt.date.today()
    topic = (topic or "").strip()
    why = coursework_request(module, topic)
    if why:
        say(_SAY["coursework_topic"].format(topic=why, **don.ctx(module)))
        return 1
    week = pick_week(paths, module, week, topic)
    if week is None:
        say(_SAY["no_week"].format(**don.ctx(module)))
        return 1
    mat = material(paths, module, week)
    if not mat["files"]:
        if mat["left_out"]:
            say(_SAY["coursework_only"].format(week=week, files=", ".join(mat["left_out"]), **don.ctx(module)))
        else:
            say(_SAY["no_material"].format(week=week, **don.ctx(module)))
        return 1
    try:
        steps = build(module, week, mat, topic, calls)
    except model.model_errors() as exc:
        say(_SAY["no_lesson"].format(why=_SAY["gen_failed"].format(why=_clip(exc, _S["chars"]["comment"]))))
        return 1
    if not steps:
        say(_SAY["no_lesson"].format(why=_SAY["few_steps"].format(got=0, want=C["step_count"])))
        return 1
    seated = personas() if int(C["classmates_per_step"]) > 0 else []  # every persona takes a turn
    say(_SAY["intro"].format(week=week, topic=_SAY["topic"].format(topic=topic) if topic else "",
                             files=", ".join(n for n, _t in mat["files"]), quit=_S["faded"]["quit_replies"][0],
                             classmates=_SAY["classmate_sep"].join(_SAY["classmate_list"].format(**p) for p in seated),
                             **don.ctx(module)))
    if mat["left_out"]:
        say(_SAY["coursework_left_out"].format(files=", ".join(mat["left_out"])))
    if len(steps) < int(C["step_count"]):
        say(_SAY["few_steps"].format(got=len(steps), want=C["step_count"]))
    klass = _Class(paths, module, week, calls, ask, say, today, write)
    try:
        for n, step in enumerate(steps, 1):
            klass.step(n, len(steps), step)
    except session.Quit:
        say(_SAY["ended"])
    t = klass.tally
    say(_SAY["recap"].format(right=t[_V["right"]], partial=t[_V["partial"]], wrong=t[_V["wrong"]],
                             marked=t["marked"], logged=t["logged"]))
    wrong = [r for _n, _ti, r in klass.missed if r["state"] == _V["wrong"]]
    say(_SAY["recap_wrong"] if wrong else _SAY["recap_wrong_none"])
    for r in wrong:
        say(_SAY["recap_item"].format(text=_clip(r["comment"] or r["part"], _CH["recap_item"])))
    revise = revise_items(klass.missed, steps, int(C["revise_count"]))
    say(_SAY["recap_revise"].format(n=len(revise)))
    for item in revise:
        say(_SAY["recap_item"].format(text=item))
    if write:
        links = sorted({s["source"] for s in steps})
        rec = record(paths, module, week, topic, steps, klass, revise, links, today, say=say)
        touched = list(rec["touched"])
        if t["logged"]:
            touched.append(errorlog.path(paths))
        if rec.get("note"):
            say(_SAY["recorded"].format(path=os.path.basename(rec["note"])))
        don.commit(paths, touched, C["log_commit"], module, say=say)
        rules.handoff(paths, "classroom", module=module.title, week=week, steps=len(steps), parts=t["marked"],
                      missed=t[_V["partial"]] + t[_V["wrong"]])
    return 0


def run_cli(paths: Paths, module: Module, week: int | None = None, topic: str = "", calls=None) -> int:
    def ask(prompt: str) -> str:
        return input(prompt)
    return run(paths, module, week, topic, calls=calls, ask=ask)
