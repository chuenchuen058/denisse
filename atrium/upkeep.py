"""The hub keeps its own data fresh (atrium/ROADMAP.md "Atrium keeps its own data fresh", Chuen
25 Nov 2026: "I want it automated").

Left alone, the page's tables wait for someone to run `python -m atrium snapshot`, and the live
server runs older code than the last atrium commit until it is restarted (25 Nov 2026: started
15:54, last commit 16:47). While `python -m atrium live` runs, one daemon thread (Upkeep) does
both, every tick_s:

- Snapshot: runs the snapshot step in its own process (this Python, the config's argv, in the
  repo, no window) every every_s; one that runs past timeout_s is killed. Not while game mode is
  on (skip_in_game_mode): it then runs once game mode ends. Its own process, so a slow or failing
  snapshot never holds up or breaks the page, and it always runs the code on disk.
- Relaunch: when the hub's own code differs on disk from what this process imported
  (backend.Identity, the check behind the Restart hub notice) and has not moved for settle_s,
  the new code is checked first (every changed file compiles; check_argv imports the hub in a
  fresh process), then this server restarts the way Restart hub does (backend.admit: once no
  write is in flight and no loop Start/Stop is pending; idle tabs are cut, streams end, and the
  page reconnects by itself). Coding loops, Orchestra and game mode are never touched.
- Guard against restart loops: at most max restarts in window_s, counted from the log, so a
  hub that keeps restarting into code that keeps changing stops after max. A failed check or a
  failed start waits retry_after_s before the next try. The Restart hub button still works.
- Log: each refresh and restart is one JSON line of log.file (inside .review); view() gives the
  page's 'last updated' line its tail from the newest of each, so the page shows what was done.
Every interval, limit, path and word: atrium/config.json "live" -> "upkeep" (over the defaults).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import backend, conf, live_probe, snapshot

REPO = Path(__file__).resolve().parent.parent
_LOG_LOCK = threading.Lock()


def cfg() -> dict:
    """ "live" -> "upkeep" laid over the defaults file's, block by block."""
    return conf.layered(("live", "upkeep"), ("live", "upkeep"))


_flags = live_probe.flags  # creation flags by name, the one copy (atrium/live_probe.py)


def _short(text: str, c: dict) -> str:
    text = " ".join(str(text).split())
    n = max(1, int(c["why_chars"]))
    return text if len(text) <= n else text[: n - 1] + "…"


# -- the log ----------------------------------------------------------------------
def log_path(c: dict | None = None) -> Path:
    return snapshot.REVIEW / (c or cfg())["log"]["file"]  # REVIEW read at call time: a test's temp one


def read(c: dict | None = None) -> list[dict]:
    """The log's entries, oldest first; [] when there is none. A broken line is skipped."""
    p = log_path(c)
    try:
        text = snapshot.read_text(p)
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and isinstance(e.get("at"), str):
            out.append(e)
    return out


def record(entry: dict, c: dict | None = None) -> None:
    """Add one entry (the newest keep kept), written aside and swapped in. Best effort: a log
    that cannot be written costs the page its line, never the refresh or the restart."""
    c = c or cfg()
    p = log_path(c)
    with _LOG_LOCK:
        try:
            lines = [json.dumps(e, ensure_ascii=False) for e in read(c)] + [json.dumps(entry, ensure_ascii=False)]
            keep = max(1, int(c["log"]["keep"]))
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text("\n".join(lines[-keep:]) + "\n", encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass


def _when(e: dict):
    try:
        return dt.datetime.fromisoformat(e["at"])
    except (KeyError, TypeError, ValueError):
        return None


def restarts(entries: list[dict], now: dt.datetime, c: dict) -> int:
    """Restarts this hub began for new code within window_s of now (each counts, whether or not
    the new process then started: a restart loop is the thing being guarded)."""
    window = float(c["relaunch"]["window_s"])
    n = 0
    for e in entries:
        at = _when(e)
        if e.get("kind") == "relaunch" and e.get("began") and at and 0 <= (now - at).total_seconds() <= window:
            n += 1
    return n


def view(stale: bool = False, now: dt.datetime | None = None) -> dict:
    """The tail of the page's 'last updated' line: the newest snapshot and the newest restart,
    each while it is recent (show.*_s), and that restarting is paused when it is (stale: the
    hub's code is out of date right now). warn: one of those is a failure."""
    c = cfg()
    if not c.get("on"):
        return {"text": "", "warn": False}
    now = now or dt.datetime.now()
    w, fmt, entries = c["words"], c["time_format"], read(c)
    parts, warn = [], False
    for kind, show in (("snapshot", "snapshot_s"), ("relaunch", "relaunch_s")):
        last = next((e for e in reversed(entries) if e.get("kind") == kind), None)
        at = _when(last) if last else None
        if not at or (now - at).total_seconds() > float(c["show"][show]):
            continue
        ok = bool(last.get("ok"))
        key = {"snapshot": ("snapshot_ok", "snapshot_failed"), "relaunch": ("relaunched", "relaunch_failed")}[kind]
        parts.append(w[key[0] if ok else key[1]].format(time=at.strftime(fmt), why=last.get("why", ""),
                                                         files=last.get("files", "")))
        warn = warn or not ok
    r = c["relaunch"]
    n = restarts(entries, now, c)
    if stale and r.get("on") and n >= int(r["max"]):
        parts.append(w["paused"].format(n=n, min=round(float(r["window_s"]) / 60)))
        warn = True
    return {"text": "".join(w["join"] + p for p in parts), "warn": warn}


# -- checking new code before restarting into it ------------------------------------
def preflight(changed: list[str], c: dict, run=subprocess.run) -> str | None:
    """None when the new code loads; else why not, short. Each changed file must compile (a
    half-written save or a syntax error), then check_argv must run cleanly in a fresh process."""
    for f in changed:
        if not f.endswith(".py") or not os.path.exists(f):
            continue  # a removed module: the import below says whether it still mattered
        try:
            compile(Path(f).read_bytes(), f, "exec")
        except (SyntaxError, ValueError) as e:
            return f"{backend._name(f)}: {type(e).__name__} line {getattr(e, 'lineno', '?')}"
        except OSError as e:
            return f"{backend._name(f)}: {type(e).__name__}"
    r = c["relaunch"]
    try:
        p = run([sys.executable, *r["check_argv"]], cwd=str(REPO), capture_output=True,
                timeout=float(r["check_timeout_s"]), creationflags=_flags(r.get("creationflags")))
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    if p.returncode:
        err = (p.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return err[-1] if err else c["words"]["exit"].format(code=p.returncode)
    return None


# -- the thread --------------------------------------------------------------------
class Upkeep:
    """One per hub process (live.serve starts it). tick() is one step; the thread calls it every
    tick_s. clock: monotonic seconds; now: the wall clock the log is written in; popen / run /
    check / gamemode: what it starts, how it checks new code and reads game mode (tests fake them)."""

    def __init__(self, server, clock=time.monotonic, now=dt.datetime.now, popen=subprocess.Popen,
                 check=None, gamemode=None):
        c = cfg()
        self.server = server
        self.clock, self.now, self.popen = clock, now, popen
        self.check = check or (lambda changed, cc: preflight(changed, cc))
        self.gamemode = gamemode or _gamemode_on
        self.next_snap = clock() + float(c["snapshot"]["first_after_s"])
        self.proc = self.proc_at = self.err = None  # the snapshot running now, since when, its stderr file
        self.seen = self.since = None  # the changed files (and their stats) last seen, since when
        self.hold_until = 0.0  # after a failed check or start: no try before this
        self.stop = threading.Event()
        self.thread = None

    # the hub whose code is checked: the server's (live.serve keeps it across a failed restart)
    def _code(self):
        hub = getattr(getattr(self.server, "RequestHandlerClass", None), "hub", None)
        return getattr(hub, "code", None)

    def start(self) -> "Upkeep":
        self.thread = threading.Thread(target=self._loop, name="atrium-upkeep", daemon=True)
        self.thread.start()
        return self

    def _loop(self) -> None:
        while True:
            try:
                tick_s = float(cfg()["tick_s"])
            except Exception:  # noqa: BLE001 -- an unreadable config: try again in a while
                tick_s = 60.0
            if self.stop.wait(tick_s):
                return
            try:
                self.tick()
            except Exception:  # noqa: BLE001 -- upkeep never takes the hub down with it
                pass

    def tick(self) -> None:
        c = cfg()
        if not c.get("on"):
            return
        self._snapshot(c)
        self._relaunch(c)

    def _log(self, c: dict, **entry) -> None:
        record(dict(at=self.now().isoformat(timespec="seconds"), **entry), c)

    # -- the snapshot --------------------------------------------------------------
    def _snapshot(self, c: dict) -> None:
        s, t = c["snapshot"], self.clock()
        if self.proc is not None:
            code = self.proc.poll()
            if code is None:
                if t - self.proc_at < float(s["timeout_s"]):
                    return
                try:
                    self.proc.kill()
                    self.proc.wait(float(s["kill_wait_s"]))
                except Exception:  # noqa: BLE001 -- gone already, or will be
                    pass
                why = c["words"]["timeout"].format(s=round(float(s["timeout_s"])))
                self._done(c, False, why)
                return
            self._done(c, code == 0, "" if code == 0 else self._why(c, code))
            return
        if not s.get("on") or t < self.next_snap:
            return
        if s.get("skip_in_game_mode") and self.gamemode():
            return  # tried each tick: it runs as soon as game mode ends
        err = snapshot.REVIEW / c["log"]["err_file"]
        try:
            err.parent.mkdir(parents=True, exist_ok=True)
            with open(err, "wb") as fh:  # the child's own handle: no pipe to fill up and stall it
                self.proc = self.popen([sys.executable, *s["argv"]], cwd=str(REPO), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=fh,
                                       creationflags=_flags(s.get("creationflags")))
            self.proc_at, self.err = t, err
        except OSError as e:
            self.proc = None
            self.next_snap = t + float(s["every_s"])
            self._log(c, kind="snapshot", ok=False, why=_short(f"{type(e).__name__}: {e}", c))

    def _why(self, c: dict, code: int) -> str:
        try:
            lines = self.err.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        except (OSError, AttributeError):
            lines = []
        return lines[-1] if lines else c["words"]["exit"].format(code=code)

    def _done(self, c: dict, ok: bool, why: str) -> None:
        self.next_snap = self.proc_at + float(c["snapshot"]["every_s"])
        self.proc = None
        self._log(c, kind="snapshot", ok=ok, why=_short(why, c))

    # -- the relaunch --------------------------------------------------------------
    def _relaunch(self, c: dict) -> None:
        r = c["relaunch"]
        code = self._code()
        if not r.get("on") or code is None:
            return
        changed = code.check()
        t = self.clock()
        if not changed:
            self.seen = self.since = None
            return
        key = tuple((f, backend._stat(f)) for f in changed)
        if key != self.seen:  # new, or still being written: wait until it holds still
            self.seen, self.since = key, t
            return
        if t - self.since < float(r["settle_s"]) or t < self.hold_until or self.proc is not None:
            return  # a snapshot of ours still running is seen to its end (and logged) first
        if restarts(read(c), self.now(), c) >= int(r["max"]):
            return  # paused: view() says so on the page; the Restart hub button still works
        b = backend.cfg()
        names = [backend._name(f) for f in changed]
        files = b["files_join"].join(names[:max(1, int(b["files_max"]))])
        if len(names) > max(1, int(b["files_max"])):
            files = b["files_more"].format(what=files, n=len(names) - max(1, int(b["files_max"])))
        why = self.check(changed, c)
        if why:
            self.hold_until = t + float(r["retry_after_s"])
            self._log(c, kind="relaunch", ok=False, began=False, files=files,
                      why=_short(c["words"]["check_failed"].format(why=why), c))
            return
        argv = backend.command()
        if not argv:
            self.hold_until = t + float(r["retry_after_s"])
            self._log(c, kind="relaunch", ok=False, began=False, files=files, why=c["words"]["no_command"])
            return
        if backend.admit(self.server, argv):
            return  # a write or a loop control in flight: tried again next tick
        self._log(c, kind="relaunch", ok=True, began=True, files=files)
        self.server.shutdown()  # serve_forever returns; live.run closes the socket, then starts argv

    def failed(self, server, exc: BaseException) -> None:
        """The new hub could not be started (live.serve serves on, on a new server): say so, and
        wait retry_after_s before trying again."""
        c = cfg()
        self.hold_until = self.clock() + float(c["relaunch"]["retry_after_s"])
        self._log(c, kind="relaunch", ok=False, began=False, why=_short(f"{type(exc).__name__}: {exc}", c))
        # the new server last: whoever sees it (another thread) also sees the failure recorded
        self.server = server


def _gamemode_on() -> bool:
    from . import live
    return bool(live.gamemode_view().get("on"))
