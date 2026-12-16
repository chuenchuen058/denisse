"""Is the hub running the code on disk? (atrium/ROADMAP.md "Detect outdated backend code", Codex 23 Nov 2026)

live.page_stamp makes an open tab reload when app.js changes, but the Python behind /data is
whatever was imported when the server started: after new code landed, a tab ran the new app.js
against the old Python, and /data lacked the keyboard block and every card's source line, with
nothing on the page saying why. Here:

- Identity: each module the hub has imported from the config's roots (tests skipped), as the size
  and mtime of its file when the server started, or when it was first seen imported after that.
- view(): which of those files differ on disk now (stat only, at most every check_s). Any: the
  page says the hub needs a restart and names them. The page files are one generation per run
  (live.Assets: read at start, served from memory), so app.js and /data are always one version;
  page files changed on disk since are named here too (Codex review 3, 25 Nov 2026).
- request() / relaunch(): the page's Restart hub button (a POST with the page's token). Refused
  while a loop's Start or Stop is being handled, a Start the hub launched has not shown yet, or
  another write is in flight; else the server stops, closes its socket, starts the same command
  line again (the config's drop_args left out) and this process ends. Only this server: coding
  loops run in their own processes and are never signalled, nor Orchestra, nor game mode.
Every root, number and word: atrium/config.json "live" -> "backend" (over config_defaults.json).
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import conf, live_probe

HERE = Path(__file__).resolve().parent
CWD = os.getcwd()  # where this process started: the restarted one starts there too (python -m atrium)


def cfg() -> dict:
    """ "live" -> "backend" laid over the defaults file's, so an older config copy still has it."""
    return conf.layered(("live", "backend"), ("live", "backend"))


def _roots(c: dict) -> list[str]:
    """Each root as given (made absolute) and resolved. A module's __file__ keeps the spelling it was
    imported by, which resolve() can change: an 8.3 short name (C:\\Users\\RUNNER~1 on the GitHub
    runner) comes back long, and then no module matched its own root (CI, 16 Dec 2026)."""
    out = []
    for r in c.get("roots") or []:
        p = Path(os.path.expandvars(os.path.expanduser(str(r))))
        p = p if p.is_absolute() else HERE.parent / p
        for form in (os.path.abspath(p), str(p.resolve())):
            if os.path.normcase(form) not in out:
                out.append(os.path.normcase(form))
    return out


def loaded(c: dict) -> list[str]:
    """The source files of the modules this process has imported from the hub's roots."""
    roots, skip, out = _roots(c), c.get("skip") or [], set()
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None)
        if not f or not str(f).endswith(".py"):
            continue
        f = os.path.abspath(f)
        nf = os.path.normcase(f)
        if any(nf.startswith(r + os.sep) for r in roots) and not any(
                fnmatch.fnmatch(os.path.basename(f), s) for s in skip):
            out.add(f)
    return sorted(out)


def _stat(f: str):
    try:
        s = os.stat(f)
        return s.st_mtime_ns, s.st_size
    except OSError:
        return None  # gone: that differs from what was imported too


class Identity:
    """The code this server runs: taken when it starts, compared with the disk on check()."""

    def __init__(self, page: str = "", clock=time.monotonic):
        self.started = dt.datetime.now()
        self.page = page  # live.page_stamp() when it started: a tab on other page files has newer ones
        self.files: dict[str, tuple | None] = {}
        self.changed: list[str] = []
        self.at = None
        self.clock = clock
        self.lock = threading.Lock()
        self._see(cfg())

    def _see(self, c: dict) -> None:
        for f in loaded(c):  # one imported since the last look is taken as it is now
            if f not in self.files:
                self.files[f] = _stat(f)

    def check(self, force: bool = False) -> list[str]:
        """The files that differ on disk from what this server imported (stat at most every check_s)."""
        c = cfg()
        with self.lock:
            now = self.clock()
            if force or self.at is None or now - self.at >= float(c["check_s"]):
                self._see(c)
                self.changed = sorted(f for f, s in self.files.items() if _stat(f) != s)
                self.at = now
            return list(self.changed)


def _name(f: str) -> str:
    try:
        return Path(f).relative_to(HERE.parent).as_posix()
    except ValueError:
        return Path(f).name


def view(ident: Identity, pages=()) -> dict:
    """What the page's stamp carries: {"stale": False}, or the restart notice's parts and words.
    pages: the page files changed on disk since this run read the ones it serves (live.Assets);
    they too need a restart, and are named with the Python files."""
    c = cfg()
    changed = ident.check() + sorted(pages)
    if not changed:
        return {"stale": False, "page": ident.page}
    w, fmt = c["words"], c["time_format"]
    names = [_name(f) for f in changed]
    cap = max(1, int(c["files_max"]))
    what = c["files_join"].join(names[:cap])
    if len(names) > cap:
        what = c["files_more"].format(what=what, n=len(names) - cap)
    times = [s[0] for s in map(_stat, changed) if s]
    when = dt.datetime.fromtimestamp(max(times) / 1e9).strftime(fmt) if times else w["when_unknown"]
    fields = {"files": what, "n": len(names), "started": ident.started.strftime(fmt), "changed": when}
    return {"stale": True, "page": ident.page, "n": len(names),
            "text": w["stale"].format(**fields), "newer": w["stale_newer_page"].format(**fields)}


# -- the restart -------------------------------------------------------------------------
_LOCK = threading.Lock()


def page_cfg() -> dict | None:
    """What app.js needs for the Restart hub button: the path, the token, the words. None: no button."""
    c = cfg()
    r = c.get("restart") or {}
    if not r.get("on"):
        return None
    from . import run_claude
    return {"http_path": r["http_path"], "token": run_claude.TOKEN,
            "words": {k: c["words"][k] for k in r["page_words"]}}


def command(c: dict | None = None) -> list[str] | None:
    """The command line this process was started with (python's own flags kept), minus drop_args."""
    c = c or cfg()
    argv = getattr(sys, "orig_argv", None)
    if not argv or not sys.executable:
        return None
    drop = set(c["restart"].get("drop_args") or [])
    return [sys.executable, *[a for a in argv[1:] if a not in drop]]


def busy() -> bool:
    """A loop control the hub is still handling (atrium/loop.py), which a restart would forget."""
    from . import loop
    try:
        return loop.controls_busy()
    except Exception:  # noqa: BLE001 -- unknown is not safe
        return True


def request(body: dict, server) -> dict:
    """The POST's work: {"token"}. Says why not, or marks the server to start again once it has
    stopped (relaunch()) and stops it after delay_s, so this answer reaches the page first.

    Admission is one step under the server's write lock (live.LiveServer.counting, the lock every
    POST takes to count itself in): no other write in flight, no loop control pending, then
    draining is set, so a write arriving a moment later is refused instead of slipping in after
    the check (Codex review 3, 25 Nov 2026). This POST is itself one of server.inflight."""
    c = cfg()
    r, w = c.get("restart") or {}, c["words"]
    if not r.get("on"):
        raise ValueError(w["off"])
    from . import run_claude
    if not secrets.compare_digest(str(body.get("token", "")), run_claude.TOKEN):
        raise PermissionError("bad token")
    argv = command(c)
    if not argv:
        return {"ok": False, "said": w["no_command"]}
    why = admit(server, argv, own=1)
    if why:
        return {"ok": False, "said": w[why]}

    def stop():
        time.sleep(float(r["delay_s"]))
        server.shutdown()  # serve_forever returns; live.serve closes the socket, then relaunch()

    threading.Thread(target=stop, name="atrium-hub-restart", daemon=True).start()
    return {"ok": True, "said": w["restarting"]}


def admit(server, argv: list[str], own: int = 0) -> str | None:
    """Let one restart in, or say why not ("already" / "busy", keys of the words). One step under
    the server's write lock: no other write in flight (own: the asker's own POSTs among them), no
    loop control pending; then the command line is recorded and draining set, so no write slips
    in after the check. The caller then stops the server. Restart hub and the hub's own relaunch
    for new code (atrium/upkeep.py) both come through here."""
    with getattr(server, "counting", None) or _LOCK:
        if getattr(server, "relaunch", None) or getattr(server, "draining", False):
            return "already"
        if getattr(server, "inflight", own) - own > 0 or busy():
            return "busy"
        server.relaunch = {"argv": argv, "cwd": CWD}
        server.draining = True
    return None


def relaunch(server, popen=subprocess.Popen) -> bool:
    """After the server closed its socket: start the recorded command line, if one was asked for.
    True when it started (this process then ends); an OSError is the caller's to handle."""
    rec = getattr(server, "relaunch", None)
    if not rec:
        return False
    flags = live_probe.flags(cfg()["restart"].get("creationflags"))
    popen(rec["argv"], cwd=rec["cwd"], creationflags=flags, close_fds=True)
    return True
