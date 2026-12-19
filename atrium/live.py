"""The live Atrium page, served on this laptop: python -m atrium live [--port N] [--open]

Reads the same tables `atrium snapshot` builds (snapshot.tables, nothing collected
twice), shapes them into the page's rows (agents + needs you, where each agent is working and
who is about to collide (atrium/cursors.py), today's timeline, progress, and the v3 mission
board built and rendered by atrium/board.py) and pushes a new copy down a server-sent event stream whenever a watched file
changes. Binds loopback only. One more GET gives a single task's details for the page's
drawer (atrium/interact.py). Read-only but for one POST, the Do next card's Done / Snooze
(atrium/suggest.py); building the page writes nothing, and nothing runs while no tab holds
the stream open. Every port, interval, path, label and
colour: atrium/config.json "live".
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import select
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import backend, board, conf, context, cursors, loop, markets_job, snapshot, upkeep, usage_ledger

HERE = Path(__file__).resolve().parent


def _c() -> dict:
    return conf.section("live")


def _server() -> dict:
    """ "live" -> "server": the server's own limits (idle connections, the bounded close, the POST
    body cap) and the words of its refusals; config.json's keys over atrium/config_defaults.json's."""
    return conf.layered(("live", "server"), ("live", "server"), ("words",))


def _fresh() -> dict:
    """ "live" -> "fresh": the page's own reconnecting and its 'last updated' stamp. config.json's
    keys laid over atrium/config_defaults.json (words key by key), so a config copy older than
    these keys still serves."""
    return conf.layered(("live", "fresh"), ("live", "fresh"), ("words",))


def _assets_cfg() -> dict:
    """ "live" -> "assets": how the page files one run serves are read (Assets); config.json's keys
    over atrium/config_defaults.json's, words key by key."""
    return conf.layered(("live", "assets"), ("live", "assets"), ("words",))


def _page_dir() -> Path:
    return HERE / _c()["page_dir"]


def _page_stats() -> list[tuple]:
    """(name, mtime_ns, size) of each page file on disk now, by name. Stat only."""
    seen = []
    try:
        for p in sorted(_page_dir().iterdir()):
            if p.suffix in TYPES:
                st = p.stat()
                seen.append((p.name, st.st_mtime_ns, st.st_size))
    except OSError:
        pass
    return seen


def _stamp_of(seen: list[tuple]) -> str:
    return hashlib.sha1(repr(seen).encode("utf-8")).hexdigest()[:_fresh()["stamp_chars"]]


def page_stamp() -> str:
    """The page's own files on disk (size and mtime of each) as one short word."""
    return _stamp_of(_page_stats())


def _read_page(p: Path) -> bytes:
    return p.read_bytes()


class Assets:
    """The page files one server run serves, read once when it starts and served from memory.

    Codex review 3 (25 Nov 2026): every GET read the page files from disk, so once new code
    landed a server still running the old Python handed a fresh tab (or an open one that
    reloaded) the new app.js against its old /data; and with the stale check spaced by check_s,
    an open tab saw the new page stamp before the restart notice and reloaded into the mismatch.
    Now one run serves one generation: stamp is that generation's, so it changes only with
    another server run, and a tab reloads only into page files that match the Python serving it.
    Files that change while being read are read again (read_tries); when no read gives one
    consistent set, files is None and every page path serves the restart-only line.
    Numbers and words: "live" -> "assets"."""

    def __init__(self):
        self.dir = _page_dir()
        self.files: dict[str, bytes] | None = None
        self.seen: list[tuple] = []
        self.stamp = ""
        for _ in range(max(1, int(_assets_cfg()["read_tries"]))):
            before = _page_stats()
            try:
                files = {name: _read_page(self.dir / name) for name, _, _ in before}
            except OSError:
                continue
            if _page_stats() == before and all(len(files[n]) == size for n, _, size in before):
                self.files, self.seen, self.stamp = files, before, _stamp_of(before)
                return
        self.stamp = _stamp_of(_page_stats())  # nothing served; a tab still learns this run's word

    def get(self, name: str) -> bytes | None:
        return None if self.files is None else self.files.get(name)

    def changed(self) -> list[str]:
        """The page files that differ on disk from the ones this run serves (added, gone or
        rewritten), as paths, for the restart notice. Stat only."""
        if self.files is None:
            return []
        old, now = {n: (m, s) for n, m, s in self.seen}, {n: (m, s) for n, m, s in _page_stats()}
        return [str(self.dir / n) for n in sorted(set(old) | set(now)) if old.get(n) != now.get(n)]


def _review() -> Path:
    return snapshot.REVIEW  # read at call time, so a test's temp .review is the one served


# -- the page's data -------------------------------------------------------------
def _hours(ts: dt.datetime, midnight: dt.datetime) -> float:
    return max(0.0, (ts - midnight).total_seconds() / 3600)


def _iso(s) -> dt.datetime | None:
    """A state.json time (limited_until, a run's end, last_start) as naive local time, or None:
    snapshot._local_dt, so a time with an offset compares with the naive now() and midnight
    instead of raising TypeError (which failed the first /data or kept an old board), and a
    malformed one costs only its own lane or row."""
    return snapshot._local_dt(s) if s else None


def _titles() -> dict:
    """task id -> title, from the task files (queue, parked, archive)."""
    r = _review()
    out = {}
    for p in [*r.glob("queue/*.md"), *r.glob("parked/*.md"), *r.glob("archive/*/*.md")]:
        if snapshot.is_task_file(p):
            try:
                out[p.stem] = snapshot._title(p, p.stem)
            except OSError:
                pass
    return out


def _timeline(state: dict, running: list[dict], now: dt.datetime, titles: dict | None = None) -> list[dict]:
    """Today's runs as blocks: start/end in hours since midnight, the result's class."""
    c = _c()["timeline"]
    n = snapshot._c()["title_chars"]
    midnight = dt.datetime.combine(now.date(), dt.time())
    titles = _titles() if titles is None else titles
    rows = []
    for slug, ts in state.get("tasks", {}).items():
        for h in ts.get("history", []):
            end = _iso(h.get("end", ""))
            if not end or end < midnight:
                continue
            start = end - dt.timedelta(seconds=h.get("seconds", 0) or 0)
            rows.append({"lane": h.get("lane", "?"), "start": round(_hours(start, midnight), 3),
                         "end": round(_hours(end, midnight), 3), "result": h.get("result") or "",
                         "cls": c["classes"].get(h.get("result"), c["default_class"]),
                         "task": titles.get(slug, slug)[:n], "id": slug})
    for r in running:
        if not r["task"]:
            continue
        since = _iso(state.get("tasks", {}).get(r["id"], {}).get("last_start") or "")
        if since is None:
            since = now - dt.timedelta(minutes=r["minutes"])
        rows.append({"lane": r["lane"], "start": round(_hours(since, midnight), 3), "end": None,
                     "result": "", "cls": "run", "task": r["task"], "id": r["id"]})
    rows.sort(key=lambda b: b["start"])
    return rows


def _note_status(note: Path) -> bool | None:
    """Status from the week note itself, if present; a missing or undecodable status stays unknown."""
    try:
        text = note.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    def parse(value: str | None) -> bool | None:
        if value is None:
            return None
        value = value.strip().strip("\"'")
        if not value:
            return None
        lower = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
        if any(token in lower for token in ("done", "complete", "finished", "written", "checked", "ready")):
            return True
        if any(token in lower for token in ("not done", "pending", "todo", "draft", "partial", "blocked", "unknown", "in progress")):
            return False
        return None

    m = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, flags=re.DOTALL)
    if m:
        for status_re in (r"(?m)^\s*status\s*:\s*(.+?)\s*$", r"(?m)^\s*Status\s*:\s*(.+?)\s*$"):
            sm = re.search(status_re, m.group(1))
            if sm:
                outcome = parse(sm.group(1))
                if outcome is not None:
                    return outcome
    match = re.search(r"(?im)^\s*(?:status|Status)\s*[:=]\s*(.+?)\s*$", text)
    if match:
        outcome = parse(match.group(1))
        if outcome is not None:
            return outcome
    return None


def _study_weeks() -> dict:
    """Week notes written of weeks filed, from the vault's module folders."""
    c = _c()["study"]
    root = context.VAULT / c["root"]
    filed = written = 0
    try:
        weeks = [w for m in root.iterdir() if m.is_dir() for w in m.glob(c["week_glob"]) if w.is_dir()]
    except OSError:
        weeks = []
    for w in weeks:
        filed += 1
        status = None
        for note in w.glob(c["note_glob"]):
            status = _note_status(note)
            if status is not None:
                break
        if status is True:
            written += 1
            continue
        if status is None:
            for note in w.glob(c["note_glob"]):
                try:
                    if len(note.read_text(encoding="utf-8", errors="replace")) >= c["written_min_chars"]:
                        written += 1
                        break
                except OSError:
                    pass
    return {"v": written, "m": filed}


def _power() -> dict:
    if str(snapshot.REPO) not in sys.path:
        sys.path.insert(0, str(snapshot.REPO))
    try:
        from orchestra import power
        return power.power_status()
    except Exception:  # noqa: BLE001 -- unknown power is shown as nothing, never an error
        return {"ac": None, "battery_percent": None}


def _safe(make, default, *args):
    """make(*args), or default when it raises: one bad read costs its own figure, not the page
    (the cards that need the file say so: board.source_problems)."""
    try:
        return make(*args)
    except Exception:  # noqa: BLE001
        return default


def _markets() -> tuple[list, dict | None]:
    """The Markets card's tickers and insiders block from markets_file under the hub folder
    (markets/ writes it); nothing when it is absent or not the expected shape. Read from the
    served .review, not the working directory (it was Path(".review") before 15 Nov 2026)."""
    tickers, insiders, _ = _markets_read()
    return tickers, insiders


def _markets_read() -> tuple[list, dict | None, dict]:
    """_markets() plus what the card needs to explain an empty list: the file's name, why it
    could not be read ("" when it could; snapshot.read_json's words) and when it was written."""
    p = _review() / snapshot._c()["paths"]["hub"] / _c()["markets_file"]
    data, why = snapshot.read_json(p)
    info = {"file": p.name, "why": why, "written": None}
    try:
        info["written"] = dt.datetime.fromtimestamp(p.stat().st_mtime)
    except OSError:
        pass
    if not isinstance(data, dict):
        info["why"] = why or "not_object"
        return [], None, info
    tickers = data.get("tickers") if isinstance(data.get("tickers"), list) else []
    info["scope"] = str(data.get("scope") or "")  # markets/config.json "scope": sample data says so
    return tickers, (data.get("insiders") if isinstance(data.get("insiders"), dict) else None), info


def collect() -> dict:
    """Everything the page shows, as one JSON-able dict (no clock in it: see payload()).
    config.json is read once for the whole build (conf.held)."""
    with conf.held():
        return _collect()


def _queued_by_lane(t: dict) -> dict[str, int]:
    """Queued tasks per lane, not counting a running task (its file stays in queue/)."""
    queued: dict[str, int] = {}
    held = {r["id"] for r in t["running"] if r["task"]}
    for r in t["tasks"]:
        if r["status"] == "queued" and r["id"] not in held:
            queued[r["lane"]] = queued.get(r["lane"], 0) + 1
    return queued


def _agent_limit(lane: str, u: dict, limits: dict, allow: dict, now: dt.datetime) -> tuple:
    """(limited_until, since, note, source) for one lane: the runner's own record, else a provider's
    limit message with its reset (snapshot._usage), else what the provider reports left
    (board.allowance_limits) when that runs past it."""
    lim, since, note, source = limits.get(lane), None, "", "runner"
    if not (lim and lim > now):
        lim, source = _iso(u.get("limited_until") or ""), "message"
    hit = allow.get(lane)
    if hit and not (lim and lim >= hit["until"]):
        lim, since, note, source = hit["until"], hit["since"], board.allowance_note(hit), "allowance"
    return lim, since, note, source


def _agent_status(u: dict, lim, quota: str, limited: bool, busy, words: dict, now: dt.datetime) -> str:
    # the runner's record: the usage row marks it (limited_until) or, older rows, doesn't know it
    if lim and lim > now and (u.get("state") != "bad" or u.get("limited_until")):
        return words["until"].format(time=board._until(lim, now))
    if quota:
        return quota
    return (u.get("status") or "") if limited else words["working"] if busy else words["free"]


def _agent_row(a: dict, ctx: dict) -> dict:
    """One agent card's row; ctx: now, words, usage, limits, allow, queued, state, pw."""
    now, words, state = ctx["now"], ctx["words"], ctx["state"]
    u = ctx["usage"].get(a["lane"], {})
    busy, slots = u.get("busy", 0), u.get("slots", 0)
    lim, since, note, source = _agent_limit(a["lane"], u, ctx["limits"], ctx["allow"], now)
    # a quota hit with no run since: still limited after the runner's own reset guess passed
    quota = "" if (lim and lim > now) or busy else board.lane_quota(state, a["lane"], now)
    limited = u.get("state") == "bad" or bool(lim and lim > now) or bool(quota)
    n = ctx["queued"].get(a["lane"], 0)
    why = (words["why_limited"] if limited else words["why_full"] if slots and busy >= slots
           else words["why_battery"] if ctx["pw"].get("ac") is False else words["why_none"]) if n else ""
    return {"lane": a["lane"], "label": a["label"], "colour": a["colour"],
            "fill": round(100 * busy / slots) if busy and slots else (100 if busy else 0),
            "status": _agent_status(u, lim, quota, limited, busy, words, now),
            "state": "bad" if limited else "busy" if busy else "ok",
            "queued": words["queued"].format(n=n) if n else "",
            "held": words["held"] if n and limited else "", "why": why,
            # explicitly zoned (this laptop's offset), as the usage rows' limited_until
            "until": snapshot._iso_local(lim) if lim and lim > now else "", "quota": quota,
            # where that limit comes from, and the allowance's own window (Limits card bar)
            "limit_source": source if lim and lim > now else "",
            "since": snapshot._iso_local(since) if since and lim and lim > now else "",
            "limit_note": note if lim and lim > now else ""}


def _agents(c: dict, t: dict, state: dict, pw: dict, now: dt.datetime) -> list[dict]:
    """The agent cards; a reset not today shows its day, as on the Limits card (board._until)."""
    lanes = state.get("lanes") if isinstance(state.get("lanes"), dict) else {}
    ctx = {"now": now, "words": c["words"], "state": state, "pw": pw,
           "usage": {u["lane"]: u for u in t["usage"]},
           "limits": {lane: _iso(v.get("limited_until") or "") for lane, v in lanes.items() if isinstance(v, dict)},
           "queued": _queued_by_lane(t),
           # what the providers report left: a lane at or below the threshold is limited until that
           # window resets, on its card, the verdict and the Limits card alike
           "allow": _safe(board.allowance_limits, {}, state, now)}
    return [_agent_row(a, ctx) for a in c["agents"]]


def _where_and_needs(c: dict, t: dict, agents: list[dict]) -> tuple[dict, list[dict]]:
    """Where each agent is working (cursors) and the "needs you" list."""
    icons, words = c["needs_icons"], c["words"]
    nobody = {"cursors": [], "files": [], "overlaps": [], "more_files": "",
              "cursor_cfg": {k: c["cursors"][k] for k in c["cursors"]["page"]}}
    where = dict(_safe(cursors.collect, None, t["running"], agents, c["refresh_s"], words) or nobody,
                 icon=icons.get("overlap", ""))
    needs = [{"icon": icons.get("overlap", ""), "item": o["text"], "kind": "overlap"} for o in where["overlaps"]]
    needs += [{"icon": icons.get(w["kind"], ""), "item": w["item"], "kind": w["kind"]}
              for w in _safe(snapshot.waiting_items, [], t["tasks"])]
    return where, needs[:c["needs_max"]]


def _progress(c: dict, t: dict, counts: dict) -> list[dict]:
    """The progress bars: tasks done today, study weeks, spend against its cap."""
    spend = (t["spend"] or [{}])[0]
    labels = c["board"]["counts"]["labels"]
    values = {"tasks": {"v": counts["tasks_done"], "m": counts["tasks_today"]},
              "study": _safe(_study_weeks, {"v": 0, "m": 0}),
              "spend": {"v": spend.get("cost_usd", 0) or 0, "m": spend.get("cap_usd", 0) or 0}}
    progress = []
    for b in c["progress"]["bars"]:
        v = values.get(b["key"], {"v": 0, "m": 0})
        progress.append({"key": b["key"], "label": b["label"], "colour": b["colour"],
                         "pct": round(min(100, 100 * v["v"] / v["m"]), 1) if v["m"] else 0,
                         "text": labels.get(f'progress_{b["key"]}', b["text"]).format(**v)})
    return progress


def _collect() -> dict:
    c = _c()
    now = dt.datetime.now()
    failed: dict = {}
    t = snapshot.tables(c["tables"], failed)
    state = snapshot._state()
    titles = _safe(_titles, {})
    pw = _power()
    agents = _agents(c, t, state, pw, now)
    where, needs = _where_and_needs(c, t, agents)
    timeline = _safe(_timeline, [], state, t["running"], now, titles)
    # one count of the day for the rings, Progress and Merged cards (board.day_counts)
    counts = _safe(lambda: board.day_counts(state, now, board.log_lines(), *board._open_ids(t)),
                   board.day_counts({}, now))
    progress = _progress(c, t, counts)
    markets, insiders, markets_info = _safe(_markets_read, ([], None, {}))
    markets_run = _safe(markets_job.view, None, now)  # the hub's own snapshot job (atrium/markets_job.py)
    mission = board.build({"now": now, "t": t, "state": state, "agents": agents,
                           "usage": {u["lane"]: u for u in t["usage"]}, "where": where,
                           "timeline": timeline, "progress": progress, "markets": markets, "insiders": insiders,
                           "markets_info": markets_info, "markets_job": markets_run,
                           "gamemode": gamemode_view(), "power": pw,
                           "live_words": c["words"], "titles": titles, "counts": counts, "failed": failed})
    return {"title": c["title"], "subtitle": c["subtitle"], "panels": c["panels"], "headings": c["headings"],
            "board": mission,
            "power": {"ac": pw.get("ac"), "battery_percent": pw.get("battery_percent")},
            "agents": agents, "needs": needs, "timeline": timeline, "progress": progress, "where": where,
            "markets": markets,
            "timeline_cfg": {k: c["timeline"][k] for k in ("start_hour", "end_hour", "pad_hours", "tick_hours")},
            "words": c["words"]}


# -- game mode (orchestra/gamemode.py; words: atrium/config.json "gamemode") ----------
def _gamemode():
    """orchestra/gamemode.py, imported from this checkout."""
    if str(snapshot.REPO) not in sys.path:
        sys.path.insert(0, str(snapshot.REPO))
    from orchestra import gamemode
    return gamemode


def gamemode_view() -> dict:
    """gamemode.summary() of the served .review: a read of one small file. Off when unreadable."""
    try:
        gm = _gamemode()
        return gm.summary(gm.status(_review()))
    except Exception:  # noqa: BLE001 -- an unknown game mode shows as off, never a broken page
        return {"on": False}


def switch_gamemode(turn_on: bool) -> dict:
    """The POST's work: gamemode.on() / off() (they stop and start the processes; tests replace this)."""
    gm = _gamemode()
    st = gm.on() if turn_on else gm.off()
    return {"on": bool(st.get("on")), "lines": st.get("lines") or []}


def dress(data: dict, gm: dict) -> dict:
    """data with the header's Game mode switch (and its line while on) and the page's settings for it."""
    c = board.gamemode_cfg()
    if not c or "board" not in data:
        return data
    b = dict(data["board"], header=board.dress_header(data["board"]["header"], gm, data["board"].get("running_n", 0)))
    if gm.get("on"):  # the board is not rebuilt while it is on: its idle lines say why nothing runs
        reason = board.gamemode_reason(gm)
        # and each card's source line says its times are from before the freeze (atrium/freshness.py)
        from . import freshness
        since = board._dt(gm.get("since"))
        frz = lambda h: _safe(freshness.freeze, h, h, since)  # noqa: E731 -- a bad line stays as built

        def frozen(card):
            out = dict(card, html=frz(board.idle_swap(card["html"], reason)))
            if "rows" in card:  # the cursors card: app.js redraws only these
                out["rows"] = frz(card["rows"])
            return out
        b["cards"] = [frozen(card) for card in b["cards"]]
    page = {k: c[k] for k in ("http_path", "key", "confirm_one", "confirm_many", "busy", "failed")}
    return dict(data, board=b, gamemode=dict(page, on=bool(gm.get("on"))))


def wire(obj) -> str:
    """obj as the JSON this server sends (/data, /events, the drawer): ASCII only, every other
    character a backslash-u escape. Whatever reads the bytes (the page, curl in a console, a script
    that guesses the charset) decodes the same text, so a middle dot or an ellipsis can never
    arrive as mojibake or U+FFFD (18 Nov 2026: /data read outside the browser showed both)."""
    return json.dumps(obj, ensure_ascii=True)


def _clock() -> dict:
    """The server's time of day, for the page's timers: hours since midnight and the date."""
    now = dt.datetime.now()
    midnight = dt.datetime.combine(now.date(), dt.time())
    return {"now_h": round(_hours(now, midnight), 4), "day": now.date().isoformat()}


def payload(data: dict, version: int, stamp: dict | None = None) -> str:
    """data as the page gets it: with the clock, the Run in Claude settings, the Loop card's
    buttons (atrium/loop.py; the same token, sent the same way) and "fresh" (the page's
    reconnect and stamp settings, plus stamp: Hub.stamp(), when this copy was built)."""
    # run: Run in Claude's path, words and this server's token. Added here, not to the board, so the
    # token only ever leaves in this page's own /data and /events (atrium/run_claude.py).
    from . import answer, denisse_switch, dive, keats_pull, refresh, run_claude, study
    f = _fresh()
    fresh = dict({k: f[k] for k in f.get("page", []) if k in f}, **(stamp or {}))
    # a Run in Claude that cannot be set up costs its button, not the page
    return wire(dict(data, version=version, run=_safe(run_claude.page_cfg, None),
                     loop=_safe(loop.page_cfg, None), backend=_safe(backend.page_cfg, None),
                     keats=_safe(keats_pull.page_cfg, None), dive=_safe(dive.page_cfg, None),
                     study=_safe(study.page_cfg, None), refresh=_safe(refresh.page_cfg, None),
                     denisse=_safe(denisse_switch.page_cfg, None), answer=_safe(answer.page_cfg, None),  # the header's Denisse switch, state now
                     fresh=fresh, **_clock()))


# -- noticing a change -----------------------------------------------------------
def _rel(p: Path, root: Path) -> str:
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return str(p)


def unwatched_text(names: list) -> str:
    """The stamp's tail for folders the last poll could not list: '' when there are none.
    The words, the separator and how many are named are config ("live" -> "fresh")."""
    if not names:
        return ""
    f = _fresh()
    cap = max(1, int(f["unwatched_max"]))
    what = f["unwatched_join"].join(names[:cap])
    if len(names) > cap:
        what = f["unwatched_more"].format(what=what, n=len(names) - cap)
    return f["words"]["unwatched"].format(what=what)


def fingerprint(unwatched: list | None = None) -> tuple:
    """Size and mtime of every watched file (a folder: its entries and theirs). Stat only.
    A folder that cannot be listed (gone between the glob and the listing, access denied, now a
    file) costs only its own entries: it is counted as unavailable, so its coming back is a change
    and the next poll lists it again, and its name (relative to .review, or the glob) goes on
    unwatched when one is given (Hub.stamp shows it). Before 21 Nov 2026 the listing raised out
    of Hub.get, and /data answered 503 with a good board cached."""
    w = _c()["watch"]
    seen = []
    r = _review()

    def stat(p: Path):
        try:
            s = p.stat()
            seen.append((str(p), s.st_mtime_ns, s.st_size))
        except OSError:
            pass

    def listing(p: Path, name) -> list:
        try:
            return sorted(p.iterdir() if name is None else r.glob(name))
        except OSError as exc:
            what = name if name is not None else _rel(p, r)
            seen.append((str(p) if name is None else name, "unavailable", type(exc).__name__))
            if unwatched is not None and what not in unwatched:
                unwatched.append(what)
            return []

    for pat in w["review"]:
        for p in listing(r, pat):
            stat(p)
            if p.is_dir():
                for q in listing(p, None):
                    stat(q)
                    if q.is_dir():
                        for x in listing(q, None):
                            stat(x)
    for rel in w["vault"]:
        stat(context.VAULT / rel)
    try:  # the Projects card: each roadmap and each repo's head file (atrium/board.py)
        with conf.held():  # one read of the config for the list
            files = board.project_files() + loop.watch_files()  # and the Loop card's logs (atrium/loop.py)
        for p in files:
            stat(p)
    except Exception:  # noqa: BLE001 -- a bad project entry is that card's line, not a dead stream
        pass
    try:  # the KEATS pull row's log and state, while it is on (atrium/keats_pull.py)
        from . import keats_pull
        for p in keats_pull.watch_files():
            stat(p)
    except Exception:  # noqa: BLE001 -- keats not set up here: the row says so, the stream goes on
        pass
    try:  # the Dive card's day file, while it is on (atrium/dive.py)
        from . import dive
        for p in dive.watch_files():
            stat(p)
    except Exception:  # noqa: BLE001 -- the tutor not set up here: the card says so, the stream goes on
        pass
    try:  # the Study card's page file, while it is on (atrium/study.py)
        from . import study
        for p in study.watch_files():
            stat(p)
    except Exception:  # noqa: BLE001 -- the tutor not set up here: the card says so, the stream goes on
        pass
    return tuple(seen)


class Hub:
    """One cached copy of the page's data for every connected tab. Rebuilt only when asked
    (that is, while a tab is connected) and the files changed or refresh_s passed."""

    def __init__(self):
        self.lock = threading.Lock()
        self.fp = None
        self.data = None  # what collect() built
        self.shown = None  # that, dressed with the game mode switch: what the page gets
        self.body = None
        self.built = 0  # builds so far
        self.key = None  # (which build, which game mode) self.shown was made from
        self.version = 0
        self.at = 0.0
        self.day = None  # the date self.data was built on
        self.boot = uuid.uuid4().hex  # this server's run: a page that sees another one starts afresh
        self.built_at = None  # the wall clock of the last build that worked (self.at: the same, monotonic)
        self.unwatched = []  # watched folders the last poll could not list (fingerprint)
        # the page files this run serves (one generation, read now) and the Python it imported, to
        # tell when the disk has newer of either (atrium/backend.py)
        self.assets = Assets()
        self.code = _safe(backend.Identity, None, self.assets.stamp)

    def stamp(self) -> dict:
        """What the page's 'last updated' line needs: this run, the stamp of the page files it
        serves (Assets: fixed for the run, so a tab reloads only into page files this Python
        matches), when the data was last built (as text) and how many seconds ago. A build that
        keeps failing, or game mode, leaves the time where it was: that is the point of showing it.
        unwatched: the line's tail naming folders the last poll could not list ('' when every watch
        was read). code: whether the hub's own Python or page files changed on disk since this run
        loaded them (backend.view)."""
        f = _fresh()
        at = self.built_at
        code = {"stale": False}
        if self.code:
            code = _safe(backend.view, code, self.code, _safe(self.assets.changed, []))
        # the hub's own refreshes and restarts (atrium/upkeep.py): the newest of each, and failures
        up = _safe(upkeep.view, {"text": "", "warn": False}, bool(code.get("stale")))
        return {"boot": self.boot, "page": self.assets.stamp,
                "built": at.strftime(f["time_format"]) if at else "",
                "age_s": max(0, round(time.monotonic() - self.at)) if at else None,
                "unwatched": _safe(unwatched_text, "", list(self.unwatched)),
                "upkeep": up.get("text", ""), "upkeep_warn": bool(up.get("warn")),
                "code": code}

    def refresh(self) -> int:
        """Rebuild now (the Refresh button, atrium/refresh.py) and bump the version even when the
        board is unchanged, so every open tab takes the answer and its new stamp. While game mode
        is on nothing is rebuilt (see get), but the bump still goes out."""
        with self.lock:
            self.fp = None
        self.get()
        with self.lock:
            self.version += 1
            return self.version

    def get(self) -> tuple[int, dict]:
        """(version, data). A build that fails keeps the last good copy (tried again next poll);
        with none yet it raises, and /data answers 503 with the reason. While game mode is on
        nothing is rebuilt (no tables, no git, no token scans): the last board, with its line.
        The one exception is a new day: yesterday's board would show yesterday's runs as today's
        (18 Nov 2026: game mode was left on overnight), so the first poll of a day builds once."""
        with self.lock:
            gm = gamemode_view()
            today = dt.date.today()
            if not (gm.get("on") and self.data is not None and self.day == today):
                # a token scan or a worktree re-read that landed in the background: rebuild
                miss = []
                try:  # a watch that cannot be read costs the change check, never the cached board
                    fp = (fingerprint(miss), usage_ledger.generation(), cursors.generation())
                except Exception:  # noqa: BLE001 -- unknown: rebuild on the clock, as if unchanged
                    fp = self.fp
                self.unwatched = miss
                # a working tree that moved inside its min_s gave the last build its old answer, under
                # the new fingerprint: build again once that read is owed (board.work_status)
                now = time.monotonic()
                due = _safe(board.work_due, None)
                if (self.data is None or fp != self.fp or self.day != today
                        or now - self.at >= _c()["refresh_s"] or (due is not None and now >= due)):
                    _safe(board.work_settle, None, now)
                    try:
                        self.data = collect()
                        self.fp, self.at, self.built, self.day = fp, time.monotonic(), self.built + 1, today
                        self.built_at = dt.datetime.now()
                    except Exception:
                        if self.data is None:
                            raise
            key = (self.built, json.dumps(gm, sort_keys=True))
            if key != self.key:  # a new build, or game mode changed: dress and compare once
                shown = dress(self.data, gm)
                body = json.dumps(shown, sort_keys=True, ensure_ascii=False)
                if body != self.body:
                    self.version += 1
                    self.shown, self.body = shown, body
                self.key = key
            return self.version, self.shown


# -- the server -----------------------------------------------------------------
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml"}


class _Sent(Exception):
    """A POST already answered (do_POST has nothing more to send)."""


def _gamemode_act(body: dict) -> dict:
    if not isinstance(body.get("on"), bool):
        raise ValueError('the body must be {"on": true} or {"on": false}')
    return switch_gamemode(body["on"])


class Handler(BaseHTTPRequestHandler):
    hub: Hub = None  # set by make_server
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # pythonw has no console; keep stdout quiet
        pass

    def setup(self):
        # an idle keep-alive connection (or a body that never comes) ends after idle_s by itself
        self.timeout = float(_server()["idle_s"])
        super().setup()

    def handle_one_request(self):
        """Between requests the connection is idle: it waits for the next request line in short
        select() polls (idle_poll_s), so a closing server ends it at once (a read blocked in
        recv is not reliably woken by another thread on Windows), and ends it after idle_s."""
        sv = _server()
        step, until = float(sv["idle_poll_s"]), time.monotonic() + float(sv["idle_s"])
        while True:
            if not self.server.idle(self.connection) or time.monotonic() >= until:
                self.close_connection = True
                return
            try:
                if self._buffered() or select.select([self.connection], [], [], step)[0]:
                    break
            except (OSError, ValueError):  # closed under us
                self.close_connection = True
                return
        super().handle_one_request()

    def _buffered(self) -> bool:
        """A next request already read into rfile's buffer (one the client sent straight after the
        last), which select() on the socket cannot see. Peeked without blocking."""
        try:
            self.connection.settimeout(0)
            return bool(self.rfile.peek(1))
        except (BlockingIOError, InterruptedError):
            return False
        finally:
            self.connection.settimeout(self.timeout)

    def parse_request(self):
        # a request line arrived: busy now, unless the close already cut this connection
        if not self.server.working(self.connection):
            self.close_connection = True
            return False
        return super().parse_request()

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/events":
            return self._events()
        if path == "/data":
            try:
                v, data = self.hub.get()
            except Exception as exc:  # noqa: BLE001 -- nothing built yet: say why, not a dropped socket
                why = _c()["board"]["words"]["cant_build"].format(why=type(exc).__name__)
                return self._send(503, why.encode("utf-8"), "text/plain; charset=utf-8")
            return self._send(200, payload(data, v, self.hub.stamp()).encode("utf-8"),
                              "application/json; charset=utf-8")
        if path == _c()["board"]["interactive"]["drawer"]["path"]:  # one task's drawer: read-only
            from urllib.parse import parse_qs
            from . import interact
            tid = (parse_qs(self.path.partition("?")[2]).get("id") or [""])[0]
            found, html_text = interact.task_detail(tid)
            return self._send(200 if found else 404, wire({"html": html_text}).encode("utf-8"),
                              "application/json; charset=utf-8")
        from . import dive
        dp = _safe(dive.page, None)  # the Dive page and today's dive for it (atrium/dive.py); None while off
        if dp and path in (dp["path"], dp["data_path"]):
            # both carry what a press needs (the token, the open prompt): for this laptop's own browser only
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if host not in _c()["loopback"]:
                return self._send(403, b"forbidden", "text/plain; charset=utf-8")
            try:
                if path == dp["path"]:
                    return self._send(200, dive.page_html().encode("utf-8"), TYPES[".html"])
                return self._send(200, wire(dive.page_data()).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:  # noqa: BLE001 -- the tutor not set up here: say why, not a dropped socket
                why = _c()["board"]["words"]["cant_build"].format(why=type(exc).__name__)
                return self._send(500, why.encode("utf-8"), "text/plain; charset=utf-8")
        # the page files this run read when it started (Assets), never the disk's newer ones
        assets = self.hub.assets
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (assets.dir / name).resolve()
        if f.parent != assets.dir.resolve() or f.suffix not in TYPES:
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        if assets.files is None:  # no consistent set at start: only a restart can serve the page
            a = _assets_cfg()
            return self._send(int(a["unavailable_status"]), a["words"]["restart_only"].encode("utf-8"),
                              "text/plain; charset=utf-8")
        body = assets.get(f.name)
        if body is None:
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        self._send(200, body, TYPES[f.suffix])

    def _refuse(self):
        self._send(405, b"read-only", "text/plain; charset=utf-8")

    do_PUT = do_DELETE = do_PATCH = _refuse

    def do_POST(self):
        """The writes, each on its own path: the Do next card's Done / Snooze (atrium/suggest.py),
        the Game mode switch (orchestra/gamemode.py), Run in Claude (atrium/run_claude.py), the
        Loop card's Start / Stop (atrium/loop.py) and the Denisse switch (atrium/denisse_switch.py;
        all three also need the page's token). Only from this
        page: a loopback Host, a same-origin Origin when one is sent, a JSON body (which a
        cross-site form cannot send without a preflight this server never answers)."""
        from . import suggest
        act = self._post_action(self.path.split("?", 1)[0])
        if act is None:
            return self._refuse()
        if not self._post_from_this_page():
            return self._send(403, b"forbidden", "text/plain; charset=utf-8")
        sv = _server()
        if not self._post_enter():
            self.close_connection = True
            return self._send(int(sv["draining_status"]), sv["words"]["draining"].encode("utf-8"),
                              "text/plain; charset=utf-8")
        try:
            out = self._post_run(act, sv)
        except _Sent:  # the body was refused unread: already answered
            return
        except suggest.Conflict as e:  # a Done / Snooze not saved: the item stays, the page says why
            return self._send(int(suggest._c()["txn"]["conflict_status"]), str(e).encode("utf-8"),
                              "text/plain; charset=utf-8")
        except PermissionError:  # Run in Claude without this page's token
            return self._send(403, b"forbidden", "text/plain; charset=utf-8")
        except (ValueError, TypeError, AttributeError) as e:
            return self._send(400, str(e).encode("utf-8"), "text/plain; charset=utf-8")
        except Exception as e:  # noqa: BLE001 -- a switch that failed half way says why, not a dropped socket
            return self._send(500, f"{type(e).__name__}: {e}".encode("utf-8"), "text/plain; charset=utf-8")
        finally:
            with self.server.counting:
                self.server.inflight -= 1
        self._send(200, wire(out).encode("utf-8"), "application/json; charset=utf-8")

    def _post_action(self, path: str):
        """The function a POST to path runs (body dict -> result), or None for a path with no write."""
        from . import answer, denisse_switch, dive, keats_pull, refresh, run_claude, study, suggest
        gmc = board.gamemode_cfg()
        rc = run_claude.cfg()
        lb = _safe(loop.buttons, None)
        kb = _safe(keats_pull.page_cfg, None)
        db = _safe(dive.page_cfg, None)
        sb = _safe(study.page_cfg, None)
        dn = _safe(denisse_switch.cfg, {})
        rf = _safe(refresh.page_cfg, None)
        hb = (_safe(backend.cfg, {}).get("restart") or {})
        if hb.get("on") and path == hb.get("http_path"):  # Restart hub: this server only (atrium/backend.py)
            return lambda body: backend.request(body, self.server)
        if rf and path == rf["http_path"]:
            return lambda body: refresh.act(body, self.hub)  # the token too; snapshot, rebuild, bump
        if rc and path == rc["http_path"]:
            return run_claude.launch  # also checks the page's per-run token
        if lb and path == lb["http_path"]:
            return loop.act  # the token too; starts the config's command or writes a STOP file
        if kb and path == kb["http_path"]:
            return keats_pull.act  # the token too; runs python -m keats pull with no window
        if dn.get("on") and path == dn.get("http_path"):
            return denisse_switch.act  # the token too; starts or closes the tray and its orb
        if db and path == db["http_path"]:
            return dive.act  # the token too; Don's daily dive, one prompt and one mark at a time
        if sb and path == sb["http_path"]:
            return study.act  # the token too; study mode's Next page / Explain this step again
        an = _safe(answer.page_cfg, None)
        if an and path == an["http_path"]:
            return answer.act  # the token too; a task's drawer answer (atrium/answer.py)
        if path == suggest._c()["http_path"]:
            return lambda body: suggest.act(body.get("action"), body.get("id"), dt.datetime.now())
        if gmc and path == gmc["http_path"]:
            return _gamemode_act
        return None

    def _post_from_this_page(self) -> bool:
        """A loopback Host, a same-origin Origin when one is sent, and a JSON body."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        origin = self.headers.get("Origin")
        own = f"http://{self.headers.get('Host')}"
        return not (host not in _c()["loopback"] or (origin and origin != own)
                    or not (self.headers.get("Content-Type") or "").startswith("application/json"))

    def _post_enter(self) -> bool:
        """Count this write as in flight (a restart waits for the others); False when a restart
        was already let in: no write after it."""
        with self.server.counting:
            draining = self.server.draining
            if not draining:
                self.server.inflight += 1
        return not draining

    def _post_run(self, act, sv: dict):
        """Read the capped JSON body and run act on it; the caller's finally leaves the count."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError(sv["words"]["bad_length"]) from None
        cap = int(sv["max_body_bytes"])
        if n < 0 or n > cap:  # not read: the rest of it would be taken for the next request
            self.close_connection = True
            self._send(int(sv["too_big_status"]), sv["words"]["too_big"].format(n=n, cap=cap).encode("utf-8"),
                       "text/plain; charset=utf-8")
            raise _Sent
        return act(json.loads(self.rfile.read(n) or b"{}"))

    def _events(self):
        c = _c()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        sent, quiet = -1, 0.0
        try:
            # how long the browser waits before it asks for the stream again after losing it
            self.wfile.write(f"retry: {int(_fresh()['retry_ms'])}\n\n".encode("utf-8"))
            self.wfile.flush()
            while not self._gone():
                try:
                    v, data = self.hub.get()
                except Exception:  # noqa: BLE001 -- nothing built yet: tried again next poll
                    v = sent
                if v != sent:
                    self.wfile.write(
                        f"event: update\ndata: {payload(data, v, self.hub.stamp())}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    sent, quiet = v, 0.0
                elif quiet >= c["keepalive_s"]:
                    # nothing changed: the line that keeps the socket open, and with it a stamp
                    # (the clock and when the data was last built), so the page knows it is current
                    beat = wire(dict(self.hub.stamp(), **_clock()))
                    self.wfile.write(f": keepalive\nevent: stamp\ndata: {beat}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    quiet = 0.0
                if self.server.stopping.wait(c["poll_s"]):
                    return
                quiet += c["poll_s"]
        except (BrokenPipeError, ConnectionError, OSError):
            return  # the tab went away: this thread ends and nothing runs for it

    def _gone(self) -> bool:
        """The tab closed its end (an event stream's client never sends after the request,
        so anything readable is the close). Checked every poll, so a closed tab costs nothing."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True


class LiveServer(ThreadingHTTPServer):
    """Closing it ends every open event stream, and returns in bounded time whatever the tabs do.

    Codex review 3 (25 Nov 2026): a browser's idle HTTP/1.1 keep-alive connection sat in its
    handler's readline, and server_close() waited on that thread for ever, so Restart hub never
    started the new hub. Now each connection is idle (waiting for its next request line) or
    working; closing frees the port, cuts every idle one at once, lets the working ones finish for
    up to drain_s (an admitted write up to write_s: it is never cut half way while it may still
    end), then cuts what is left and waits close_s more. Handler threads are daemons, so one that
    still has not ended cannot hold this process open after that. Numbers: "live" -> "server"."""
    daemon_threads = True
    block_on_close = False  # the bounded wait below instead of socketserver's unbounded join

    def __init__(self, *a, **k):
        self.stopping = threading.Event()
        self.relaunch = None  # set by a Restart hub press: the command line to start once closed
        self.inflight, self.counting = 0, threading.Lock()  # POSTs being handled
        self.draining = False  # a restart was let in (backend.request): new writes are refused
        self.conns: dict = {}  # request socket -> "idle" | "working" | "cut"
        self.handlers: list[threading.Thread] = []
        self.tracking = threading.Lock()  # conns and handlers (accepting never waits on a write)
        # read here, on the thread that builds the server, never first thing in serve_forever:
        # socketserver's shutdown() waits for ever for a loop that never started, and on 14 Dec
        # 2026 a serving thread that met the config half rewritten died before its loop, so the
        # test's shutdown() hung (master red: atrium/test_hub_bugs.py TIMEOUT). A bad config
        # now fails make_server() in its caller.
        self.accept_poll = float(_server()["accept_poll_s"])
        super().__init__(*a, **k)

    def serve_forever(self, poll_interval=None):
        """shutdown() returns once the accept loop looks up, so within accept_poll_s (it was
        socketserver's own half second, paid by every stop and by every test that serves)."""
        super().serve_forever(self.accept_poll if poll_interval is None else poll_interval)

    def process_request(self, request, client_address):
        t = threading.Thread(target=self.process_request_thread, args=(request, client_address),
                             daemon=True)
        with self.tracking:
            self.conns[request] = "idle"
            self.handlers = [h for h in self.handlers if h.is_alive()]
            self.handlers.append(t)
        t.start()

    def shutdown_request(self, request):
        with self.tracking:
            self.conns.pop(request, None)
        super().shutdown_request(request)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], OSError):
            return  # a tab that went away, or a connection the close cut: nothing to report
        super().handle_error(request, client_address)

    def idle(self, conn) -> bool:
        """The connection waits for its next request. False: the server is closing, end it."""
        with self.tracking:
            if self.stopping.is_set() or self.conns.get(conn) == "cut":
                return False
            self.conns[conn] = "idle"
            return True

    def working(self, conn) -> bool:
        """A request line arrived. False: the close cut this connection first, do not handle it."""
        with self.tracking:
            if self.conns.get(conn) == "cut":
                return False
            self.conns[conn] = "working"
            return True

    def _cut(self, idle_only: bool) -> None:
        """Idle ones end at their next poll; working ones also have their socket shut (a write
        to it fails, so a handler stuck sending ends), best effort."""
        with self.tracking:
            doomed = [(s, st) for s, st in self.conns.items()
                      if st == "idle" or (not idle_only and st != "cut")]
            for s, _ in doomed:
                self.conns[s] = "cut"
        for s, st in doomed:
            if st == "working":
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already closed by the client

    def _wait(self, until) -> None:
        """Wait for the handler threads until until() says stop."""
        step = float(_server()["close_poll_s"])
        while True:
            with self.tracking:
                alive = [h for h in self.handlers if h.is_alive() and h is not threading.current_thread()]
            left = until()
            if not alive or left <= 0:
                return
            alive[0].join(min(step, left))

    def server_close(self):
        sv = _server()
        self.stopping.set()  # event streams end at their next poll; idle connections are not reused
        super().server_close()  # the listening socket: the port is free from here
        self._cut(idle_only=True)
        t0 = time.monotonic()
        drain, write = float(sv["drain_s"]), float(sv["write_s"])

        def left():
            with self.counting:
                writing = self.inflight > 0
            return t0 + (max(drain, write) if writing else drain) - time.monotonic()
        self._wait(left)
        self._cut(idle_only=False)
        t1 = time.monotonic() + float(sv["close_s"])
        self._wait(lambda: t1 - time.monotonic())


def _port_busy(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return True
        return False


def make_server(host: str | None = None, port: int | None = None, hub: "Hub | None" = None) -> "LiveServer":
    """hub: the Hub to serve (live.serve passes the old one after a failed restart, so the page
    still says the code is out of date: a new Hub would take the newer disk as what it runs)."""
    c = _c()
    host = host or c["host"]
    if host not in c["loopback"]:
        raise ValueError(f"atrium live binds loopback only, not {host!r}")
    chosen = c["port"] if port is None else port
    if chosen is not None and chosen != 0 and _port_busy(host, chosen):
        if port is None:
            for candidate in range(chosen + 1, chosen + 128):
                if not _port_busy(host, candidate):
                    chosen = candidate
                    break
            else:
                raise OSError(f"address in use on loopback: {host}:{chosen}")
        else:
            raise OSError(f"address in use on loopback: {host}:{chosen}")
    handler = type("LiveHandler", (Handler,), {"hub": hub or Hub()})
    return LiveServer((host, chosen), handler)


def url(port: int | None = None) -> str:
    c = _c()
    return f"http://{c['host']}:{c['port'] if port is None else port}/"


def run(srv: "LiveServer", popen=None) -> bool:
    """Serve until stopped, close (every stream ends, the port is free), then start the hub again
    when Restart hub asked for it (atrium/backend.py). True: a new hub was started."""
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return backend.relaunch(srv, **({"popen": popen} if popen else {}))


def serve(port: int | None = None, open_browser: bool = False, browser: str | None = None) -> int:
    srv = make_server(port=port)
    # a page build waits on neither the catch-up through the session logs nor git in the worktrees
    usage_ledger.background(True)
    cursors.background(True)
    job_stop = threading.Event()  # set when this hub stops serving: the job's thread ends with it
    _safe(markets_job.start, None, job_stop)  # the Markets card's snapshot, on its own interval (off: nothing)
    where = url(srv.server_address[1])
    print(where, flush=True)
    if open_browser:
        import webbrowser
        target = browser or conf.section("install_live").get("browser")
        if target:
            cmd = os.path.expandvars(os.path.expanduser(str(target)))
            webbrowser.register("atrium-browser", None, webbrowser.BackgroundBrowser(cmd))
            webbrowser.get("atrium-browser").open(where)
        else:
            webbrowser.open(where)
    up = upkeep.Upkeep(srv).start()  # the snapshot on its interval, a restart for new code (atrium/upkeep.py)
    while True:
        try:
            run(srv)
            up.stop.set()
            job_stop.set()
            return 0
        except OSError as exc:  # the new hub could not be started: this one serves on, and says so
            print(f"restart failed: {exc}", file=sys.stderr, flush=True)
            # the same Hub: it still runs the old code, and the page keeps saying so
            srv = make_server(host=srv.server_address[0], port=srv.server_address[1],
                              hub=srv.RequestHandlerClass.hub)
            up.failed(srv, exc)
