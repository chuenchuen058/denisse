"""The Markets card fills itself (Chuen, 25 Nov 2026: the card said markets.json had never been
written, because nothing ran `python -m markets snapshot`).

While `python -m atrium live` runs, a daemon thread here runs that snapshot every interval_min
(retry_min after a failure), with no console window, from this checkout (markets/ writes its
.review/hub/markets.json relative to the repo). Each run is recorded in a small state file under
the served .review (start, end, ok, why, exit code), so the Markets card can say when it last ran
and why it failed, and a second hub (a relaunch overlapping the old one) skips a run still going.

Read-only market data only: the command is markets/' own snapshot (public price data and SEC
EDGAR filings, no broker, no sign-in, no keys typed anywhere); nothing here trades or sends.
Every interval, limit, path, argv and word: config_defaults.json "live" -> "markets_job", under
config.json "live" -> "markets_job".
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import conf, snapshot

_LOCK = threading.Lock()  # one run at a time in this hub
_STARTED: dict = {}  # the scheduler thread of this process, once started


def cfg() -> dict:
    return conf.layered(("live", "markets_job"), ("live", "markets_job"), ("words",))


def on(c: dict | None = None) -> bool:
    return bool((c or cfg()).get("on"))


def _hub() -> Path:
    return snapshot.REVIEW / snapshot._c()["paths"]["hub"]


def state_path(c: dict | None = None) -> Path:
    return _hub() / (c or cfg())["state_file"]


def data_path() -> Path:
    return _hub() / conf.section("live")["markets_file"]


def read_state(c: dict | None = None) -> dict:
    """The last run as its state file tells it; {} when there is none or it cannot be read."""
    try:
        st = json.loads(state_path(c).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return st if isinstance(st, dict) else {}


def _write_state(st: dict, c: dict) -> None:
    p = state_path(c)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex}.tmp")  # unique: two hubs never share one
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _at(st: dict, key: str) -> dt.datetime | None:
    return snapshot._local_dt(st.get(key)) if st.get(key) else None


def _stamp(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def running(st: dict, now: dt.datetime, c: dict) -> bool:
    """A run is under way: started, not ended, and within its own time limit (plus grace), so a
    hub that died mid-run does not block every later one."""
    start = _at(st, "started")
    if not start or (_at(st, "ended") and _at(st, "ended") >= start):
        return False
    return (now - start).total_seconds() < float(c["timeout_s"]) + float(c["stale_run_grace_s"])


def next_due(st: dict, c: dict) -> dt.datetime | None:
    """When the next run is due: None = now (never run). After a failure retry_min, else
    interval_min, after the last start."""
    start = _at(st, "started")
    if not start:
        return None
    gap = c["retry_min"] if st.get("ok") is False else c["interval_min"]
    return start + dt.timedelta(minutes=float(gap))


def due(st: dict, now: dt.datetime, c: dict) -> bool:
    if running(st, now, c):
        return False
    nxt = next_due(st, c)
    return nxt is None or now >= nxt


def argv(c: dict) -> list[str]:
    return [sys.executable if a == "{python}" else str(a) for a in c["argv"]]


def _mtime(p: Path):
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return None


def _why_from(out: str, c: dict) -> str:
    lines = [x.strip() for x in (out or "").splitlines() if x.strip()]
    return lines[-1][: int(c["why_chars"])] if lines else ""


def run_once(now: dt.datetime | None = None, run=subprocess.run, c: dict | None = None) -> dict:
    """Run the snapshot now and record it. Returns the state written. Refused (the state as it
    is, unchanged) while another run holds the lock or the state file says one is under way."""
    c = c or cfg()
    w = c["words"]
    if not _LOCK.acquire(blocking=False):
        return read_state(c)
    try:
        now = now or dt.datetime.now()
        st = read_state(c)
        if running(st, now, c):
            return st
        st = {"started": _stamp(now), "ended": None, "ok": None, "why": "", "exit": None,
              "pid": os.getpid()}
        _write_state(st, c)
        before = _mtime(data_path())
        t0 = time.monotonic()
        try:
            proc = run(argv(c), cwd=str(snapshot.REPO), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=float(c["timeout_s"]),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            st.update(ok=False, why=w["why_timeout"].format(s=c["timeout_s"]))
        except OSError as exc:
            st.update(ok=False, why=w["why_launch"].format(why=f"{type(exc).__name__}: {exc}"))
        else:
            st["exit"] = proc.returncode
            if proc.returncode != 0:
                said = _why_from(proc.stderr, c) or _why_from(proc.stdout, c)
                st.update(ok=False, why=w["why_exit"].format(code=proc.returncode, said=said or w["why_silent"]))
            elif _mtime(data_path()) in (None, before):
                st.update(ok=False, why=w["why_not_written"].format(file=data_path().name))
            else:
                st.update(ok=True)
        st["ended"] = _stamp(now + dt.timedelta(seconds=time.monotonic() - t0))
        _write_state(st, c)
        return st
    finally:
        _LOCK.release()


def tick(now: dt.datetime | None = None, run=subprocess.run) -> dict | None:
    """One look at the clock: run the snapshot when it is due. None: off or not due."""
    c = cfg()
    if not on(c):
        return None
    now = now or dt.datetime.now()
    if not due(read_state(c), now, c):
        return None
    return run_once(now, run, c)


def start(stop: threading.Event | None = None) -> threading.Thread | None:
    """The scheduler thread (one at a time per process): first_delay_s after the hub starts, then
    every check_s it ticks. A tick that raises costs that tick only. None: off. Setting stop ends
    it (live.serve does when the hub stops serving); one that was stopped or has died no longer
    counts as started, so it is neither handed back nor in the way of the next one."""
    t = _STARTED.get("thread")
    if t is not None and t.is_alive() and not _STARTED["stop"].is_set():
        return t
    _STARTED.clear()
    if not on():
        return None
    stop = stop or threading.Event()

    def loop():
        if stop.wait(float(cfg()["first_delay_s"])):
            return
        wait = None
        while True:
            try:
                tick()
            except Exception:  # noqa: BLE001 -- the next tick tries again; the card shows the state
                pass
            try:
                wait = float(cfg()["check_s"])
            except Exception:  # noqa: BLE001 -- config.json unreadable just now: the last wait
                # that was read, or the defaults file's
                if wait is None:
                    wait = float(conf.defaults()["live"]["markets_job"]["check_s"])
            if stop.wait(wait):
                return

    t = threading.Thread(target=loop, name="atrium-markets-job", daemon=True)
    _STARTED.update(thread=t, stop=stop)
    t.start()
    return t


def view(now: dt.datetime) -> dict | None:
    """What the Markets card says about the job, or None while off: {"text", "cls", "state"} for
    its last line, plus the card's own words for a file not written yet and for sample prices."""
    c = cfg()
    if not on(c):
        return None
    w = c["words"]
    line = _line(c, w, now)
    return dict(line, none_missing=w["none_missing"], sample=w["sample"],
                sample_scopes=list(c.get("sample_scopes") or []))


def _line(c: dict, w: dict, now: dt.datetime) -> dict:
    fmt = lambda t: t.strftime(c["time_today"] if t.date() == now.date() else c["time_other"])  # noqa: E731
    st = read_state(c)
    nxt = next_due(st, c)
    nxt_txt = fmt(nxt) if nxt and nxt > now else w["next_soon"]
    if not st:
        return {"text": w["never"].format(every=c["interval_min"]), "cls": "", "state": "never"}
    start, end = _at(st, "started"), _at(st, "ended")
    if running(st, now, c):
        return {"text": w["running"].format(time=fmt(start)), "cls": "", "state": "running"}
    if st.get("ok") is True and end:
        return {"text": w["ok"].format(time=fmt(end), next=nxt_txt), "cls": "", "state": "ok"}
    if st.get("ok") is False:
        return {"text": w["failed"].format(time=fmt(end or start), why=st.get("why") or w["why_silent"], next=nxt_txt),
                "cls": "cant", "state": "failed"}
    # started, never ended, past its limit: the hub that ran it went away mid-run
    return {"text": w["ended"].format(time=fmt(start) if start else "?", next=nxt_txt), "cls": "cant", "state": "ended"}
