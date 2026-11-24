"""The Loop card's KEATS pull row and its Pull KEATS button (Chuen, 23 Nov 2026: putting Week 9
in Obsidian took "too many permissions and takes too long").

`python -m keats pull` (keats/) is the one command: it never opens a window or waits for a
sign-in, stops at its time budget, and writes, in the keats profile folder, a log of this run
(a line per course and file) and a small state file (running / done / failed / login, with its
pid). This row shows both; the button runs the command with no console window.

Only the live page's own server calls act(): atrium/live.py checks the loopback Host, the
same-origin Origin and the JSON body like its other writes, and this checks the page's token
(run_claude.TOKEN, as the loop buttons do). One pull at a time: refused while the keats lock is
held or this hub's own launch is still starting. Every word, path, limit and argv:
config_defaults.json "live" -> "keats", under config.json "live" -> "board" -> "keats" (off
unless that says "on": true).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import board, conf, run_claude, snapshot
from .loop import DEFAULTS, _over

REPO = Path(__file__).resolve().parents[1]
_LOCK = threading.RLock()  # one press at a time (re-entrant: act() reads status() under it)
_PENDING: dict = {}  # this hub's last launch: {"proc", "at" (datetime), "t" (monotonic)}


def cfg() -> dict:
    try:
        base = json.loads(DEFAULTS.read_text(encoding="utf-8"))["live"]["keats"]
    except (OSError, ValueError, KeyError):
        base = {}
    return _over(base, conf.section("live")["board"].get("keats") or {})


def on(c: dict | None = None) -> bool:
    return bool((c or cfg()).get("on"))


def page_cfg() -> dict | None:
    """What app.js needs to press the button: the path, the token, its words. None: off."""
    c = cfg()
    if not on(c):
        return None
    return {"http_path": c["http_path"], "token": run_claude.TOKEN, "said_s": c["said_s"],
            "words": {k: c["words"][k] for k in ("failed", "busy")}}


def paths() -> dict:
    """The keats run files, from keats' own config (one source for both sides)."""
    from keats import conf as kconf
    kc = kconf.load()
    profile = kconf.profile(kc)
    p = kc["paths"]
    return {"profile": profile, "log": profile / p["log"], "state": profile / p["state"],
            "lock": profile / p["lock"]}


def watch_files() -> list[Path]:
    """What live.fingerprint() stats so the row follows a pull as it goes. [] while off."""
    if not on():
        return []
    f = paths()
    return [f["log"], f["state"]]


def _held(lock: Path) -> bool:
    """Whether a pull holds the keats lock now. Probed only while the state file says a pull is
    running, so the brief probe cannot race a pull that is starting up."""
    if not lock.exists():
        return False
    try:
        with open(lock, "r+b") as handle:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def _launching(c: dict) -> dict | None:
    """This hub's launch while its process lives and its state file has not caught up."""
    with _LOCK:
        p = dict(_PENDING)
    proc = p.get("proc")
    if not proc or proc.poll() is not None or time.monotonic() - p["t"] > float(c["pending_s"]):
        return None
    return p


def status(c: dict | None = None) -> dict:
    """{"state", "at", "said", "contract", "log", "log_path", "complete"}: the last pull as its
    own files tell it. state "ended": the file says running but nothing holds the lock."""
    c = c or cfg()
    f = paths()
    out = {"state": "never", "at": None, "said": "", "contract": "", "log": [], "complete": True,
           "log_path": f["log"]}
    try:
        st = json.loads(f["state"].read_text(encoding="utf-8"))
        if not isinstance(st, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        st = None
    except (OSError, ValueError) as exc:
        st = None
        out.update(state="unknown", said=f"{type(exc).__name__}: {exc}")
    if st:
        state = st.get("state") if st.get("state") in c["state_class"] else "unknown"
        if state == "running" and not _held(f["lock"]):
            state = "ended"
        at = board._dt(st.get("finished") if state not in ("running", "ended") else st.get("started"))
        out.update(state=state, at=at, said=str(st.get("said") or ""), contract=str(st.get("contract") or ""))
    launch = _launching(c)
    if launch and out["state"] not in ("running",) and (out["at"] is None or out["at"] < launch["at"]):
        out.update(state="starting", at=launch["at"], said="", contract="")
    try:
        t = snapshot.tail(f["log"], int(c["log_lines"]))
        out["log"], out["complete"] = t.lines, t.complete
    except OSError:
        out["log"] = None
    return out


def row(c: dict, now: dt.datetime) -> str:
    """The row at the foot of the Loop card: the last pull's state and what it said, its log's
    tail (folded with the loop action logs in the compact view) and the button."""
    e, w = board.e, c["words"]
    st = status(c)
    when = board._when(st["at"], now, c["time_today"], c["time_other"]) if st["at"] else ""
    head = (f'<span class="lstate"><span class="sd {e(c["state_class"].get(st["state"], ""))}"></span>'
            f'{e(w["state"][st["state"]].format(time=when))}</span><span class="cd sub"></span>')
    btns = ""
    if st["state"] not in ("running", "starting"):
        ask = f' data-confirm="{e(w["confirm_pull"])}"' if w.get("confirm_pull") else ""
        btns = (f'<span class="lbtn"><button type="button" data-keats-act="pull"{ask}>'
                f'{e(w["pull"])}</button></span>')
    lines = ""
    if st["said"]:
        lines += f'<div class="none{" cant" if st["state"] in ("failed", "login", "unknown", "ended") else ""}">' \
                 f'{e(board._cut(w["said"].format(said=st["said"]), c["line_chars"]))}</div>'
    if st["contract"]:
        lines += f'<div class="none">{e(w["contract"].format(text=st["contract"]))}</div>'
    where = st["log_path"].as_posix()
    if st["log"]:
        said = w["log_head"].format(path=where)
        body = "".join(f'<div class="lg"><span class="x">{e(board._cut(x, c["line_chars"]))}</span></div>'
                       for x in st["log"])
        lines += (board.fold("keats-log", said, body) if board.folds("loop_actions")
                  else f'<div class="mh">{e(said)}</div>{body}')
    else:
        lines += f'<div class="none">{e(w["no_log"].format(path=where))}</div>'
    anchor = f' id="{e(c["anchor"])}"' if c.get("anchor") else ""
    return (f'<div class="proj loop keats"{anchor} data-keats><div class="ph"><b class="pn">{e(w["name"])}</b>'
            f'{head}{btns}</div>{lines}<div class="lsaid" data-keats-said role="status"></div></div>')


def card_row(x: dict) -> str:
    """The row for loop.card: '' while off; a failure is its own line, not the card's."""
    try:
        c = cfg()
        if not on(c):
            return ""
        return row(c, x["now"])
    except Exception as exc:  # noqa: BLE001
        why = x["words"].get("cant_build", "{why}").format(why=type(exc).__name__)
        return f'<div class="proj loop keats"><div class="none cant">{board.e(why)}</div></div>'


def act(body: dict, popen=subprocess.Popen, now: dt.datetime | None = None) -> dict:
    """The POST's work: {"action": "pull", "token"}. Runs the config's argv with no window, its
    output in console_log. Returns {"ok", "said"}."""
    c = cfg()
    w = c["words"]
    if not on(c):
        raise ValueError(w["off"])
    if not secrets.compare_digest(str(body.get("token", "")), run_claude.TOKEN):
        raise PermissionError("bad token")
    if body.get("action") != "pull":
        raise ValueError(f"unknown action {body.get('action')!r}")
    now = now or dt.datetime.now()
    if not _LOCK.acquire(timeout=float(c["lock_wait_s"])):
        return {"ok": False, "said": w["running"]}
    try:
        if status(c)["state"] in ("running", "starting"):
            return {"ok": False, "said": w["running"]}
        python = board._path(c["python"])
        if not python.is_file():
            python = Path(sys.executable)
            if not python.is_file():
                return {"ok": False, "said": w["no_python"].format(path=c["python"])}
        argv = [str(python) if a == "{python}" else str(a) for a in c["argv"]]
        f = paths()
        f["profile"].mkdir(parents=True, exist_ok=True)
        try:
            with open(f["profile"] / c["console_log"], "w", encoding="utf-8") as out:
                proc = popen(argv, cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:  # said, not taken for a bad token
            raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
        try:  # a pull that ends at once (signed out, nothing new) says so now
            code = proc.wait(timeout=float(c["check_s"]))
        except subprocess.TimeoutExpired:
            code = None
        if code is not None:
            return {"ok": code == 0, "said": w["finished"] if code == 0 else w["exited"].format(code=code)}
        _PENDING.clear()
        _PENDING.update(proc=proc, at=now, t=time.monotonic())
        return {"ok": True, "said": w["started"]}
    finally:
        _LOCK.release()
