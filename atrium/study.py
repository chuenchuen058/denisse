"""The Study card: the page Don is explaining now, on the live page (Chuen, 16 Dec 2026).

tutor/study.py is study mode itself (python -m tutor study, its follow mode, the grounding, the
coursework guard, the marking). This card shows its current page: what the page is about, each
method's numbered steps, the worked example, the check-yourself questions with their marks, and
two presses: "Next page" and, on every step, "Explain this step again".

Only the live page's own server calls act(): atrium/live.py checks the loopback Host, the
same-origin Origin and the JSON body like its other writes, and this checks the page's token
(run_claude.TOKEN, as the Dive card does). One press at a time. Every word, path and limit:
config_defaults.json "live" -> "board" -> "study", under config.json's own block (off unless that
says "on": true). Focus mode: the card is an ordinary card to the study focus view, hidden while
focus is on unless "live" -> "board" -> "focus" -> "cards" lists it; nothing here works round it.
"""
from __future__ import annotations

import secrets
import threading
from pathlib import Path

from . import board, conf, run_claude

ACTIONS = ("next", "again")
_LOCK = threading.Lock()  # one press at a time: each is a model call, and the page is one file


def cfg() -> dict:
    return conf.layered(("live", "board", "study"), ("live", "board", "study"))


def on(c: dict | None = None) -> bool:
    return bool((c or cfg()).get("on"))


def page_cfg() -> dict | None:
    """What app.js needs to press: the path, the token, the words. None: off."""
    c = cfg()
    if not on(c):
        return None
    return {"http_path": c["http_path"], "token": run_claude.TOKEN, "said_s": c["said_s"], "words": dict(c["page_words"])}


def paths():
    """The tutor's places, on the vault this hub reads (as the Dive card has them)."""
    from . import dive
    return dive.paths()


def watch_files() -> list[Path]:
    """What live.fingerprint() stats so the card follows the page being explained. [] while off."""
    if not on():
        return []
    from tutor import study as tstudy
    return [Path(tstudy.sidecar(paths()))]


def card(x: dict) -> str:
    from tutor import study as tstudy
    c = cfg()
    e, w = board.e, c["words"]
    cur = tstudy.status(paths())["current"]
    said = '<div class="lsaid" data-study-said role="status"></div>'
    if not cur:
        return f'<div class="study" data-study><div class="none">{e(w["none"])}</div>{said}</div>'
    f = {k: cur.get(k) for k in ("file", "page", "pages", "module", "who")}
    nxt = ""
    if cur["page"] < cur["pages"]:
        nxt = f'<span class="lbtn"><button type="button" data-study-act="next">{e(w["next"])}</button></span>'
    head = f'<div class="mh">{e(w["head"].format(**f))}</div>{nxt}'
    if cur["refused"]:
        return f'<div class="study" data-study>{head}<div class="none">{e(cur["refused"])}</div>{said}</div>'
    cut = lambda s: e(board._cut(s, c["line_chars"]))  # noqa: E731
    body = "".join(f'<div class="cd">{cut(line)}</div>' for line in cur["about"])
    for i, m in enumerate(cur["methods"], 1):
        steps = "".join(
            f'<li>{cut(s)} <button type="button" class="st-again" data-study-act="again" data-method="{i}" '
            f'data-step="{k}" title="{e(w["again_title"])}">{e(w["again"])}</button></li>'
            for k, s in enumerate(m["steps"], 1))
        body += f'<div class="mh">{e(w["method"].format(n=i, name=m["name"]))}</div><ol>{steps}</ol>'
    if cur.get("again"):
        a = cur["again"]
        body += f'<div class="lg st-redo">{cut(w["redo"].format(step=a["step"], name=a["name"], text=a["text"]))}</div>'
    ex = cur.get("example")
    if ex:
        body += (f'<div class="mh">{e(w["example"].format(problem=ex["problem"]))}</div>'
                 + "<ol>" + "".join(f"<li>{cut(s)}</li>" for s in ex["steps"]) + "</ol>"
                 + (f'<div class="cd">{cut(w["answer"].format(answer=ex["answer"]))}</div>' if ex["answer"] else ""))
    for q in cur["questions"]:
        marks = " ".join(w["mark"].format(n=r["n"], state=r["state"]) for r in q["result"] or [])
        body += (f'<div class="lg"><span class="t">{e(w["q_n"].format(n=q["n"]))}</span>'
                 f'<span class="x">{cut(q["question"])}</span>'
                 f'<span class="why">{e(marks or w["unanswered"])}</span></div>')
    return f'<div class="study" data-study>{head}{body}{said}</div>'


def act(body: dict, calls: dict | None = None) -> dict:
    """The POST's work: {"action": next | again, "token", and for again "method", "step"}.
    Returns {"ok", "said", "study"}. `calls` (tests): the model."""
    c = cfg()
    w = c["words"]
    if not on(c):
        raise ValueError(w["off"])
    if not secrets.compare_digest(str(body.get("token", "")), run_claude.TOKEN):
        raise PermissionError("bad token")
    action = body.get("action")
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    from tutor import study as tstudy
    if not _LOCK.acquire(timeout=float(c["lock_wait_s"])):
        return {"ok": False, "said": w["busy"], "study": None}
    try:
        p = paths()
        try:
            if action == "next":
                v = tstudy.next_page(p, calls)
            else:
                v = tstudy.again(p, body.get("method"), body.get("step"), calls)
        except tstudy.StudyError as exc:  # said on the card; the page as it stands
            return {"ok": False, "said": str(exc), "study": tstudy.status(p)}
        return {"ok": True, "said": v.get("said") or "", "study": v}
    finally:
        _LOCK.release()
