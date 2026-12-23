"""Answer any task from its drawer (Chuen, 19 Dec 2026: "every task in atrium I could answer it
with a small text box").

The drawer of a task that is waiting (in .review/queue or .review/parked) shows a text box. Send:
  * a draft in the queue: the answer is written into the task (above its ## Gate) and the task is
    switched from draft to auto, so Orchestra builds it with the answer as Chuen's decision;
  * a task already queued: the answer is written in the same way (the next run reads it);
  * a parked task: orchestra/requeue.py puts it back in the queue with the answer as its note.

Only the live page's own server calls act(): atrium/live.py checks the loopback Host, the
same-origin Origin and the JSON body, and this checks the page's token (run_claude.TOKEN, as the
other buttons do). The task id is only ever matched against file names in the configured folders,
never joined into a path as given. Every word, folder, pattern and limit: config_defaults.json
"live" -> "board" -> "answer", under config.json at the same path.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import board, conf, run_claude, snapshot


def cfg() -> dict:
    return conf.layered(("live", "board", "answer"), ("live", "board", "answer"))


def on(c: dict | None = None) -> bool:
    return bool((c or cfg()).get("on"))


def page_cfg() -> dict | None:
    """What app.js needs: the path, the token, the words. None while off."""
    c = cfg()
    if not on(c):
        return None
    return {"http_path": c["http_path"], "token": run_claude.TOKEN, "send_key": dict(c["send_key"]),
            "words": dict(c["words"])}


def _valid_id(tid, c: dict) -> bool:
    return (isinstance(tid, str) and bool(tid) and len(tid) <= int(c["id_chars"])
            and not any(s in tid for s in c["id_refuse"]) and re.fullmatch(c["id_pattern"], tid) is not None)


def find(tid: str, c: dict | None = None) -> tuple[Path, str] | None:
    """(task file, folder kind) for a waiting task, or None. Only names inside the folders match."""
    c = c or cfg()
    if not _valid_id(tid, c):
        return None
    for f in c["folders"]:
        folder = (snapshot.REVIEW / f["dir"]).resolve()
        try:
            for p in folder.iterdir():
                if p.name == f"{tid}{f['suffix']}" and p.is_file():
                    return p, f["kind"]
        except OSError:
            continue
    return None


def form(tid: str) -> str:
    """The drawer's text box for a waiting task ('' while off or for a task that is not waiting)."""
    c = cfg()
    if not on(c) or not find(tid, c):
        return ""
    e, w = board.e, c["words"]
    return (f'<section><h3>{e(w["heading"])}</h3><form class="answer" data-answer="{e(tid)}">'
            f'<textarea name="text" rows="{int(c["rows"])}" maxlength="{int(c["max_chars"])}" '
            f'placeholder="{e(w["placeholder"])}"></textarea><div class="ans-row">'
            f'<button type="submit">{e(w["button"])}</button><span class="ans-said" aria-live="polite"></span>'
            f'</div></form></section>')


def _write(p: Path, text: str) -> None:
    """Replace the file whole (a temp file in the same folder, then os.replace)."""
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def add_answer(text: str, block: str, gate_heading: str) -> str:
    """The task text with the answer block above its gate heading (at the end when it has none)."""
    i = text.find("\n" + gate_heading)
    if i < 0:
        return text.rstrip("\n") + "\n\n" + block
    return text[:i].rstrip("\n") + "\n\n" + block + "\n" + text[i + 1:]


def act(body: dict, now: dt.datetime | None = None, run=subprocess.run) -> dict:
    """Save one answer. Raises PermissionError without the page's token, ValueError for a bad body."""
    c = cfg()
    w = c["words"]
    if not on(c):
        raise ValueError(w["off"])
    if not isinstance(body, dict) or body.get("token") != run_claude.TOKEN:
        raise PermissionError("token")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError(w["empty"])
    text = text.strip()
    if len(text) > int(c["max_chars"]):
        raise ValueError(w["too_long"].format(n=c["max_chars"]))
    hit = find(body.get("id"), c)
    if not hit:
        raise ValueError(w["not_found"])
    p, kind = hit
    when = (now or dt.datetime.now()).strftime(c["time_format"])
    if kind == "parked":
        note = c["requeue_note"].format(when=when, text=text)
        argv = [sys.executable, str(snapshot.REVIEW.parent / c["requeue_script"]), body["id"], "--note", note]
        r = run(argv, cwd=str(snapshot.REVIEW.parent), capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=float(c["timeout_s"]))
        if r.returncode != 0:
            lines = "\n".join((r.stdout or "", r.stderr or "")).strip().splitlines()
            raise ValueError(lines[-1] if lines else w["requeue_failed"])
        return {"ok": True, "said": w["sent_parked"]}
    old = p.read_text(encoding="utf-8", errors="replace")
    promoted = False
    if c.get("promote_draft"):
        # Only the task header controls promotion. Previous answers may quote it.
        lines = old.split("\n")
        field = c["auto_line"].partition(":")[0].casefold()
        for i, line in enumerate(lines[1:], 1):
            if line.strip() and ":" not in line:
                break
            if line.partition(":")[0].casefold() == field:
                if re.fullmatch(c["draft_pattern"], line):
                    lines[i] = c["auto_line"]
                    old = "\n".join(lines)
                    promoted = True
                break
    new = add_answer(old, c["block"].format(when=when, text=text), c["gate_heading"])
    _write(p, new)
    return {"ok": True, "said": w["sent_draft"] if promoted else w["sent_queue"]}
