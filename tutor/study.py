"""Study mode: the page he has open, explained step by step from his own notes.

Chuen (16 Dec 2026), after a reel showed a Study Mode that watches what you read and explains
it. His standing rules: explain step by step, mark part by part, never all at the end.

    page_text(path, page)              the page's text: the PDF's text layer, OCR only as the fallback
    explain(paths, file, page, ...)    one page: about, methods in numbered steps, a worked example,
                                       check-yourself questions; refused, never invented, when his
                                       notes do not cover it; refused before any model for coursework
    again(paths, method, step)         one step explained again (Atrium's "Explain this step again")
    next_page(paths)                   the page after the one explained now (Atrium's "Next page")
    answer(paths, n, text)             question n's answer marked part by part, now; a slip into the
                                       learner model as the dive's misses are
    status(paths)                      the page explained now and his marks; reads only, no model
    parse_title / Follower / follow    follow mode: the foreground window's title only
    run_cli(paths, ...)                python -m tutor study

Grounding is the dive's: consult.gather over dive.material_sources (coursework never read), the
page's own file left out so a page is never "covered" by itself. Marking is the session's
(session.mark_parts): a part whose quote is not in the notes is shown and never marked. Every
word, count, limit, engine, pattern and interval is tutor/study.json; nothing here names a module,
a model, a viewer or the tutor.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time

from . import cards, classroom, conf, consult, dive, don, extract, model, session
from .conf import CONFIG, HERE, Module, Paths

with open(os.path.join(HERE, "study.json"), encoding="utf-8-sig") as _f:
    C = json.load(_f)
_SAY, _P, _N, _CH = C["say"], C["prompt"], C["counts"], C["chars"]
DECLINED, FAILED = "declined", "failed"


class StudyError(ValueError):
    """Something he can be told in one line; nothing explained."""


def _clip(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _say(key: str, **more) -> str:
    return _SAY[key].format(**dict(don.ctx(), **more))


# -- the page's text ------------------------------------------------------------------------------

def _ocr(page) -> tuple:
    """(text, why) for one fitz page with no text layer: the installed OCR engine, the page
    rendered into memory only (never written anywhere)."""
    k = CONFIG["extract"]["ocr"]
    if not (k["enabled"] and C["page"]["ocr_fallback"]):
        return "", _say("ocr_off")
    from . import ocr
    try:
        engine = ocr.create_engine(k)
        dpi = min(k["dpi"], int(72 * engine.max_dimension / max(page.rect.width, page.rect.height)))
        return engine.recognize(page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")).strip(), ""
    except Exception as exc:  # noqa: BLE001 -- said: no text, and why
        return "", _say("ocr_failed", why=_clip(exc, _CH["line"]) or type(exc).__name__)


def page_text(path: str, page: int, ocr_page=None) -> tuple:
    """(text, pages): page `page` (1-based) of a PDF, its text layer first, OCR when it has none;
    any other file extract.read knows is one page. StudyError when there is no such page or no
    text. `ocr_page` (tests): stands in for _ocr."""
    name = os.path.basename(path)
    if not os.path.isfile(path):
        raise StudyError(_say("not_found", file=path))
    if extract.kind(path) != "pdf":
        text, why = extract.read(path)
        if not text:
            raise StudyError(_say("no_text", file=name, page=page, ocr=why))
        if page != C["page"]["first"]:
            raise StudyError(_say("no_page", file=name, pages=1, page=page))
        return text[:_CH["page"]], 1
    try:
        import fitz  # PyMuPDF, as extract.py reads PDFs
    except ImportError:
        fitz = None
    if fitz is None:
        from pypdf import PdfReader
        pages = PdfReader(path).pages
        if not 1 <= page <= len(pages):
            raise StudyError(_say("no_page", file=name, pages=len(pages), page=page))
        text = (pages[page - 1].extract_text() or "").strip()
        if not text:
            raise StudyError(_say("no_text", file=name, page=page, ocr=_say("ocr_off")))
        return text[:_CH["page"]], len(pages)
    with fitz.open(path) as doc:
        if not 1 <= page <= doc.page_count:
            raise StudyError(_say("no_page", file=name, pages=doc.page_count, page=page))
        p = doc[page - 1]
        text = p.get_text().strip()
        if len(text) < CONFIG["extract"]["ocr"]["min_text_chars"]:
            seen, why = (ocr_page or _ocr)(p)
            text = "\n".join(t for t in (text, seen) if t).strip()
            if not text:
                raise StudyError(_say("no_text", file=name, page=page, ocr=why))
        return text[:_CH["page"]], doc.page_count


# -- which module, and the coursework guard --------------------------------------------------------

def _inside(path: str, folder: str) -> bool:
    a, b = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return a.startswith(b.rstrip("\\/") + os.sep)


def find_module(paths: Paths, path: str, module_text: str = "") -> Module:
    known = conf.modules(paths)
    found = conf.find_module(module_text, known) if (module_text or "").strip() else None
    found = found or next((m for m in known if _inside(path, m.folder)), None)
    found = found or conf.find_module(os.path.splitext(os.path.basename(path))[0], known)
    if found is None:
        raise StudyError(_say("no_module", file=os.path.basename(path),
                              modules=_SAY["modules_sep"].join(m.title for m in known) or "-"))
    return found


def coursework(paths: Paths, path: str) -> bool:
    """Whether the file is assessed coursework: the dive's never_sources on its vault path (its
    name outside the vault), or classroom.json's coursework name patterns or frontmatter."""
    full = os.path.abspath(path)
    rel = os.path.relpath(full, paths.vault).replace(os.sep, "/") if _inside(full, paths.vault) else os.path.basename(full)
    if any(re.search(p, rel) for p in CONFIG["dive"]["never_sources"]):
        return True
    return classroom._named_coursework(os.path.basename(full)) or classroom._marked_coursework(full)


def ground(paths: Paths, module: Module, path: str, text: str) -> dict:
    """consult.gather of the page's words over the module's notes a dive may read (no coursework),
    the page's own file left out."""
    own = os.path.normcase(os.path.abspath(path))
    pool = [s for s in dive.material_sources(paths, module) if os.path.normcase(os.path.abspath(s.path)) != own]
    return consult.gather(paths, module, text, collected=pool)


# -- the model -----------------------------------------------------------------------------------

def hard(path: str, page: int) -> bool:
    """Whether study.json "hard" marks this page for hard_engine."""
    name = os.path.basename(path)
    return any(re.search(h["file"], name) and (not h.get("pages") or page in h["pages"]) for h in C["hard"])


def _ask(engine: str, calls, system: str, user: str, schema: str) -> dict:
    call = cards.engine_call(engine, calls)
    with model.job(C["job"]):
        for attempt in range(1 + CONFIG["model"]["json_retries"]):
            data = model.parse(model.invoke(call, system, user if attempt == 0 else user + CONFIG["prompt"]["retry"],
                                            schema=schema, options=C["options"]))
            if data is not None:
                return data
    raise model.ModelError(CONFIG["say"]["no_json"])


def _lines(raw, count: int, limit: int) -> list:
    return [x for x in (_clip(v, limit) for v in (raw if isinstance(raw, list) else [])) if x][:count]


def shape(data: dict, found: dict) -> dict:
    """The model's reply cut to study.json's counts and limits; every check part grounded or not
    (its quote really in the notes, cards.backed_by), as session.py does."""
    files = [(s.stem, s.text) for s in found["picked"]]
    methods = []
    for m in data.get("methods") if isinstance(data.get("methods"), list) else []:
        if isinstance(m, dict):
            steps = _lines(m.get("steps"), _N["steps"], _CH["step"])
            if steps:
                methods.append({"name": _clip(m.get("name"), _CH["name"]), "steps": steps})
    ex = data.get("example") if isinstance(data.get("example"), dict) else {}
    example = {"problem": _clip(ex.get("problem"), _CH["line"]),
               "steps": _lines(ex.get("steps"), _N["example_steps"], _CH["step"]),
               "answer": _clip(ex.get("answer"), _CH["line"])}
    questions = []
    for q in data.get("questions") if isinstance(data.get("questions"), list) else []:
        text = _clip(q.get("question"), _CH["line"]) if isinstance(q, dict) else ""
        parts = session._parts(q.get("parts"), "part", files, _CH["step"])[:_N["parts"]] if text else []
        if text and parts:
            questions.append({"n": len(questions) + 1, "question": text, "parts": parts, "result": None, "answer": ""})
    return {"about": _lines(data.get("about"), _N["about_lines"], _CH["line"]), "methods": methods[:_N["methods"]],
            "example": example if example["problem"] else None, "questions": questions[:_N["questions"]]}


def _explain_with(engine: str, calls, module: Module, name: str, page: int, text: str, found: dict) -> tuple:
    """(outcome, shaped or why): DECLINED when the model says the notes do not cover it or gives
    nothing usable; FAILED when it could not be asked."""
    c = don.ctx(module, **{k: _N[k] for k in ("about_lines", "methods", "steps", "example_steps", "questions", "parts")})
    try:
        data = _ask(engine, calls, _P["system"].format(**c),
                    _P["user"].format(file=name, page=page, page_text=text, schema=_P["schema"], text=found["text"], **c),
                    _P["schema"])
    except Exception as exc:  # noqa: BLE001 -- said, and maybe handed on (escalate_on)
        return FAILED, _clip(exc, _CH["line"]) or type(exc).__name__
    if data.get("covered") is False:
        return DECLINED, ""
    out = shape(data, found)
    if not (out["about"] and (out["methods"] or out["example"])):
        return DECLINED, ""
    return "ok", out


# -- the state ----------------------------------------------------------------------------------

def sidecar(paths: Paths) -> str:
    return paths.data(C["file"])


def load(paths: Paths) -> dict:
    data = don.load_json(paths, C["file"]) or {}
    data.setdefault("current", None)
    return data


def _save(paths: Paths, data: dict) -> str:
    data["updated"] = dt.datetime.now().replace(microsecond=0).isoformat()
    return don.save_json(paths, C["file"], data)


def view(cur: dict | None, said: str = "") -> dict:
    """The page as the command line and the card show it. A question's expected parts are never
    in it until that question is marked."""
    if not cur:
        return {"current": None, "said": said}
    qs = [{"n": q["n"], "question": q["question"], "answer": q["answer"], "result": q["result"]}
          for q in cur.get("questions") or []]
    keep = ("module", "file", "path", "page", "pages", "who", "engine", "about", "methods", "example", "sources",
            "refused", "again")
    return {"current": dict({k: cur.get(k) for k in keep}, questions=qs), "said": said}


def status(paths: Paths) -> dict:
    """The page explained now. Reads only."""
    return view(load(paths)["current"])


# -- the actions --------------------------------------------------------------------------------

def explain(paths: Paths, path: str, page: int | None = None, module_text: str = "", calls: dict | None = None,
            ocr_page=None) -> dict:
    """One page explained and kept as the current page. Refused (said, kept, no model) for
    coursework and for a page his notes do not cover."""
    page = int(C["page"]["first"] if page is None else page)
    path = os.path.abspath(path)
    name = os.path.basename(path)
    if coursework(paths, path):
        raise StudyError(_say("coursework", file=name))
    module = find_module(paths, path, module_text)
    text, pages = page_text(path, page, ocr_page)
    found = ground(paths, module, path, text)
    cur = {"module": module.title, "module_text": module_text, "file": name, "path": path, "page": page,
           "pages": pages, "who": "", "engine": "", "about": [], "methods": [], "example": None, "questions": [],
           "sources": found["links"], "refused": "", "again": None, "page_text": text}
    if not found["notes"] or found["coverage"] < float(C["ground"]["min_coverage"]):
        cur["refused"] = _say("not_in_notes", module=module.title, page=page, file=name,
                              covered=round(100 * found["coverage"]))
    else:
        engine = C["hard_engine"] if hard(path, page) else C["engine"]
        outcome, out = _explain_with(engine, calls, module, name, page, text, found)
        if outcome in C["escalate_on"] and engine != C["hard_engine"]:
            engine = C["hard_engine"]
            outcome, out = _explain_with(engine, calls, module, name, page, text, found)
        if outcome == FAILED:
            raise StudyError(_say("failed", page=page, file=name, why=out))
        if outcome == DECLINED:
            cur["refused"] = _say("declined", module=module.title, page=page, file=name)
        else:
            cur.update(out, engine=engine, who=_SAY["who"].get(engine, engine).format(**don.ctx()))
    data = load(paths)
    data["current"] = cur
    _save(paths, data)
    return view(cur)


def _current(paths: Paths) -> tuple:
    data = load(paths)
    if not data["current"]:
        raise StudyError(_say("nothing_open"))
    return data, data["current"]


def next_page(paths: Paths, calls: dict | None = None) -> dict:
    _data, cur = _current(paths)
    if cur["page"] >= cur["pages"]:
        return view(cur, said=_say("last_page", page=cur["page"], file=cur["file"]))
    return explain(paths, cur["path"], cur["page"] + 1, cur.get("module_text", ""), calls)


def again(paths: Paths, method, step, calls: dict | None = None) -> dict:
    """Step `step` of method `method` (both 1-based) explained again, from the same notes."""
    data, cur = _current(paths)
    try:
        m = cur["methods"][int(method) - 1]
        s = m["steps"][int(step) - 1]
        if int(method) < 1 or int(step) < 1:
            raise IndexError
    except (IndexError, TypeError, ValueError):
        raise StudyError(_say("no_step", method=method, step=step)) from None
    module = find_module(paths, cur["path"], cur.get("module_text", ""))
    found = ground(paths, module, cur["path"], cur["page_text"])
    c = don.ctx(module)
    steps = "\n".join(_SAY["step"].format(n=n, text=t).strip() for n, t in enumerate(m["steps"], 1))
    try:
        reply = _ask(cur["engine"] or C["engine"], calls, _P["again_system"].format(**c),
                     _P["again_user"].format(method=m["name"], steps=steps, n=step, step=s,
                                             schema=_P["again_schema"], text=found["text"]),
                     _P["again_schema"])
    except Exception as exc:  # noqa: BLE001
        raise StudyError(_say("failed", page=cur["page"], file=cur["file"],
                              why=_clip(exc, _CH["line"]) or type(exc).__name__)) from None
    cur["again"] = {"method": int(method), "step": int(step), "name": m["name"],
                    "text": _clip(reply.get("explanation"), _CH["again"])}
    _save(paths, data)
    return view(cur)


def _feed(cur: dict, q: dict, results: list, today: dt.date, core=None) -> bool:
    """A question with a partial or wrong part into the learner model as a measured belief; a
    later all-right answer supersedes it. Never raises: the marks stand without it."""
    lc = C["learner"]
    states = [r["state"] for r in results if r["state"] in session._V.values()]
    if not lc["enabled"] or not states:
        return False
    slipped = any(s != session._V["right"] for s in states)
    try:
        if core is None:
            from learner import core
        c = dict(don.ctx(), module=cur["module"], question=q["question"])
        missed, ok = lc["missed_claim"].format(**c), lc["ok_claim"].format(**c)
        data = core.load()
        now = {b["claim"].lower(): b for b in data["beliefs"] if b.get("status") == "current"}
        evidence = lc["evidence"].format(date=today.isoformat(), file=cur["file"], page=cur["page"],
                                         verdicts=", ".join(states), **c)
        if slipped and missed.lower() not in now:
            if ok.lower() in now:
                core.supersede(data, now[ok.lower()]["id"], missed, "measured", evidence)
            else:
                core.add_belief(data, missed, lc["area"], "measured", evidence)
        elif not slipped and missed.lower() in now:
            core.supersede(data, now[missed.lower()]["id"], ok, "measured", evidence)
        else:
            return False
        core.save(data)
        core.write_note(data)
        return True
    except Exception:  # noqa: BLE001
        return False


def answer(paths: Paths, n, text: str, calls: dict | None = None, core=None, today: dt.date | None = None) -> dict:
    """Question n's answer marked now, part by part (session.mark_parts, the local engine only:
    this is his own page, never coursework); a slip goes to the learner model."""
    data, cur = _current(paths)
    q = next((q for q in cur.get("questions") or [] if str(q["n"]) == str(n).strip()), None)
    if q is None:
        raise StudyError(_say("no_question", n=n))
    module = find_module(paths, cur["path"], cur.get("module_text", ""))
    q["answer"] = _clip(text, _CH["answer"])
    results = session.mark_parts(module, q["question"], q["parts"], q["answer"], calls,
                                 engine=C["mark"]["engine"], job=C["job"])
    q["result"] = [dict(r, n=i) for i, r in enumerate(results, 1)]
    q["learner"] = _feed(cur, q, results, today or dt.date.today(), core)
    _save(paths, data)
    return view(cur)


# -- follow mode ----------------------------------------------------------------------------------

def active_title() -> str:
    """The foreground window's title (Windows; '' elsewhere). Its title only: no keys, no pixels."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        size = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(size + 1)
        user32.GetWindowTextW(hwnd, buf, size + 1)
        return buf.value
    except Exception:  # noqa: BLE001 -- not Windows, or no window: nothing open
        return ""


def parse_title(title: str, patterns: list | None = None) -> dict | None:
    """{file, page} from a viewer's title by the first follow.titles pattern that matches (page
    None when the title has none); None when no pattern does."""
    for p in (C["follow"]["titles"] if patterns is None else patterns):
        m = re.search(p, title or "")
        if m and m.groupdict().get("file"):
            page = m.groupdict().get("page")
            return {"file": m.group("file").strip(), "page": int(page) if page else None}
    return None


class Follower:
    """Which file and page are in front, from successive titles: see() gives the new {file, page}
    when either changed, else None. A title with no page keeps that file's last page."""

    def __init__(self, patterns: list | None = None):
        self.patterns = patterns
        self.last = None

    def see(self, title: str) -> dict | None:
        got = parse_title(title, self.patterns)
        if got is None:
            return None  # another window in front: the page he was on stays
        if got["page"] is None:
            same = self.last and self.last["file"] == got["file"]
            got["page"] = self.last["page"] if same else int(C["page"]["first"])
        if got == self.last:
            return None
        self.last = got
        return dict(got)


def locate(paths: Paths, file: str) -> str | None:
    """A title's file: itself when it is a path that exists, else the first file of that name
    under follow.search."""
    if os.path.isabs(file) and os.path.isfile(file):
        return file
    want = os.path.basename(file).casefold()
    for root in C["follow"]["search"]:
        top = root.format(modules=paths.modules_dir, vault=paths.vault)
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for f in sorted(filenames):
                if f.casefold() == want:
                    return os.path.join(dirpath, f)
    return None


def follow(paths: Paths, module_text: str = "", calls: dict | None = None, title=active_title, sleep=time.sleep,
           say=print, polls: int | None = None) -> int:
    """Follow mode: every interval_s, the title in front; a new file or page is explained.
    `polls` (tests): stop after that many looks."""
    f, n = Follower(), 0
    say(_say("following", interval=C["follow"]["interval_s"]))
    try:
        while polls is None or n < polls:
            n += 1
            got = f.see(title())
            if got:
                where = locate(paths, got["file"])
                if where is None:
                    say(_say("not_found", file=got["file"]))
                else:
                    try:
                        say(render(explain(paths, where, got["page"], module_text, calls)))
                    except StudyError as exc:
                        say(str(exc))
            if polls is None or n < polls:
                sleep(float(C["follow"]["interval_s"]))
    except KeyboardInterrupt:
        pass
    return 0


# -- the command line ---------------------------------------------------------------------------

def render(v: dict) -> str:
    cur = v.get("current")
    if not cur:
        return v.get("said") or _say("nothing_open")
    out = [_SAY["heading"].format(file=cur["file"], page=cur["page"], pages=cur["pages"], module=cur["module"],
                                  who=cur["who"] or don.ctx()["tutor"])]
    if cur["refused"]:
        return "\n".join(out + [cur["refused"]])
    out += [_SAY["about"]] + list(cur["about"])
    for i, m in enumerate(cur["methods"], 1):
        out.append(_SAY["method"].format(n=i, name=m["name"]))
        out += [_SAY["step"].format(n=k, text=s) for k, s in enumerate(m["steps"], 1)]
    ex = cur.get("example")
    if ex:
        out.append(_SAY["example"].format(problem=ex["problem"]))
        out += [_SAY["example_step"].format(n=k, text=s) for k, s in enumerate(ex["steps"], 1)]
        if ex["answer"]:
            out.append(_SAY["example_answer"].format(answer=ex["answer"]))
    if cur.get("again"):
        a = cur["again"]
        out.append(_SAY["again"].format(step=a["step"], method=a["name"], text=a["text"]))
    if cur["sources"]:
        out.append(_SAY["sources"].format(sources=_SAY["sources_sep"].join(cur["sources"])))
    if v.get("said"):
        out.append(v["said"])
    return "\n".join(out)


def render_marks(q: dict) -> list:
    out = []
    for r in q["result"] or []:
        state = r["state"]
        if state == session.UNCOVERED:
            state, why = _SAY["uncovered"], ""
        elif state == session.UNMARKED:
            state, why = _SAY["unmarked"].format(comment=r.get("comment") or "-"), ""
        else:
            why = _SAY["part_why"].format(comment=r["comment"], fix=r["fix"]).rstrip() if r["comment"] or r["fix"] else ""
        out.append(_SAY["part_result"].format(n=r["n"], state=state, why=why))
    return out


def run_cli(paths: Paths, module_text: str = "", file: str | None = None, page: int | None = None,
            follow_mode: bool = False, calls: dict | None = None, core=None, ask=input, say=print,
            title=active_title) -> int:
    """python -m tutor study: the page (--file, else the window in front), explained; then each
    check-yourself question asked and marked part by part straight after its answer."""
    if follow_mode:
        return follow(paths, module_text, calls, title=title, say=say)
    if not file:
        seen = title()
        got = parse_title(seen)
        file = locate(paths, got["file"]) if got else None
        if not file:
            say(_say("no_file", title=seen))
            return 1
        page = page if page is not None else got["page"]
    try:
        v = explain(paths, file, page, module_text, calls)
    except StudyError as exc:
        say(str(exc))
        return 1
    say(render(v))
    cur = v["current"]
    if cur["refused"]:
        return 1
    count = len(cur["questions"])
    for q in cur["questions"]:
        say(_SAY["question"].format(n=q["n"], count=count, question=q["question"]))
        try:
            text = ask(_SAY["ask"])
        except (EOFError, KeyboardInterrupt):
            return 0
        if not (text or "").strip():
            continue
        v = answer(paths, q["n"], text, calls, core)
        marked = next(x for x in v["current"]["questions"] if x["n"] == q["n"])
        for line in render_marks(marked):
            say(line)
    return 0
