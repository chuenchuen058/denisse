"""The header's Refresh button and its key (Chuen, 16 Dec 2026: "i want a refresh key in atrium").

One press runs the same step `python -m atrium snapshot` runs (every table written to
.review/hub/*.json, then the token ledger), rebuilds the board at once and bumps the board's
version, so every open tab gets the new board over the stream it already has. A table that cannot
be built keeps its last file and is named in the answer; the others still update (one bad source
never blanks the page). The server and the coding loops are not touched.

Single-flight: a press while one is running joins it and gets its answer; a press inside
min_gap_s of the last one gets that answer again (throttled) instead of starting another.

Only the live page's own server calls act(): atrium/live.py checks the loopback Host, the
same-origin Origin and the JSON body, and this checks the page's token (run_claude.TOKEN, as the
keats and loop buttons do). Every word, the path, the gap and the timeouts: config_defaults.json
"live" -> "board" -> "refresh", under config.json at the same path. The key is
interactive.keys.refresh.
"""
from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path

from . import board, conf, run_claude, snapshot

_LOCK = threading.Lock()
_RUN: dict | None = None   # the refresh in flight: {"done": Event, "result": dict | None}
_LAST: dict | None = None  # {"t": monotonic when it ended, "result": dict}


def cfg() -> dict:
    return conf.layered(("live", "board", "refresh"), ("live", "board", "refresh"))


def on(c: dict | None = None) -> bool:
    return bool((c or cfg()).get("on"))


def page_cfg() -> dict | None:
    """What app.js needs: the path, the token, the toast time, its words. None: off."""
    c = cfg()
    if not on(c):
        return None
    return {"http_path": c["http_path"], "token": run_claude.TOKEN, "toast_ms": c["toast_ms"],
            "words": dict(c["words"])}


def button() -> str:
    """The header's button ('' while off): a spinner (drawn only while busy) and the label."""
    c = cfg()
    if not on(c):
        return ""
    e, w = board.e, c["words"]
    return (f'<button class="theme" id="refresh" type="button" title="{e(w["title"])}"><span class="spin" aria-hidden="true"></span><span class="lbl">{e(w["label"])}</span></button>')


def _out() -> Path:
    return snapshot.REVIEW / snapshot._c()["paths"]["hub"]


def _work(hub, out: Path) -> dict:
    """The refresh itself: tables, token ledger, then the board. {"ok", "took_s", "failed"}."""
    t0 = time.monotonic()
    failed: dict = {}
    try:
        snapshot.write_tables(out, failed)
    except Exception as exc:  # noqa: BLE001 -- the folder itself: said, and the board still rebuilds
        failed[cfg()["words"]["folder"]] = type(exc).__name__
    try:
        from . import usage_ledger
        usage_ledger.save()
    except Exception as exc:  # noqa: BLE001
        failed[cfg()["words"]["ledger"]] = type(exc).__name__
    try:
        hub.refresh()
    except Exception as exc:  # noqa: BLE001 -- the last good board stays on the page
        failed[cfg()["words"]["board"]] = type(exc).__name__
    return {"ok": not failed, "took_s": round(time.monotonic() - t0, int(cfg()["decimals"])),
            "failed": failed, "throttled": False, "said": ""}


def act(body: dict, hub, out: Path | None = None, work=None) -> dict:
    """The POST's work: {"token"}. Returns {"ok", "took_s", "failed": {source: error}, "throttled",
    "said"}; ok is False when any source failed or the answer did not come in time."""
    global _RUN, _LAST
    c = cfg()
    w = c["words"]
    if not on(c):
        raise ValueError(w["off"])
    if not secrets.compare_digest(str(body.get("token", "")), run_claude.TOKEN):
        raise PermissionError("bad token")
    with _LOCK:
        if _RUN is not None:
            flight = _RUN  # a press while one runs: join it
        elif _LAST and time.monotonic() - _LAST["t"] < float(c["min_gap_s"]):
            return dict(_LAST["result"], throttled=True)
        else:
            flight = _RUN = {"done": threading.Event(), "result": None}
            threading.Thread(target=_run, args=(flight, work or _work, hub, out or _out()),
                             daemon=True, name="atrium-refresh").start()
    if not flight["done"].wait(float(c["timeout_s"])):
        return {"ok": False, "took_s": float(c["timeout_s"]), "failed": {}, "throttled": False,
                "said": w["timeout"]}
    return flight["result"]


def _run(flight: dict, work, hub, out: Path) -> None:
    global _RUN, _LAST
    try:
        result = work(hub, out)
    except Exception as exc:  # noqa: BLE001 -- never leave joiners waiting
        result = {"ok": False, "took_s": 0.0, "failed": {}, "throttled": False,
                  "said": f"{type(exc).__name__}: {exc}"}
    with _LOCK:
        flight["result"] = result
        _LAST = {"t": time.monotonic(), "result": result}
        _RUN = None
    flight["done"].set()
