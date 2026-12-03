"""Weekly timed mini-exams from the module's real exam material (Chuen, 16 Nov 2026).

    python -m tutor mock MODULE [--minutes N]     build a paper, time the attempt, mark part by part
    python -m tutor mock [MODULE] --status        next mock day, last score, blunt verdict; no model

    taught_weeks(paths, module)      the weeks that have been taught (a note of the module has that week)
    material(module)                 (text, file names): past papers / sample exams, else tutorials
    build(paths, module, minutes)    the paper: only parts from taught weeks, marks = minutes x marks_per_minute
    collect_answers(...)             the timed attempt: a line after the time is up is not counted
    mark_paper(...)                  every part marked straight away, part by part; lost steps -> error log
    due(...) / status(...)           the weekly schedule (never on never_days) and where he stands

The paper is asked from the engine mock.engine; marking uses exam.mark_exam
(mock.marking_engine). Every number, day, word and prompt is tutor.json "mock".
"""
from __future__ import annotations

import datetime as dt
import glob
import os
import queue
import sys
import threading

from . import cards, conf, don, errlog, exam, extract, model, rules, sources, teach
from .conf import CONFIG, Module, Paths

_M = CONFIG["mock"]
_S = _M["say"]
_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class MockError(Exception):
    """A mock that cannot be set; str() is the line to say."""


def history_name(module: Module) -> str:
    return _M["history_file"].format(slug=module.slug)


def history(paths: Paths, module: Module) -> list:
    return list((don.load_json(paths, history_name(module)) or {}).get("history", []))


# -- what has been taught, and the real material -------------------------------------------

def taught_weeks(paths: Paths, module: Module) -> list:
    return sorted({s.week for s in sources.collect(paths, module) if s.week})


def _files(module: Module, patterns: list) -> list:
    exts = {e.lower() for e in _M["material_extensions"]}
    found, seen = [], set()
    for pattern in patterns:
        for path in sorted(glob.glob(os.path.join(glob.escape(module.folder), "**", pattern), recursive=True)):
            key = os.path.normcase(path)
            if key in seen or not os.path.isfile(path) or os.path.splitext(path)[1].lower() not in exts:
                continue
            seen.add(key)
            found.append(path)
    return found


def material(module: Module) -> tuple:
    """(text, names): real exam material if the module has any, else its tutorials; capped."""
    files = _files(module, _M["material_globs"]) or _files(module, _M["tutorial_globs"])
    parts, names = [], []
    for path in files:
        if path.lower().endswith(CONFIG["sources"]["note_ext"]):
            text = sources.frontmatter(sources._read(path))[1]
        else:
            text, _why = extract.read(path)
        text = (text or "").strip()
        if not text:
            continue
        names.append(os.path.splitext(os.path.basename(path))[0])
        parts.append(CONFIG["teach"]["material_heading"].format(name=names[-1]) + "\n" + text[:_M["per_file_chars"]])
    return "\n\n".join(parts)[:_M["material_chars"]], names


# -- the paper ---------------------------------------------------------------------------

def clamp_minutes(minutes) -> int:
    try:
        n = int(minutes)
    except (TypeError, ValueError):
        n = _M["minutes"]
    return max(_M["minutes_min"], min(_M["minutes_max"], n))


def _int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def normalise(data: dict, weeks: list) -> tuple:
    """(parts, dropped): parts of taught weeks only, each with its own scheme."""
    parts, dropped = [], 0
    for raw in (data.get("parts") or []):
        if not isinstance(raw, dict):
            continue
        question = str(raw.get("question") or "").strip()[:_M["question_chars"]]
        week = _int(raw.get("week"), None) if raw.get("week") not in (None, "") else None
        if not question:
            continue
        if (week is None and not _M["keep_unweeked"]) or (week is not None and week not in weeks):
            dropped += 1
            continue
        scheme = [{"step": teach._clip(s.get("step"), CONFIG["exam"]["comment_chars"]), "marks": _int(s.get("marks"))}
                  for s in (raw.get("mark_scheme") or [])[:_M["max_scheme"]]
                  if isinstance(s, dict) and teach._clip(s.get("step"), CONFIG["exam"]["comment_chars"])]
        marks = sum(s["marks"] for s in scheme) or _int(raw.get("marks"))
        if marks <= 0:
            continue
        parts.append({"label": str(raw.get("label") or len(parts) + 1).strip()[:20], "week": week,
                      "topic": str(raw.get("topic") or "").strip()[:80], "question": question,
                      "marks": marks, "mark_scheme": scheme or [{"step": "A correct, complete answer", "marks": marks}]})
    return parts[:_M["max_parts"]], dropped


def build(paths: Paths, module: Module, minutes=None, calls: dict | None = None,
          today: dt.date | None = None, say=print) -> dict:
    """The paper. Raises MockError (a line to say) when there is nothing taught or the engine gives nothing."""
    today = today or dt.date.today()
    weeks = taught_weeks(paths, module)
    if not weeks:
        raise MockError(_S["no_taught"].format(module=module.title))
    minutes = clamp_minutes(minutes if minutes is not None else _M["minutes"])
    marks = max(1, round(minutes * _M["marks_per_minute"]))
    text, names = material(module)
    taught = []
    for s in sources.collect(paths, module):
        if s.week in weeks and s.kind == CONFIG["sources"]["tutor"]:
            taught.append(_M["taught_line"].format(week=s.week, text=s.text[:_M["taught_chars"]]))
    c = don.ctx(module)
    system = _M["system"].format(**c) + rules.block("exam")
    user = _M["user"].format(minutes=minutes, marks=marks, weeks=", ".join(map(str, weeks)),
                             taught="\n".join(taught) or "-", material=text or _M["no_material"],
                             schema=_M["schema"], max_parts=_M["max_parts"], **c)
    try:
        data = cards._ask(cards.engine_call(_M["engine"], calls), system, user, _M["schema"])
    except model.ModelError as exc:
        raise MockError(_S["no_paper"].format(module=module.title, why=exc)) from exc
    parts, dropped = normalise(data, weeks)
    if dropped:
        say(_S["dropped"].format(n=dropped))
    if not parts:
        raise MockError(_S["empty"].format(module=module.title))
    return {"module": module.title, "code": module.code, "date": today.isoformat(), "minutes": minutes,
            "title": teach._clip(data.get("title"), _M["title_chars"]) or module.title,
            "weeks": weeks, "material": names, "parts": parts, "marks": sum(p["marks"] for p in parts)}


# -- the timed attempt -------------------------------------------------------------------

EOF_LINE = object()


def collect_answers(paper: dict, read, clock=dt.datetime.now, say=print) -> dict:
    """{used_s, timed_out, answers: {n: text}}. `read(timeout_s)` -> a line, None on timeout, EOF_LINE at end.
    A line that arrives after the time is up is not counted."""
    start = clock()
    deadline = start + dt.timedelta(minutes=paper["minutes"])
    answers, n, timed_out = {}, 1, False
    say(_S["part"].format(n=n, count=len(paper["parts"]), **paper["parts"][0]))
    while True:
        left = (deadline - clock()).total_seconds()
        line = read(max(0.0, left)) if left > 0 else None
        if line is None or clock() > deadline:
            timed_out = True
            say(_S["time_up"])
            break
        if line is EOF_LINE or line.strip() == _M["submit_line"]:
            break
        if line.strip() == _M["next_line"]:
            if n >= len(paper["parts"]):
                break
            n += 1
            say(_S["part"].format(n=n, count=len(paper["parts"]), **paper["parts"][n - 1]))
            continue
        answers[n] = (answers.get(n, "") + "\n" + line).strip()
    used = min((clock() - start).total_seconds(), paper["minutes"] * 60.0)
    if not timed_out:
        say(_S["handed_in"].format(left=max(0, round(paper["minutes"] - used / 60)), minutes=paper["minutes"]))
    return {"used_s": round(used), "timed_out": timed_out, "answers": answers}


def stdin_reader(stream=None):
    """A `read(timeout_s)` over a stream, so the time can run out while he is thinking."""
    stream = stream or sys.stdin
    q: queue.Queue = queue.Queue()

    def pump():
        for line in stream:
            q.put(line.rstrip("\r\n"))
        q.put(EOF_LINE)
    threading.Thread(target=pump, daemon=True).start()

    def read(timeout_s):
        try:
            return q.get(timeout=timeout_s)
        except queue.Empty:
            return None
    return read


# -- marking -----------------------------------------------------------------------------

def mark_paper(paths: Paths, module: Module, paper: dict, answers: dict, calls: dict | None = None,
               today: dt.date | None = None, say=print) -> dict:
    """Each part marked in turn and said at once. {marks, total, parts, mistakes}. A part the
    marker could not mark is left out of the total, not counted against him."""
    today = today or dt.date.today()
    results, mistakes = [], []
    marks = total = 0
    for n, part in enumerate(paper["parts"], 1):
        answer = (answers.get(n) or "").strip()
        label = part["label"]
        if not answer:
            say(_S["part_unanswered"].format(label=label, total=part["marks"]))
            total += part["marks"]
            results.append({"label": label, "week": part["week"], "marks": 0, "total": part["marks"], "answered": False})
            mistakes.append({"source": "mock", "label": label, "week": part["week"], "topic": part["topic"],
                             "text": _M["say"]["part_unanswered"].format(label=label, total=part["marks"])})
            continue
        item = {"title": f"{paper['title']} {label}", "question": part["question"], "marks": part["marks"],
                "mark_scheme": part["mark_scheme"]}
        try:
            got = exam.mark_exam(module, item, answer, calls, engine=_M["marking_engine"])
        except Exception as exc:  # noqa: BLE001 -- one part the marker fails on must not lose the rest
            say(_S["part_unmarked"].format(label=label, why=exc))
            results.append({"label": label, "week": part["week"], "marks": None, "total": part["marks"], "answered": True})
            continue
        say(_S["part_marked"].format(label=label, marks=got["marks"], total=got["total"], feedback=got["feedback"]))
        for s in got["steps"]:
            say(_S["step_line"].format(**s))
            if s["awarded"] < s["of"]:
                mistakes.append({"source": "mock", "label": label, "week": part["week"], "topic": part["topic"],
                                 "text": CONFIG["errors"]["mock_entry"].format(label=label, **s)})
        marks += got["marks"]
        total += got["total"]
        results.append({"label": label, "week": part["week"], "marks": got["marks"], "total": got["total"], "answered": True})
    return {"marks": marks, "total": total, "parts": results, "mistakes": mistakes}


def record(paths: Paths, module: Module, paper: dict, attempt: dict, marked: dict, today: dt.date | None = None) -> list:
    """The score into the mock history, the mistakes into the error log. Returns the files written."""
    today = today or dt.date.today()
    entry = {"date": today.isoformat(), "marks": marked["marks"], "total": marked["total"],
             "pct": round(100 * marked["marks"] / marked["total"]) if marked["total"] else 0,
             "minutes": paper["minutes"], "used_s": attempt["used_s"], "timed_out": attempt["timed_out"],
             "weeks": paper["weeks"], "parts": marked["parts"]}
    kept = (history(paths, module) + [entry])[-_M["history_keep"]:]
    files = [don.save_json(paths, history_name(module), {"module": module.title, "code": module.code,
                                                         "updated": today.isoformat(), "history": kept})]
    logged = errlog.add(paths, module, marked["mistakes"], today)
    return files + ([logged] if logged else [])


# -- the weekly schedule and where he stands ----------------------------------------------

def _day_index(name: str) -> int:
    return [d.lower() for d in _DAYS].index(str(name).strip().lower())


def scheduled_day(module: Module, modules: list) -> str:
    sch = _M["schedule"]
    if module.code in sch["per_module"]:
        return sch["per_module"][module.code]
    never = {d.lower() for d in sch["never_days"]}
    allowed = [d for d in sch["allowed_days"] if d.lower() not in never] or [d for d in _DAYS if d.lower() not in never]
    order = sorted(modules, key=lambda m: m.code)
    index = [m.slug for m in order].index(module.slug) if module.slug in [m.slug for m in order] else 0
    return allowed[index % len(allowed)]


def due(paths: Paths, module: Module, modules: list, today: dt.date | None = None) -> dict:
    """{date, day, slot, overdue}: the next mock day. One per week; never on never_days."""
    today = today or dt.date.today()
    sch = _M["schedule"]
    ws = sch["week_start"]
    start = today - dt.timedelta(days=(today.weekday() - ws) % 7)
    day = scheduled_day(module, modules)
    this_week = start + dt.timedelta(days=(_day_index(day) - ws) % 7)
    done = any(h.get("date", "") >= start.isoformat() for h in history(paths, module))
    when = this_week + dt.timedelta(days=7) if done else max(this_week, today)
    never = {d.lower() for d in sch["never_days"]}
    while _DAYS[when.weekday()].lower() in never:
        when += dt.timedelta(days=1)
    return {"date": when.isoformat(), "day": _DAYS[when.weekday()], "slot": sch["slot_label"],
            "overdue": not done and this_week < today}


def verdict(paths: Paths, module: Module, today: dt.date | None = None) -> dict:
    """{behind, text}: blunt when his last mock is under pass_pct, or he has not sat one lately."""
    today = today or dt.date.today()
    b = _M["behind"]
    hist = history(paths, module)
    taught = len(taught_weeks(paths, module))
    if not hist:
        return {"behind": taught >= b["min_taught_weeks"], "text": _S["verdict_none"], "last": None}
    last = hist[-1]
    age_weeks = (today - dt.date.fromisoformat(last["date"])).days // 7
    if age_weeks >= b["stale_weeks"] and taught >= b["min_taught_weeks"]:
        return {"behind": True, "text": _S["verdict_stale"].format(weeks=b["stale_weeks"], taught=taught), "last": last}
    if last["pct"] < b["pass_pct"]:
        return {"behind": True, "text": _S["verdict_low"].format(pct=last["pct"], need=b["pass_pct"]), "last": last}
    return {"behind": False, "text": _S["verdict_ok"], "last": last}


def status(paths: Paths, module: Module, modules: list, today: dt.date | None = None) -> dict:
    """What the hub's study card shows: the next mock, the last score, the verdict."""
    today = today or dt.date.today()
    d = due(paths, module, modules, today)
    v = verdict(paths, module, today)
    last = v["last"]
    return {"next": d["date"], "day": d["day"], "slot": d["slot"], "overdue": d["overdue"],
            "last_pct": last["pct"] if last else None, "last_date": last["date"] if last else None,
            "done": len(history(paths, module)), "behind": v["behind"], "verdict": v["text"]}


def status_line(st: dict, module: Module) -> str:
    last = _S["last_some"].format(pct=st["last_pct"], date=st["last_date"]) if st["last_pct"] is not None else _S["last_none"]
    return _S["status_line"].format(module=module.title, due=st["next"], day=st["day"], slot=st["slot"],
                                    last=last, verdict=st["verdict"])


# -- the command ---------------------------------------------------------------------------

def run_cli(paths: Paths, module_text: str, minutes=None, status_only=False, calls=None, read=None,
            clock=dt.datetime.now, say=print) -> int:
    modules = conf.modules(paths)
    today = clock().date()
    if status_only:
        chosen = [conf.find_module(module_text, modules)] if module_text else modules
        if module_text and chosen[0] is None:
            say(CONFIG["say"]["no_module"].format(text=module_text, modules=", ".join(m.title for m in modules) or "-"))
            return 1
        for m in chosen:
            say(status_line(status(paths, m, modules, today), m))
        return 0
    module = conf.find_module(module_text, modules) if module_text else None
    if module is None:
        say(_S["no_module"].format(text=module_text or ""))
        return 1
    try:
        paper = build(paths, module, minutes, calls, today, say)
    except MockError as exc:
        say(str(exc))
        return 1
    say(_S["header"].format(module=module.title, title=paper["title"], marks=paper["marks"], minutes=paper["minutes"],
                            weeks=", ".join(map(str, paper["weeks"])), next_line=_M["next_line"],
                            submit_line=_M["submit_line"]))
    attempt = collect_answers(paper, read or stdin_reader(), clock, say)
    say(_S["marking"])
    marked = mark_paper(paths, module, paper, attempt["answers"], calls, today, say)
    pct = round(100 * marked["marks"] / marked["total"]) if marked["total"] else 0
    st_after = None
    files = record(paths, module, paper, attempt, marked, today)
    st_after = verdict(paths, module, today)
    say(_S["total"].format(marks=marked["marks"], total=marked["total"], pct=pct, used=round(attempt["used_s"] / 60),
                           minutes=paper["minutes"], verdict=st_after["text"]))
    if marked["mistakes"]:
        say(_S["logged"].format(n=len(marked["mistakes"])))
    say(_S["recorded"].format(path=files[0]))
    don.commit(paths, files, "mock", module, say=lambda *_a: None)
    rules.handoff(paths, "mock", module=module.title, marks=marked["marks"], total=marked["total"], pct=pct,
                  used=round(attempt["used_s"] / 60), logged=len(marked["mistakes"]))
    return 0
