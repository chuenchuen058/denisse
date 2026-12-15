"""Each card's own sources and how old they are (atrium/ROADMAP.md "Expose each source's freshness",
Codex review 20 Nov 2026).

The header's "last updated hh:mm" is when the board was last built; a card built a minute ago can
still show a state.json the runner last wrote days ago. So every card the config maps gets one
small line of its own at its foot: its sources' age, a source that could not be read, one older than
its threshold, one with no time of its own, and (live.dress) game mode's freeze. The line opens on a
click into one row per source: when it was written (its mtime, or a newest-of for a folder or a
glob), when this server last read it, and why a time is missing. Names and times only: nothing of a
source's contents is shown. Every source, card mapping, threshold, time format, class and word:
atrium/config.json "live" -> "board" -> "freshness" over atrium/config_defaults.json "live" -> "board" -> "freshness".
"""
from __future__ import annotations

import datetime as dt
import glob
import html
import re
from pathlib import Path

from . import conf, context, snapshot

# source key -> (when this server last read it whole, the source's own time then). Process memory:
# a read that fails later says when the last good one was; a restart forgets (and says so).
_seen: dict[str, tuple[dt.datetime, dt.datetime | None]] = {}


def cfg() -> dict:
    """ "live" -> "board" -> "freshness" over the defaults file's "live" -> "board" -> "freshness", dict by
    dict, so a config copy older than this line still gets it (or, with neither, no line at all)."""
    return conf.layered(("live", "board", "freshness"), ("live", "board", "freshness"))


def e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def _root(name: str) -> Path:
    from . import board
    if name == "review":
        return snapshot.REVIEW
    if name == "vault":
        return context.VAULT
    return board._path(name)  # "repo" or any configured folder: ~, %VARS%, relative to this checkout


def _paths(src: dict, b: dict) -> list[Path]:
    """The files a source stands for: its path(s) under its root (a glob = every match), or the
    Projects card's roadmaps and repo heads, or the Loop card's logs."""
    from . import board, loop
    kind = src.get("kind", "file")
    if kind == "projects":
        return board.project_files()
    if kind == "loops":
        return loop.watch_files()
    paths = src.get("path") or []
    root = _root(src.get("root", "review"))
    out = []
    for p in [paths] if isinstance(paths, str) else paths:
        p = str(p).format(ledger=b["tokens"]["ledger"])
        if glob.has_magic(p):
            out += sorted(root.glob(p))
        else:
            out.append(root / p)
    return out


def _mtime(p: Path, entries: bool) -> float | None:
    """p's mtime; a folder's newest of itself and its entries (a task file edited in place moves
    only its own). None when it is not there."""
    try:
        t = p.stat().st_mtime
    except OSError:
        return None
    if entries and p.is_dir():
        try:
            for q in p.iterdir():
                try:
                    t = max(t, q.stat().st_mtime)
                except OSError:
                    pass
        except OSError:
            pass
    return t


def _check(src: dict, paths: list[Path]) -> str:
    """"" when the source reads whole, else why not (the live board's source_why keys)."""
    how = src.get("read", "stat")
    if not paths:
        return "missing"
    if how == "any":  # several files of which some may rightly be absent (a loop's STOP file)
        return "" if any(p.exists() for p in paths) else "missing"
    for p in paths:
        if how == "json":
            data, bad = snapshot.read_json(p)
            if not bad and not isinstance(data, dict):
                bad = "not_object"
            if bad:
                return bad
        elif how == "text":
            try:
                snapshot.read_text(p)
            except FileNotFoundError:
                return "missing"
            except OSError:
                return "unreadable"
        elif not p.exists():
            return "missing"
    return ""


def status(key: str, src: dict, x: dict, b: dict, c: dict) -> dict:
    """One source now: {key, name, state, at (its own time), read (last whole read), why}.
    state: ok / stale (older than stale_after_s) / failed / unknown (read, but no time of its own)
    / live (asked afresh at every build). A snapshot table of its tables that failed this build
    (live.collect's failed) is a failed read too."""
    now = x["now"]
    kind = src.get("kind", "file")
    out = {"key": key, "name": src.get("name", key), "at": None, "read": None, "why": "",
           "limit_s": src.get("stale_after_s")}
    failed = x.get("failed") or {}
    bad_table = next((t for t in src.get("tables") or [] if t in failed), None)
    if bad_table:
        why = "table"
        out["why"] = c["words"]["why_table"].format(table=bad_table, why=failed[bad_table])
    elif kind in ("live", "unknown"):
        why = ""
    else:
        try:
            paths = _paths(src, b)
            why = _check(src, paths)
        except Exception as exc:  # noqa: BLE001 -- a bad source entry is its own row, never the card's
            paths, why = [], type(exc).__name__
        if not why:
            times = [t for t in (_mtime(p, bool(src.get("entries", True))) for p in paths) if t is not None]
            out["at"] = dt.datetime.fromtimestamp(max(times)) if times else None
    if why:
        out["state"] = "failed"
        out["why"] = out["why"] or why
        last = _seen.get(key)
        if last:
            out["read"], out["at"] = last
        return out
    if kind == "live":
        out["state"], out["read"] = "live", now
        return out
    out["read"] = now
    _seen[key] = (now, out["at"])
    if out["at"] is None:
        out["state"] = "unknown"
    elif out["limit_s"] and (now - out["at"]).total_seconds() > out["limit_s"]:
        out["state"] = "stale"
    else:
        out["state"] = "ok"
    return out


def gather(x: dict, b: dict, c: dict | None = None) -> dict[str, dict]:
    """Every configured source's status once per build (several cards share state.json).
    While Orchestra is paused (x["idle_paused"]), a source of paused.sources that is only old
    (stale) is "paused" instead: Orchestra is not writing it, so its age is said once, in the
    header (paused_notice), not on every card it feeds (Chuen, 25 Nov 2026)."""
    c = c or cfg()
    out = {}
    for key, src in (c.get("sources") or {}).items():
        if key.startswith("_") or not isinstance(src, dict):
            continue
        try:
            out[key] = status(key, src, x, b, c)
        except Exception as exc:  # noqa: BLE001 -- that source's row says so; the others stand
            out[key] = {"key": key, "name": src.get("name", key), "state": "failed", "at": None, "read": None,
                        "why": type(exc).__name__, "limit_s": None}
    p = c.get("paused") or {}
    if x.get("idle_paused") and p.get("sources"):
        for key in p["sources"]:
            if key in out and out[key]["state"] == "stale":
                out[key] = dict(out[key], state="paused")
    return out


def paused_notice(seen: dict[str, dict], now: dt.datetime, idle: str, c: dict) -> str:
    """The one line, under the header, for the sources gather() marked paused: why Orchestra
    is not writing them and how old the oldest is. '' when none is."""
    p = c.get("paused") or {}
    rows = [s for s in seen.values() if s.get("state") == "paused" and s.get("at")]
    if not rows or not p.get("notice"):
        return ""
    oldest = min(rows, key=lambda s: s["at"])
    names = p.get("join", ", ").join(s["name"] for s in sorted(rows, key=lambda s: s["at"]))
    text = p["notice"].format(idle=idle, names=names, age=_age((now - oldest["at"]).total_seconds(), c))
    return f'<div class="{e(p.get("class", ""))}" data-section="paused_sources">{e(text)}</div>'


def _age(seconds: float, c: dict) -> str:
    s = max(0, seconds)
    for size, word in c["ages"]:
        if s >= size:
            return word.format(n=int(s // size))
    return c["words"]["age_now"]


def _time(t: dt.datetime | None, now: dt.datetime, c: dict) -> str:
    if t is None:
        return ""
    return t.strftime(c["time_today"] if t.date() == now.date() else c["time_other"])


def _row(s: dict, now: dt.datetime, c: dict, why_words: dict) -> str:
    w = c["words"]
    at, read = _time(s["at"], now, c), _time(s["read"], now, c)
    age = _age((now - s["at"]).total_seconds(), c) if s["at"] else ""
    st = s["state"]
    if st == "failed":
        why = why_words.get(s["why"], s["why"])
        text = w["row_failed"].format(name=s["name"], why=why)
        text += w["row_last_read"].format(read=read) if read else w["row_never_read"]
        if at:
            text += w["row_written"].format(time=at, age=age)
    elif st == "live":
        text = w["row_live"].format(name=s["name"])
    elif st == "unknown":
        src = (c.get("sources") or {}).get(s["key"]) or {}
        text = w["row_unknown"].format(name=s["name"], read=read, why=src.get("no_time") or w["no_time"])
    else:
        text = w["row_ok"].format(name=s["name"], time=at, age=age, read=read)
        if st == "stale":
            text += w["row_stale"].format(limit=_age(s["limit_s"], c))
        elif st == "paused":
            text += w["row_paused"]
    return f'<div class="src-r"><i class="sd {e(c["classes"].get(st, ""))}"></i><span>{e(text)}</span></div>'


def _summary(rows: list[dict], now: dt.datetime, c: dict) -> tuple[str, str]:
    """(the line's own text, its worst state) in the config's order."""
    w = c["words"]
    by = {}
    for s in rows:
        by.setdefault(s["state"], []).append(s)
    worst = next((st for st in [*c["order"], *by] if st in by), "unknown")  # a state order leaves out: last
    pick = by[worst]
    more = w["more"].format(n=len(pick) - 1) if len(pick) > 1 else ""
    if worst == "failed":
        return w["sum_failed"].format(name=pick[0]["name"], more=more), worst
    if worst in ("stale", "ok"):
        oldest = min(pick, key=lambda s: s["at"])
        age = _age((now - oldest["at"]).total_seconds(), c)
        word = w["sum_stale"] if worst == "stale" else w["sum_ok"] if len(rows) > 1 else w["sum_one"]
        return word.format(name=oldest["name"], age=age, more=more), worst
    if worst == "paused":  # its age is the header's one notice, not this card's
        return w["sum_paused"], worst
    return (w["sum_live"] if worst == "live" else w["sum_unknown"]), worst


def card_line(card_id: str, seen: dict[str, dict], now: dt.datetime, c: dict, why_words: dict) -> str:
    """The card's foot: '' for a card the config maps to no source."""
    keys = [k for k in (c.get("cards") or {}).get(card_id) or [] if k in seen]
    if not keys:
        return ""
    rows = [seen[k] for k in keys]
    text, worst = _summary(rows, now, c)
    body = "".join(_row(s, now, c, why_words) for s in rows)
    built = c["words"]["built"].format(time=_time(now, now, c))
    return (f'<details class="{e(c["class"])} {e(worst)}" data-src="{e(card_id)}">'
            f'<summary class="src-s">{e(text)}</summary><div class="src-l">{body}'
            f'<div class="src-b">{e(built)}</div></div></details>')


_SUM = re.compile(r'(<details class="[^"]*)("\s+data-src="[^"]*"><summary class="src-s">)[^<]*(</summary><div class="src-l">)')


def freeze(html_text: str, since: dt.datetime | None, now: dt.datetime | None = None) -> str:
    """html_text with every source line saying game mode froze it (live.dress: nothing is read again
    while it is on, so the times under it are the last build's); its rows stay, with a line why."""
    c = cfg()
    if not c.get("words"):
        return html_text
    now = now or dt.datetime.now()
    w = c["words"]
    when = _time(since, now, c) if since else ""
    text = w["sum_frozen"].format(time=when) if when else w["sum_frozen_unknown"]
    note = f'<div class="src-r src-f"><i class="sd {e(c["classes"].get("frozen", ""))}"></i><span>{e(w["row_frozen"])}</span></div>'
    frozen = " frozen"
    return _SUM.sub(lambda m: f"{m.group(1)}{frozen}{m.group(2)}{e(text)}{m.group(3)}{note}", html_text)
