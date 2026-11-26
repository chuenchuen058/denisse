"""Is `python -m atrium live` up, and start it hidden when it is not.

Shared by the hub app (scripts/atrium_app.pyw, when Chuen opens it) and Orchestra's runner
(orchestra/runner.py atrium_live_step, every tick), so both look at the same address the same
way and start the same command. Ported on 26 Nov 2026 from the parked branch
review/2026-11-15T1407-atrium-hub-orchestra-restarts-the-live-server-when.

Two questions, on purpose:
- listening(): does anything accept a connection on the hub's address? The runner asks this
  one. Nothing listening is the only case a new hub can fix (it could not bind a taken port),
  and a connect costs the hub nothing, where a GET of the page data every tick would make it
  build a page nobody is looking at.
- answering(): does the probe path return 200? The hub app asks this one, since it is about to
  show the page.

A hub restarting itself (atrium/upkeep.py for new code, the Restart hub button) stops listening
for a moment; the runner asks twice, some seconds apart, before it starts one. The start names
the port outright (start_args' {port}): `atrium live` given a port never moves to the next free
one, so a start that loses a race for the port ends instead of becoming a second hub elsewhere.

Host and port are atrium/config.json "live"; everything else is "live" -> "probe", laid over
atrium/config_defaults.json. Imports only atrium.conf: the runner loads this on every tick.
"""
from __future__ import annotations

import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

from atrium import conf

REPO = Path(__file__).resolve().parent.parent


def cfg() -> dict:
    """ "live" -> "probe" laid over the defaults file's, so an older config copy still has it."""
    return conf.layered(("live", "probe"), ("live", "probe"))


def flags(names) -> int:
    """subprocess creation flags by name (a name this platform lacks counts as 0)."""
    out = 0
    for name in names or []:
        out |= int(getattr(subprocess, name, 0) or 0)
    return out


def url(live: dict | None = None) -> str:
    live = live or conf.section("live")
    return f"http://{live['host']}:{live['port']}/"


def listening(timeout: float | None = None) -> bool:
    """True if something accepts a connection on the hub's host and port within the timeout."""
    with conf.held():
        live, t = conf.section("live"), cfg()["timeout_s"] if timeout is None else timeout
    try:
        with socket.create_connection((live["host"], int(live["port"])), timeout=float(t)):
            return True
    except OSError:  # refused, timed out, unreachable: nothing is serving there
        return False


def answering(timeout: float | None = None) -> bool:
    """True if the live server returns 200 on its probe path within the timeout."""
    with conf.held():
        live, c = conf.section("live"), cfg()
    t = c["timeout_s"] if timeout is None else timeout
    try:
        with urllib.request.urlopen(url(live) + c["path"], timeout=float(t)) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001 -- refused, timed out, reset, an error page: all "not answering"
        return False


def windowless(python: str | Path | None = None) -> Path:
    """The interpreter that opens no console: windowless_exe next to `python` (the venv's), or
    `python` itself when there is none there (it already is the windowless one, or not Windows)."""
    exe = Path(python or sys.executable)
    alt = exe.with_name(cfg()["windowless_exe"])
    return alt if alt.is_file() else exe


def start_hidden(python: str | Path | None = None, popen=subprocess.Popen):
    """Start the live server detached, with no window and no inherited console output."""
    with conf.held():
        live, c = conf.section("live"), cfg()
        exe = windowless(python)
    args = [str(a).format(host=live["host"], port=live["port"]) for a in c["start_args"]]
    kw = {"cwd": REPO, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    base, extra = flags(c.get("creationflags")), flags(c.get("breakaway_flags"))
    if extra:  # out of Task Scheduler's job, so the runner's tick ending cannot take the hub down
        try:
            return popen([str(exe), *args], creationflags=base | extra, **kw)
        except OSError:  # the job forbids breakaway: start it inside the job
            pass
    return popen([str(exe), *args], creationflags=base, **kw)
