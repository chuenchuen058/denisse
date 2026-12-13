"""Watchdog: Orchestra never sits quiet for long without saying so (Chuen, 12 Dec 2026: "write it so
that it won't happen again").

What went wrong before: the queue had no runnable work from 17 Nov to 11 Dec (the planner's only live
source was empty and it logged that once), and game mode stayed on for a day (9-10 Dec). Nothing told
Chuen either time.

Every tick (game mode included) step() records since when each of these has been true and, once one has
lasted longer than its limit in orchestra/config.json "watchdog", turns it into an alert:
  - no_work: no runnable Queue: auto task and nothing running (the planner had nothing to make);
  - paused: dispatch paused (campaign.py pause, or a pause nobody resumed);
  - game_mode: game mode still on.
Alerts go to runner.log (one WATCHDOG line, again only every repeat_log_hours) and into hot.md
"Waiting on Chuen" (runner passes alerts() to aftercare.waiting_lines), which every agent and the
Atrium hub read. The state file is .review/<watchdog.file>. Every word and limit: config "watchdog".
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path


def _parse(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(review: Path, cfg: dict) -> dict:
    try:
        d = json.loads((Path(review) / cfg["file"]).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(review: Path, cfg: dict, data: dict) -> None:
    p = Path(review) / cfg["file"]
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def track(data: dict, key: str, active: bool, now: dt.datetime, since: str | None = None) -> None:
    """data["since"][key] = when `key` became true (or the given since); dropped once it is false."""
    s = data.setdefault("since", {})
    if not active:
        s.pop(key, None)
    elif since:
        s[key] = since
    else:
        s.setdefault(key, _iso(now))


def alerts(data: dict, now: dt.datetime, cfg: dict) -> list[tuple[str, str]]:
    """(key, "- ..." line) per condition that has lasted longer than its limit (config watchdog.limits_hours)."""
    out = []
    for key, limit in cfg["limits_hours"].items():
        if key.startswith("_"):
            continue
        since = _parse((data.get("since") or {}).get(key))
        if not since:
            continue
        hours = (now - since).total_seconds() / 3600
        if hours >= float(limit):
            out.append((key, cfg["lines"][key].format(hours=int(hours), since=since.strftime(cfg["time_format"]))))
    return out


def step(review: Path, cfg: dict, now: dt.datetime, *, no_work: bool | None, paused_since: str | None,
         game_mode_since: str | None, log) -> list[str]:
    """Record this tick, log new or repeating alerts, return the alert lines. no_work None = not known
    this tick (game mode: the queue is not read), so its record is left as it was. Never raises."""
    try:
        data = load(review, cfg)
        if no_work is not None:
            track(data, "no_work", no_work, now)
        track(data, "paused", bool(paused_since), now, paused_since)
        track(data, "game_mode", bool(game_mode_since), now, game_mode_since)
        found = alerts(data, now, cfg)
        lines, keys = [l for _, l in found], [k for k, _ in found]
        last = _parse(data.get("logged_at"))
        changed = keys != data.get("alert_keys")  # the hours in the text change every tick; the conditions don't
        if lines and (changed or not last or (now - last).total_seconds() >= 3600 * float(cfg["repeat_log_hours"])):
            log(cfg["log_prefix"] + " " + " ".join(l.lstrip("- ") for l in lines))
            data["logged_at"] = _iso(now)
        if not keys and data.get("alert_keys"):
            log(cfg["log_prefix"] + " " + cfg["clear_word"])
        data["alerts"], data["alert_keys"] = lines, keys
        save(review, cfg, data)
        return lines
    except Exception as e:  # noqa: BLE001 -- the watchdog must never stop a tick
        log(f"{cfg.get('log_prefix', 'WATCHDOG')} failed: {type(e).__name__}: {e}")
        return []


def current(review: Path, cfg: dict) -> list[str]:
    """The alert lines from the last tick (for hot.md "Waiting on Chuen")."""
    return list(load(review, cfg).get("alerts") or [])
