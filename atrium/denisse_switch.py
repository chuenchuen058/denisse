"""The hub's Denisse switch (Chuen, 9 Dec 2026: "I want an option to run Denisse from the Atrium
hub, as the orb takes up space, so I want a button to turn it on and off in the hub").

The floating orb is part of the tray process (tray.py builds FloatingOrb and OrbControls), so
Denisse is one command: the venv's pythonw on tray.py in the repo, as the Startup shortcut
"Denisse Tray" runs it (that shortcut is left as it is). The venv launcher shows that as two
pythonw processes, both with the same command line; both are hers.

- running(): her processes, by exact command line, never by name alone: an interpreter named in
  process_names with exactly one argument, which taken from that process's own working folder is
  repo/script. The hub (-m atrium live), Orchestra, a worktree's test run (another folder's
  tray.py) and Ollama never match.
- On: starts nothing while she runs (or this hub's own launch is still coming up); else starts
  argv in the repo with no window.
- Off: writes stop_file naming those pids; the tray reads it and quits the way its menu's Quit
  does (stop_request.py), so memory and state files are not cut off mid-write. What still runs
  after stop_wait_s is killed (psutil refuses a pid that was reused since it was seen).

Only the live page's server calls act(): atrium/live.py checks the loopback Host, the same-origin
Origin and the JSON body like its other writes; this checks the page's token (run_claude.TOKEN,
as Restart hub, the loop buttons and Pull KEATS do). One switch at a time. Every path, argv,
name, word and timeout: atrium/config.json "live" -> "denisse" (over config_defaults.json).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import subprocess
import threading
import time
from pathlib import Path

from . import conf, live_probe

HERE = Path(__file__).resolve().parent
_LOCK = threading.Lock()  # one switch at a time
_PENDING: dict = {}  # this hub's last launch: {"proc", "t" (monotonic)}
_SEEN: dict = {}  # the last look at the process list: {"last": (t, view)}, swapped whole


def cfg() -> dict:
    return conf.layered(("live", "denisse"), ("live", "denisse"), ("words",))


def on(c: dict | None = None) -> bool:
    return bool((c or cfg()).get("on"))


def _psutil():
    import psutil
    return psutil


def _abs(p, base: Path) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(str(p))))
    return p if p.is_absolute() else base / p


def repo(c: dict) -> Path:
    return _abs(c["repo"], HERE.parent)


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def running(c: dict | None = None, ps=None) -> list:
    """Denisse's processes now, as psutil.Process objects (their kill() checks the pid was not
    reused). Raises when the process list can't be read at all (psutil missing)."""
    c = c or cfg()
    ps = ps or _psutil()
    names = {str(n).lower() for n in c["process_names"]}
    target = _norm(repo(c) / c["script"])
    out = []
    for p in ps.process_iter(["name"]):
        try:
            if str((p.info or {}).get("name") or "").lower() not in names:
                continue
            cmd = p.cmdline()
            if len(cmd) != 2:
                continue
            if _norm(Path(p.cwd()) / cmd[1]) == target:
                out.append(p)
        except (ps.Error, OSError, ValueError):  # gone, or not ours to read: not hers
            continue
    return out


def _pending(c: dict) -> bool:
    """This hub's own launch, still alive and younger than pending_s."""
    proc, t = _PENDING.get("proc"), _PENDING.get("t", 0.0)
    return bool(proc) and proc.poll() is None and time.monotonic() - t < float(c["pending_s"])


def view(c: dict | None = None, fresh: bool = False, ps=None) -> dict:
    """{"on": True | False | None, "pids": [...], "why": ""}: one look at the process list,
    reused for status_s (every /data asks). None: it could not be read (why says so)."""
    c = c or cfg()
    now = time.monotonic()
    seen = _SEEN.get("last")  # one read: act() clears _SEEN from another request's thread
    if not fresh and seen and now - seen[0] < float(c["status_s"]):
        return dict(seen[1])
    try:
        pids = sorted(p.pid for p in running(c, ps))
        v = {"on": bool(pids) or _pending(c), "pids": pids, "why": ""}
    except Exception as exc:  # noqa: BLE001 -- unknown: the button says so, the page goes on
        v = {"on": None, "pids": [], "why": type(exc).__name__}
    _SEEN["last"] = (now, v)
    return dict(v)


def button(c: dict, v: dict) -> str:
    """The header's switch in its state now."""
    from .board import e
    w = c["words"]
    state = "unknown" if v["on"] is None else "on" if v["on"] else "off"
    title = w[f"title_{state}"].format(why=v.get("why", ""))
    return (f'<button class="theme gm dn{" on" if v["on"] else ""}" id="denisse" type="button" '
            f'aria-pressed="{"true" if v["on"] else "false"}" data-on="{1 if v["on"] else 0}" '
            f'title="{e(title)}" style="--gm:{e(c["colour_on"])};--gm-text:{e(c["colour_on_text"])}">'
            f'{e(w[f"label_{state}"])}</button>')


def page_cfg() -> dict | None:
    """What app.js needs: the path, the token, the state, the button and its words. None: off."""
    c = cfg()
    if not on(c):
        return None
    from . import run_claude
    v = view(c)
    return {"http_path": c["http_path"], "token": run_claude.TOKEN, "on": v["on"], "html": button(c, v),
            "words": {k: c["words"][k] for k in ("busy", "failed")}}


def _stop_file(c: dict) -> Path:
    return _abs(c["stop_file"], repo(c))


def _drop(f: Path) -> None:
    try:
        f.unlink()
    except OSError:
        pass


def start(c: dict, popen=subprocess.Popen, ps=None) -> dict:
    w = c["words"]
    if running(c, ps) or _pending(c):
        return {"ok": True, "on": True, "said": w["already_on"]}
    where = repo(c)
    python = _abs(c["python"], where)
    if not python.is_file():
        return {"ok": False, "on": False, "said": w["no_python"].format(path=python)}
    _drop(_stop_file(c))  # an old request must not close the new tray
    fields = {"python": str(python), "script": str(c["script"])}
    argv = [str(a).format(**fields) for a in c["argv"]]
    kw = {"cwd": str(where), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
          "stderr": subprocess.DEVNULL, "close_fds": True}
    base, extra = live_probe.flags(c.get("creationflags")), live_probe.flags(c.get("breakaway_flags"))
    proc = None
    if extra:  # out of the hub's job, so Denisse does not end with whatever started the hub
        try:
            proc = popen(argv, creationflags=base | extra, **kw)
        except OSError:  # the job forbids breakaway: start her inside it
            proc = None
    if proc is None:
        try:
            proc = popen(argv, creationflags=base, **kw)
        except OSError as exc:  # said, not taken for a bad token
            raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
    _PENDING.clear()
    _PENDING.update(proc=proc, t=time.monotonic())
    return {"ok": True, "on": True, "said": w["started"]}


def stop(c: dict, ps=None, now: dt.datetime | None = None) -> dict:
    w = c["words"]
    ps = ps or _psutil()
    procs = running(c, ps)
    if not procs:
        _PENDING.clear()
        return {"ok": True, "on": False, "said": w["already_off"]}
    f = _stop_file(c)
    f.parent.mkdir(parents=True, exist_ok=True)
    stamp = (now or dt.datetime.now()).isoformat(timespec="seconds")
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps({"pids": sorted(p.pid for p in procs), "at": stamp}), encoding="utf-8")
    os.replace(tmp, f)
    try:
        _, alive = ps.wait_procs(procs, timeout=float(c["stop_wait_s"]))
        forced = bool(alive)
        for p in alive:
            try:
                p.kill()
            except ps.Error:  # ended meanwhile, the pid now belongs to another process, or it is
                pass          # not ours to kill: what is left is said below (still_running)
        if alive:
            _, alive = ps.wait_procs(alive, timeout=float(c["kill_wait_s"]))
    finally:
        _drop(f)  # read and deleted by the tray, or left by one that never looked
    _PENDING.clear()
    if alive:
        return {"ok": False, "on": True, "said": w["still_running"].format(pids=", ".join(str(p.pid) for p in alive))}
    return {"ok": True, "on": False,
            "said": w["forced"].format(s=c["stop_wait_s"]) if forced else w["stopped"]}


def act(body: dict, popen=subprocess.Popen, ps=None) -> dict:
    """The POST's work: {"on": true | false, "token"}. Returns {"ok", "on", "said"}."""
    c = cfg()
    w = c["words"]
    if not on(c):
        raise ValueError(w["off"])
    from . import run_claude
    if not secrets.compare_digest(str(body.get("token", "")), run_claude.TOKEN):
        raise PermissionError("bad token")
    if not isinstance(body.get("on"), bool):
        raise ValueError('the body must be {"on": true} or {"on": false}, with the token')
    if not _LOCK.acquire(timeout=float(c["lock_wait_s"])):
        return {"ok": False, "on": None, "said": w["busy_other"]}
    try:
        return start(c, popen, ps) if body["on"] else stop(c, ps)
    finally:
        _SEEN.clear()  # the next /data looks again
        _LOCK.release()
