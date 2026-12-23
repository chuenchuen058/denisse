"""The v3 mission board of the live Atrium page: its figures and its HTML.

live.collect() hands over what it already read (snapshot tables, the runner's state.json, the
agents, cursors, timeline, power); this adds the few reads the board needs on top (runner.log
lines, hot.md sections, Ollama /api/ps, the GPU, the exam and digest state files), all read-only,
and renders every section as HTML here, so the page app.js shows is the page a test can check.
Nothing here is sample data: a section with nothing to read shows the empty word. Every word,
colour, limit, path and log pattern: atrium/config.json "live" -> "board". Layout after
atrium/design/mission-board-reference.html.

The bigger cards each live in their own module (atrium/board_<card>.py: rings, needs, tree,
projects, local, allowance, today, sponsors, markets), imported at the end of this file and
re-exported here, so board.<name> still reaches every one of them.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

from . import conf, context, interact, snapshot

_cache: dict[str, tuple[float, object]] = {}

# The pointer's shape (geometry only; its colour is the agent's, its label the agent's).
ARROW = '<svg viewBox="0 0 10 14" aria-hidden="true"><path d="M0.5 0.5V12.5L3.8 9.4L6 13.6L8 12.7L5.8 8.6H10Z"/></svg>'


def _b() -> dict:
    return conf.section("live")["board"]


def e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def _cached(key: str, ttl: float, read):
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    value = read()
    _cache[key] = (time.monotonic(), value)
    return value


def _cut(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _when(t: dt.datetime, now: dt.datetime, today: str, other: str) -> str:
    return t.strftime(today if t.date() == now.date() else other)


def _dt(s) -> dt.datetime | None:
    return snapshot._local_dt(s) if s else None


def _none(words: dict) -> str:
    return f'<div class="none">{e(words["empty"])}</div>'


def _until(t: dt.datetime, now: dt.datetime) -> str:
    """A reset time (config "limits"): today's as a time, one this week with its weekday, one
    further off with its date (on 18 Nov 2026 a reset on 1 Dec read "Tue 00:00")."""
    c = _b()["limits"]
    days = abs((t.date() - now.date()).days)
    return t.strftime(c["time_today"] if not days else c["time_other"] if days < c["far_days"] else c["time_far"])


# -- why nothing ran today (config "idle") ------------------------------------------
IDLE_OPEN, IDLE_CLOSE = '<div class="none idle">', '</div>'


def gamemode_reason(gm: dict, now: dt.datetime | None = None) -> str:
    """The idle line while game mode is on, from gamemode.summary()."""
    c = _b()["idle"]
    since = _dt(gm.get("since"))
    if not since:
        return c["words"]["paused_unknown"]
    return c["words"]["gamemode"].format(time=_when(since, now or dt.datetime.now(), c["time_today"], c["time_other"]))


def idle_reason(x: dict) -> tuple[str, bool]:
    """(why no run ended today, whether Orchestra is paused): game mode, the runner's own pause,
    a runner that stopped ticking, battery, else just when the last run was."""
    c = _b()["idle"]
    w, now = c["words"], x["now"]
    stamp = lambda t: _when(t, now, c["time_today"], c["time_other"])  # noqa: E731
    gm = x.get("gamemode") or {}
    if gm.get("on"):
        return gamemode_reason(gm, now), True
    ctl = _json_file(snapshot.REVIEW / c["control_file"])
    if ctl.get("paused"):
        at = _dt(ctl.get("paused_at"))
        return (w["paused"].format(time=stamp(at)) if at else w["paused_unknown"]), True
    newest = max((end for _, _, end in _runs(x.get("state") or {})), default=None)
    last = w["last_run"].format(time=stamp(newest)) if newest else w["never"]
    tick = _dt(_json_file(snapshot.REVIEW / c["uptime_file"]).get("last_tick"))
    if tick and (now - tick).total_seconds() > c["tick_stale_min"] * 60:
        return w["not_ticking"].format(time=stamp(tick), last=last), False
    if (x.get("power") or {}).get("ac") is False and not snapshot._config().get(c["battery_key"]):
        return w["battery"].format(last=last), False
    return w["no_runs"].format(last=last), False


def idle_line(x: dict, text: str = "") -> str:
    """The empty state of a card about today's runs: the reason, never "no data yet"."""
    return f'{IDLE_OPEN}{e(text or x.get("idle") or x["words"]["empty"])}{IDLE_CLOSE}'


def lane_idle(a: dict, x: dict) -> str:
    """A lane's own reason for no run today: its limit, unless Orchestra as a whole is paused."""
    if (a.get("until") or a.get("quota")) and not x.get("idle_paused"):
        return _b()["idle"]["words"]["lane_limited"].format(label=a["label"], status=a.get("status") or a.get("quota") or "")
    return x.get("idle") or x["words"]["empty"]


def idle_swap(html_text: str, reason: str) -> str:
    """html_text with every idle line saying reason (live.dress: game mode came on after the build)."""
    return re.sub(re.escape(IDLE_OPEN) + r"[^<]*" + re.escape(IDLE_CLOSE),
                  lambda _m: f"{IDLE_OPEN}{e(reason)}{IDLE_CLOSE}", html_text)


# -- reads ------------------------------------------------------------------------
def log_tail() -> tuple[list[tuple[dt.datetime, str]], snapshot.Tail | None]:
    """log_lines() and the snapshot.Tail they came from (None: runner.log could not be read), so
    a tail cut short by snapshot.tail max_bytes can say so on its cards (words.cant_tail)."""
    c = _b()["runner_log"]
    try:
        got = snapshot.tail(snapshot.REVIEW / c["file"], c["lines"])
    except OSError:
        return [], None
    out = []
    for l in got.lines:
        stamp, _, rest = l.partition(" ")
        when = _dt(stamp)
        if when and rest:
            out.append((when, rest))
    return out, got


def log_lines() -> list[tuple[dt.datetime, str]]:
    """(time, rest) of the runner.log's newest lines, oldest first; other lines are skipped."""
    return log_tail()[0]


def tail_problem(got: snapshot.Tail | None, name: str, lines: int, word: str) -> str:
    """word filled in when got is a tail cut short (fewer than lines whole lines in its window),
    else "": {kb} = the window read, {name}, {lines}."""
    if got is None or got.complete or not word:
        return ""
    return word.format(kb=max(1, round(got.window / 1024)), name=name, file=name, lines=lines)


def _hot_bullets(note: str, section: str, skip_block: list[str] | None = None) -> list[str]:
    text = context._section(context._read(note), section)
    if skip_block:
        text = re.sub(re.escape(skip_block[0]) + r".*?" + re.escape(skip_block[1]), "", text, flags=re.S)
    return [re.sub(r"^\s*[-*]\s*", "", l).strip() for l in context._bullets(text).splitlines()]


def _ollama() -> dict | None:
    """Ollama's loaded models ({name, vram bytes}), or None when it does not answer."""
    o = snapshot._c()["ollama"]
    try:
        with urllib.request.urlopen(o["url"], timeout=o["timeout_s"]) as resp:
            models = json.loads(resp.read()).get("models", [])
        return {"models": [{"name": m.get("name") or "", "vram": m.get("size_vram") or 0} for m in models]}
    except Exception:  # noqa: BLE001 -- not running, or not Ollama: shown as down, never an error
        return None


def _gpu_line() -> str:
    c = _b()["local"]
    try:
        r = subprocess.run(c["gpu_command"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=c["gpu_timeout_s"])
    except (OSError, subprocess.SubprocessError):
        return ""
    return (r.stdout.splitlines() or [""])[0] if r.returncode == 0 else ""


def _gpu() -> dict | None:
    """{pct, used, total (GB)} from the GPU command's first line, or None when it gives none."""
    c = _b()["local"]
    try:
        pct, used, total = (float(x) for x in _gpu_line().split(",")[:3])
    except ValueError:
        return None
    return {"pct": round(pct), "used": used / c["mib_per_gb"], "total": total / c["mib_per_gb"]}


def _json_file(path) -> dict:
    d, _ = snapshot.read_json(path)
    return d if isinstance(d, dict) else {}


def source_problems(b: dict | None = None) -> dict[str, list[str]]:
    """card id -> the "can't read X" lines for the files it needs (config "sources") that are
    missing or broken. state.json's own read is shared with every other reader of it."""
    b = b or _b()
    w, why = b["words"], b.get("source_why") or {}
    out: dict[str, list[str]] = {}
    for src in b.get("sources") or []:
        root = snapshot.REVIEW if src["root"] == "review" else context.VAULT
        p = root / src["path"].format(ledger=b["tokens"]["ledger"])
        if src["kind"] == "json":
            data, bad = snapshot.read_state() if p == snapshot.REVIEW / "state.json" else snapshot.read_json(p)
            if not bad and not isinstance(data, dict):
                bad = "not_object"
        else:
            try:
                snapshot.read_text(p)
                bad = ""
            except FileNotFoundError:
                bad = "missing"
            except OSError:  # a folder in its place, a lock, no permission
                bad = "unreadable"
        if bad and w.get("cant_read"):
            line = w["cant_read"].format(name=src["name"], why=why.get(bad, bad))
            for cid in src["cards"]:
                out.setdefault(cid, []).append(line)
    return out


def _note(lines: list[str]) -> str:
    return "".join(f'<div class="none cant">{e(l)}</div>' for l in lines)


def _with_note(body: str, lines: list[str]) -> str:
    """The card's html with its "can't read" lines under its heading (first, when it has none)."""
    if not lines:
        return body
    head, sep, rest = body.partition("</h3>")
    return f"{head}{sep}{_note(lines)}{rest}" if sep else _note(lines) + body


# -- figures ----------------------------------------------------------------------
def _runs(state: dict):
    for slug, ts in (state.get("tasks") or {}).items():
        for h in (ts or {}).get("history", []) or []:
            end = _dt(h.get("end"))
            if end:
                yield slug, h, end


def day_counts(state: dict, now: dt.datetime, log=(), running=(), queued=()) -> dict:
    """The day's counts every card takes (config "counts"): runs / passed (runs ended today, every
    lane), tasks / tasks_done (tasks with a run, a done run, ended today), tasks_today (those plus
    the running and queued task ids given), merged (tasks runner.log merged today)."""
    c = _b()
    done = set(c["counts"]["done_results"])
    runs = passed = 0
    tasks, tasks_done = set(), set()
    for slug, h, end in _runs(state or {}):
        if end.date() != now.date():
            continue
        runs += 1
        tasks.add(slug)
        if h.get("result") in done:
            passed += 1
            tasks_done.add(slug)
    merged_re = re.compile(c["runner_log"]["merged_line"])
    merged = {m.group("task") for when, rest in log if when.date() == now.date()
              for m in [merged_re.match(rest)] if m}
    return {"runs": runs, "passed": passed, "tasks": len(tasks), "tasks_done": len(tasks_done),
            "tasks_today": len(tasks | set(running) | set(queued)), "merged": len(merged)}


def _open_ids(t: dict) -> tuple[set, set]:
    """(running task ids, queued task ids) from the snapshot tables."""
    running = {r["id"] for r in t.get("running", []) if r.get("task")}
    return running, {r["id"] for r in t.get("tasks", []) if r["status"] == "queued"}


def lane_quota(state: dict, lane: str, now: dt.datetime) -> str:
    """'quota, resets ...' when the lane's last run ended on a quota (config "quota") and it has
    not run since, else ''."""
    q = _b()["quota"]
    last = max(((end, h) for _, h, end in _runs(state or {}) if h.get("lane") == lane),
               key=lambda r: r[0], default=None)
    if not last or last[1].get("result") not in q["results"]:
        return ""
    lanes = state.get("lanes") if isinstance(state.get("lanes"), dict) else {}
    rec = lanes.get(lane) if isinstance(lanes.get(lane), dict) else {}
    if not re.search(q["pattern"], str(rec.get("message") or last[1].get("note") or "")):
        return ""
    until = _dt(rec.get("limited_until"))
    if until and until > now:
        return q["until"].format(time=_until(until, now))
    return q["unknown"]


def _running(x: dict) -> list[dict]:
    """The running tasks, each with when it started and the timeout the runner gave it."""
    c = _b()["runner_log"]
    start_re = re.compile(c["start_line"])
    timeouts = {}
    for _, rest in x["log"]:
        m = start_re.match(rest)
        if m:
            timeouts[m.group("task")] = int(m.group("timeout"))
    midnight = dt.datetime.combine(x["now"].date(), dt.time())
    files = {k["task_id"]: k["file"] for k in x["where"]["cursors"]}
    rows = []
    for r in x["t"]["running"]:
        if not r["task"]:
            continue
        since = _dt((x["state"].get("tasks") or {}).get(r["id"], {}).get("last_start")) \
            or x["now"] - dt.timedelta(minutes=r["minutes"])
        timeout = timeouts.get(r["id"])
        rows.append({"id": r["id"], "lane": r["lane"], "slot": r.get("slot"), "task": r["task"],
                     "file": files.get(r["id"], ""),
                     "start_h": round((since - midnight).total_seconds() / 3600, 4), "timeout_s": timeout,
                     "stuck": bool(timeout and (x["now"] - since).total_seconds() > timeout)})
    return rows


def _fmt_n(n: float, c: dict) -> str:
    for size, unit in c["units"]:
        if n >= size:
            return c["unit_format"].format(n=n / size, unit=unit)
    return str(int(n))


def _colour(name: str, x: dict) -> str:
    """A ring's or bar's colour: "lane:<lane>" = that agent's, "#..." as is, else a theme variable."""
    if name.startswith("lane:"):
        return next((a["colour"] for a in x["agents"] if a["lane"] == name[5:]), "var(--sub)")
    return name if name.startswith("#") else f"var(--{name})"


# -- sections ---------------------------------------------------------------------
def _header(x: dict, runs: list[dict]) -> tuple[dict, str]:
    w, lw, b = x["words"], x["live_words"], _b()
    stuck = sum(r["stuck"] for r in runs)
    limited = [a for a in x["agents"] if a["until"] or a.get("quota")]
    free = sum(a["state"] != "bad" for a in x["agents"])
    if stuck:
        level, text = "bad", w["verdict_stuck"].format(n=stuck)
    elif limited and not free:  # nobody can take work: that is worth a warning
        resets = sorted(t for t in (_dt(a["until"]) for a in limited if a["until"]) if t)
        level, text = "warn", (w["verdict_all_limited"].format(time=_until(resets[0], x["now"])) if resets
                               else w["verdict_all_limited_unknown"])
    elif limited:  # some lanes are out, the others carry on: said, not warned about
        level, text = "ok", w["verdict_some_limited"].format(
            free=free, total=len(x["agents"]), names=w["verdict_names_join"].join(a["label"] for a in limited))
    else:
        level, text = "ok", w["verdict_ok"]
    p = x["power"]
    pill = w["pill"].format(working=len(runs), stuck=stuck)
    if p.get("battery_percent") is not None:
        pill += w["pill_power"].format(icon=lw["ac"] if p.get("ac") else lw["battery"], pct=p["battery_percent"])
    else:
        pill += w["pill_power_unknown"]
    head = (f'<div><div class="date"><span id="clock"></span><span class="sep">{e(b["clock"]["join"])}</span>'
            f'<span id="verdict" class="{level}">{e(text)}</span><span id="stamp"></span></div>'
            f'<h1 data-section="title">{e(b["title"])}</h1></div>'
            f'<div class="right"><div class="pill" data-section="pill"><span class="dot {level}" id="dot"></span>'
            f'<span>{e(pill)}</span><span id="state"></span></div>'
            f'{_refresh_button()}{focus_button()}<button class="theme" id="theme" type="button">{e(lw["theme"])}</button>'
            f'{interact.help_button()}</div>')
    return {"level": level, "text": text, "pill": pill}, head


def _refresh_button() -> str:
    """The header's Refresh button (atrium/refresh.py); '' while it is off or cannot be set up."""
    try:
        from . import refresh
        return refresh.button()
    except Exception:  # noqa: BLE001 -- costs its button, not the header
        return ""


# -- game mode: the header's switch and its line (orchestra/gamemode.py; atrium/config.json "gamemode")
def gamemode_cfg() -> dict | None:
    """The "gamemode" section, or None (a config without one shows no switch)."""
    c = conf.load().get("gamemode")
    return c if isinstance(c, dict) else None


def gamemode_line(gm: dict) -> str:
    """'Game mode since 21:14 · 2 tasks paused · Ollama unloaded' from gamemode.summary()."""
    c = gamemode_cfg()
    if not c or not gm.get("on"):
        return ""
    since = _dt(gm.get("since"))
    n = int(gm.get("paused") or 0)
    paused = c["paused_none"] if n == 0 else c["paused_one"] if n == 1 else c["paused_many"].format(n=n)
    ollama = c["ollama_stopped"] if gm.get("stopped") else c["ollama_unloaded"] if gm.get("unloaded") else c["ollama_kept"]
    return c["line"].format(time=since.strftime(c["time_format"]) if since else "?", paused=paused, ollama=ollama)


def gamemode_button(gm: dict, running: int) -> str:
    c = gamemode_cfg()
    if not c:
        return ""
    on = bool(gm.get("on"))
    return (f'<button class="theme gm{" on" if on else ""}" id="gamemode" type="button" '
            f'aria-pressed="{"true" if on else "false"}" data-on="{1 if on else 0}" data-running="{int(running)}" '
            f'title="{e(c["title_on"] if on else c["title_off"])}" '
            f'style="--gm:{e(c["colour_on"])};--gm-text:{e(c["colour_on_text"])}">'
            f'{e(c["label_on"] if on else c["label_off"])}</button>')


def dress_header(header: str, gm: dict, running: int) -> str:
    """The header with the switch just before Theme and, while game mode is on, its line under it."""
    btn = gamemode_button(gm, running)
    if not btn:
        return header
    theme = '<button class="theme" id="theme"'
    header = header.replace(theme, btn + theme, 1) if theme in header else header + btn
    line = gamemode_line(gm)
    return header + (f'<div class="gm-line" id="gm-line" data-section="gamemode">{e(line)}</div>' if line else "")


def _lane_card(a: dict, x: dict, runs: list[dict]) -> str:
    w, c = x["words"], _b()["lane_card"]
    mine = sorted((r for r in runs if r["lane"] == a["lane"]), key=lambda r: r.get("slot") or 0)
    from . import loop  # atrium/loop.py imports this module
    loops = loop.working(x, a["lane"])  # the Claude Code loops running on this agent (config live.board.loop.lane)
    u = x["usage"].get(a["lane"], {})
    # show_all_slots (Chuen, 22 Dec 2026: "show all the slots that are doing jobs"): every busy
    # slot gets a row, however many the campaign allows; else max_tasks as before.
    cap = max(c["max_tasks"], len(mine)) if c.get("show_all_slots") else c["max_tasks"]
    tag = w.get("slot_tag") if c.get("show_all_slots") else None
    body, meta = "", []
    if mine or loops:
        state = w["state_working"]
        for r in mine[:cap]:
            slot = (f'<span class="badge">{e(tag.format(n=r["slot"]))}</span> '
                    if tag and r.get("slot") and u.get("slots", 0) > 1 else "")
            body += (f'<div class="task">{slot}{e(r["task"])}</div>'
                     + (f'<div class="file">{e(r["file"])}</div>' if r["file"] else "")
                     + f'<div class="prog"><i></i></div><div class="meta" data-timer data-start-h="{r["start_h"]}" '
                       f'data-timeout-s="{r["timeout_s"] or ""}"></div>')
        body += loop.lane_rows(loops[:max(0, cap - len(mine))], x["now"])
        if len(mine) + len(loops) > cap:
            body += f'<div class="meta">{e(loop.cfg()["words"]["lane_more"].format(n=len(mine) + len(loops) - cap))}</div>'
    elif a["until"]:
        state = w["state_limited"]
        meta.append(w["resets"].format(time=_until(_dt(a["until"]), x["now"])))
        if a.get("limit_note"):
            meta.append(a["limit_note"])
    elif a.get("quota"):
        state = w["state_limited"]
        meta.append(a["quota"])
    elif a["state"] == "bad":
        state = w["state_down"]
        body = f'<div class="task">{e(a["status"])}</div>'
    elif a["queued"] and a["why"]:
        state = w["state_held"]
        body = f'<div class="task">{e(a["why"])}</div>'
    else:
        state = w["state_free"]
        body = f'<div class="task sub">{e(w["no_task"])}</div>'
    if a["queued"]:
        meta.append(a["queued"])
    badge = (f' <span class="badge">{e(w["slots"].format(busy=u.get("busy", 0), slots=u["slots"]))}</span>'
             if u.get("slots", 0) > 1 else "")
    return (f'<h3>{e(a["label"])}</h3><div class="name">{e(state)}{badge}</div>{body}'
            + (f'<div class="meta end">{e(w["join"].join(meta))}</div>' if meta else "")
            + interact.lane_detail(a, x, mine))  # what the card opens to show when clicked


def _seat(k: dict, colours: dict, cls: str) -> str:
    return (f'<span class="cur {cls}" data-seat="{e(k["id"])}" style="--c:{e(colours.get(k["lane"], ""))}">'
            f'{ARROW}<b>{e(k["label"])}</b></span>')


def _cursor_rows(x: dict) -> str:
    """One row per touched file (and per working agent with no file yet); a cursor's seat is
    where app.js parks the gliding pointer."""
    W, lw = x["where"], x["live_words"]
    colours = {a["lane"]: a["colour"] for a in x["agents"]}
    by_id = {k["id"]: k for k in W["cursors"]}
    if not W["cursors"]:
        return f'<div class="none">{e(lw["nobody_working"])}</div>'
    warn = {o["path"]: o["text"] for o in W["overlaps"]}
    rows = []
    for k in W["cursors"]:
        if not k["file"]:
            rows.append(f'<div class="row task-row" title="{e(k["task"])}"><span class="t">{e(k["task"])}</span>'
                        f'{_seat(k, colours, "seat")}</div>')
    for f in W["files"]:
        marks = "".join(_seat(by_id[i], colours, "seat" if by_id[i]["file"] == f["path"] else "mini")
                        for i in f["who"] if i in by_id)
        rows.append(f'<div class="row{" shared" if f["shared"] else ""}" title="{e(f["path"])}">'
                    f'<span class="t">{e(f["path"])}</span>{marks}</div>'
                    + (f'<div class="warn">{e(W["icon"])} {e(warn.get(f["path"], ""))}</div>' if f["shared"] else ""))
    if not W["files"]:
        rows.append(f'<div class="none">{e(lw["no_files"])}</div>')
    if W["more_files"]:
        rows.append(f'<div class="more">{e(W["more_files"])}</div>')
    return "".join(rows)


def _merged(x: dict) -> str:
    n = x["counts"]
    line = _b()["counts"]["labels"]["merged_of"].format(**n)
    return f'<div class="big">{n["merged"]}</div><div class="why">{e(line)}</div>'


def _queued(x: dict) -> list[dict]:
    order = _b()["up_next"]["priority_order"]
    held = {r["id"] for r in x["t"]["running"] if r["task"]}
    rows = [t for t in x["t"]["tasks"] if t["status"] == "queued" and t["id"] not in held]
    rows.sort(key=lambda t: (order.index(t["priority"]) if t["priority"] in order else len(order), t["id"]))
    return rows


def _up_next(x: dict) -> str:
    by_lane = {a["lane"]: a for a in x["agents"]}
    rows = _queued(x)[:_b()["up_next"]["max"]]
    if not rows:
        drafts = sum(t["status"] == "draft" for t in x["t"]["tasks"])
        if drafts:
            return f'<div class="none">{e(x["words"]["up_next_drafts"].format(n=drafts))}</div>'
        return _none(x["words"])
    items = []
    for t in rows:
        a = by_lane.get(t["lane"], {})
        why = x["words"]["join"].join(s for s in (a.get("label", t["lane"]), a.get("why", "")) if s)
        items.append(f'<li data-task="{e(t["id"])}"><span class="t">{e(t["task"])}</span>'
                     f'<span class="why">{e(why)}</span></li>')
    return f'<ul>{"".join(items)}</ul>'


def _activity(x: dict) -> str:
    c, now = _b()["activity"], x["now"]
    labels = {a["lane"]: a["label"] for a in x["agents"]}
    events = [(re.compile(ev["pattern"]), ev["text"]) for ev in c["events"]]
    items = []
    for when, rest in reversed(x["log"]):
        for pat, text in events:
            m = pat.match(rest)
            if not m:
                continue
            f = m.groupdict()
            f["title"] = x["titles"].get(f.get("task", ""), f.get("task", ""))
            f["label"] = labels.get(f.get("lane", ""), f.get("lane", ""))
            items.append(f'<li><span class="t">{e(_when(when, now, c["time_today"], c["time_other"]))}</span>'
                         f'<span>{e(_cut(text.format(**f), c["text_chars"]))}</span></li>')
            break
        if len(items) >= c["max"]:
            break
    if not items:
        return _none(x["words"])
    feed = f'<ul id="feed">{"".join(items)}</ul>'
    if not folds("activity"):
        return feed
    # the action log folds away in the compact view; its line says how many events it holds
    return fold("activity", compact_cfg()["words"]["activity"].format(n=len(items)), feed, "bare")


def look_cfg() -> dict:
    """ "live" -> "board" -> "look": the page's sizes (type, spacing, corners, motion) as CSS
    variables, which bars fill up, and the legend of the status dots. config.json's keys laid over
    atrium/config_defaults.json (vars key by key), so an older config copy still gets a styled page."""
    return conf.layered(("live", "board", "look"), ("live", "board", "look"), ("vars",))


def compact_cfg() -> dict:
    """ "live" -> "board" -> "compact": the page's breakpoints, the compact (phone) mode's card
    order, which logs and lists fold, and its sizes. config.json's keys laid over
    atrium/config_defaults.json (widths, folds, vars and words key by key)."""
    return conf.layered(("live", "board", "compact"), ("live", "board", "compact"), ("widths", "folds", "vars", "words"))


LAYOUT_PAGE_KEYS = ("on", "default_width", "columns", "row_px", "fill", "spans", "count", "light", "fit", "rings")


def layout_cfg() -> dict:
    """ "live" -> "board" -> "layout": how the cards pack on the page (app.js pack; ROADMAP 'too
    much blank space') and how the stat tiles that say nothing collapse. config.json's
    block laid over atrium/config_defaults.json "live" -> "board" -> "layout" dict by dict."""
    return conf.layered(("live", "board", "layout"), ("live", "board", "layout"))


def tabs_cfg() -> dict:
    """ "live" -> "board" -> "tabs": the page's tabs (app.js tabs; Chuen 19 Dec 2026). config.json's keys
    laid over atrium/config_defaults.json "live" -> "board" -> "tabs"."""
    return conf.layered(("live", "board", "tabs"), ("live", "board", "tabs"))


FOCUS_PAGE_KEYS = ("storage_key", "override", "cards", "rows", "keep", "pick", "pick_card", "pick_fallback",
                   "due", "due_card", "due_attr", "due_fallback", "folds", "words")


def focus_cfg() -> dict:
    """ "live" -> "board" -> "focus": the study focus view (ROADMAP 'Add a study focus view').
    config.json's keys laid over atrium/config_defaults.json "live" -> "board" -> "focus"
    (rows and words key by key)."""
    return conf.layered(("live", "board", "focus"), ("live", "board", "focus"), ("rows", "words"))


def _slot_hours(s: str) -> float:
    h, m = str(s).split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 24 and 0 <= m < 60) or h * 60 + m > 24 * 60:
        raise ValueError(s)
    return h + m / 60


def focus_page(now: dt.datetime) -> dict:
    """What app.js needs for the focus view: focus_cfg's page keys, the study slots (focus.slots,
    else suggest.study_slots) with their hours since midnight, and whether today is a day off
    (focus.days_off, else suggest.days_off: then no slot turns focus on by itself). {} when off.
    A slot that cannot be read, or ends before it starts, is left out (the others still count)."""
    c = focus_cfg()
    if not c.get("on"):
        return {}
    from . import suggest
    sc = suggest._c()
    slots = []
    for s in (c.get("slots") or sc.get("study_slots") or []):
        try:
            a, b = _slot_hours(s["from"]), _slot_hours(s["to"])
        except (KeyError, TypeError, ValueError):
            continue
        if a < b:
            slots.append({"from": s["from"], "to": s["to"], "from_h": a, "to_h": b})
    days_off = c.get("days_off") if c.get("days_off") is not None else sc.get("days_off") or []
    out = {k: c[k] for k in FOCUS_PAGE_KEYS if k in c}
    return dict(out, slots=slots, day_off=now.strftime("%A") in days_off)


def focus_button() -> str:
    """The header's Focus button (app.js words it and presses it; it sends nothing to the server)."""
    try:
        c = focus_cfg()
    except Exception:  # noqa: BLE001 -- a broken block: no button, the page as it was
        return ""
    if not c.get("on"):
        return ""
    w, key = c["words"], (interact.page_cfg().get("keys") or {}).get("focus", "")
    return (f'<button class="theme" id="focus" type="button" aria-pressed="false" title="{e(w["title_off"])}"'
            + (f' aria-keyshortcuts="{e(key)}"' if key else "") + f'>{e(w["label_off"])}</button>')


def fold(key: str, summary: str, body: str, cls: str = "") -> str:
    """A disclosure the compact view shuts (app.js, by data-fold; on a wider window it stays open
    and cannot be shut). Rendered open, so the page without its script still shows everything.
    cls "bare": the summary line is shown only in compact (the card's heading says it otherwise)."""
    return (f'<details class="fold{" " + e(cls) if cls else ""}" data-fold="{e(key)}" open>'
            f'<summary class="mh">{e(summary)}</summary>{body}</details>')


def folds(name: str):
    """compact.folds[name], or None when the config has no such fold (a broken block folds nothing)."""
    try:
        return compact_cfg()["folds"].get(name)
    except Exception:  # noqa: BLE001 -- the page without folds is the page as it was
        return None


def legend(look: dict) -> str:
    """The footer's key to the status dots: one dot (the cards' own .sd) and its word each."""
    return "".join(f'<span class="lk"><i class="sd {e(l.get("class", ""))}"></i>{e(l.get("text", ""))}</span>'
                   for l in look.get("legend") or [] if isinstance(l, dict))


def _path(p) -> Path:
    """A config path: ~ and %VARS% expanded; a relative one is under this checkout."""
    q = Path(os.path.expandvars(str(p))).expanduser()
    return q if q.is_absolute() else snapshot.REPO / q


def _loop(x: dict) -> str:
    from . import loop  # the Loop card: atrium/loop.py (it imports this module)
    return loop.card(x)


def _dive(x: dict) -> str:
    from . import dive  # the Dive card: atrium/dive.py (it imports this module)
    return dive.card(x)


def _study(x: dict) -> str:
    from . import study  # the Study card: atrium/study.py (it imports this module)
    return study.card(x)


def _study_on() -> bool:
    """Whether the Study card is drawn at all: only while config turns it on (atrium/study.py)."""
    try:
        from . import study
        return study.on()
    except Exception:  # noqa: BLE001 -- a broken study block: no card, never no page
        return False


def _dive_on() -> bool:
    """Whether the Dive card is drawn at all: only while config turns it on (atrium/dive.py)."""
    try:
        from . import dive
        return dive.on()
    except Exception:  # noqa: BLE001 -- a broken dive block: no card, never no page
        return False


def _progress(x: dict) -> str:
    if not x["progress"]:
        return _none(x["words"])
    return "".join(f'<div class="reset wide" style="--c:{e(_colour(p["colour"], x))}"><b>{e(p["label"])}</b>'
                   f'<div class="bar"><i style="width:{p["pct"]}%"></i></div><span class="cd">{e(p["text"])}</span></div>'
                   for p in x["progress"])


# -- the board --------------------------------------------------------------------
def _start(x: dict, b: dict) -> tuple[dict, str]:
    """x with the words, the log and the per-build reads every card shares; and whether the log was cut."""
    log, got = log_tail()
    x = dict(x, words=b["words"], log=log)
    from . import loop  # atrium/loop.py imports this module
    x = loop.observing(x)  # each loop read once for the whole build: every card the same answer
    if "counts" not in x:
        x["counts"] = day_counts(x["state"], x["now"], x["log"], *_open_ids(x["t"]))
    try:
        x["idle"], x["idle_paused"] = idle_reason(x)
    except Exception:  # noqa: BLE001 -- no reason to give: the cards fall back to the empty word
        x["idle"], x["idle_paused"] = "", False
    return x, got


def _problems(x: dict, b: dict, got) -> dict:
    """The lines each card says about its own sources, by card id."""
    problems = source_problems(b)
    for table, why in (x.get("failed") or {}).items():
        for cid in (b.get("table_cards") or {}).get(table, []):
            if b["words"].get("cant_table"):
                problems.setdefault(cid, []).append(b["words"]["cant_table"].format(table=table, why=why))
    rl = b["runner_log"]
    cut = tail_problem(got, rl["file"], rl["lines"], b["words"].get("cant_tail", ""))
    if cut:
        for cid in rl.get("cards") or []:
            problems.setdefault(cid, []).append(cut)
    return problems


def _guarded(b: dict):
    def guard(make, *args):
        """One card's html; its own failure is a line on that card, never the page's."""
        try:
            return make(*args)
        except Exception as exc:  # noqa: BLE001 -- the rest of the board still renders
            return f'<div class="none cant">{e(b["words"].get("cant_build", "{why}").format(why=type(exc).__name__))}</div>'
    return guard


def _top(x: dict, b: dict) -> tuple[list, dict, str]:
    """The running timers, then the verdict and the header."""
    try:
        runs = _running(x)
    except Exception:  # noqa: BLE001 -- no timers, but every card still renders
        runs = []
    try:
        verdict, header = _header(x, runs)
    except Exception as exc:  # noqa: BLE001
        verdict = {"level": "bad", "text": b["words"].get("cant_build", "{why}").format(why=type(exc).__name__), "pill": ""}
        header = f'<div><h1 data-section="title">{e(b["title"])}</h1><div class="none cant">{e(verdict["text"])}</div></div>'
    return runs, verdict, header


def _do_next_card(x: dict, b: dict, problems: dict):
    """The Do next card's builder; reads the suggestions once into x["do_next"]."""
    # the Do next card's inputs, each guarded: a bad parked reason or a dead model check
    # costs the card those inputs (and says so), never the build
    try:
        up = _cached("ollama", b["local"]["cache_s"], _ollama) is not None
    except Exception:  # noqa: BLE001 -- read as the model being down
        up = False
    try:
        needs = [n for n in snapshot.waiting_items(x["t"].get("tasks", [])) if n.get("kind") != "note"]
    except Exception as exc:  # noqa: BLE001
        needs = []
        if b["words"].get("cant_needs"):
            problems.setdefault("do_next", []).append(b["words"]["cant_needs"].format(why=type(exc).__name__))

    # the suggestions are read once: the Do next card shows them, the Today card lists the
    # ones with a due date; a failure is the Do next card's line
    from . import suggest  # the Do next card: atrium/suggest.py
    try:
        x["do_next"], do_err = suggest.current(x["now"], needs, model_up=up), None
    except Exception as exc:  # noqa: BLE001 -- raised again inside the card's guard
        x["do_next"], do_err = None, exc

    def _do_next(x, err=do_err):
        if err is not None:
            raise err
        return suggest.card(x["do_next"])
    return _do_next


def _plain_cards(x: dict, b: dict, problems: dict) -> dict:
    """The cards that are one function of x, by id."""
    plain = {"tree": _tree, "local": _local, "merged": _merged, "up_next": _up_next, "tokens": _tokens,
             "credits": _credits, "limits": _limits, "activity": _activity, "today": _today,
             "projects": _projects, "roadmaps": _roadmaps, "loop": _loop, "progress": _progress, "markets": _markets, "funds": _funds,
             "sponsors": _sponsors}
    if _dive_on():  # off: a "dive" entry in cards draws nothing
        plain["dive"] = _dive
    if _study_on():  # off: a "study" entry in cards draws nothing
        plain["study"] = _study
    if any(card["id"] == "do_next" for card in b["cards"]):
        plain["do_next"] = _do_next_card(x, b, problems)
    return plain


def _cards(x: dict, b: dict, problems: dict, plain: dict, runs: list, guard, src) -> list:
    """Every card of the board, in the config's order, each with its problems and source line."""
    from . import loop
    cards = []
    for card in b["cards"]:
        cid, cls = card["id"], card.get("class", "")
        heading = b["headings"].get(cid, "")
        h3 = f"<h3>{e(heading)}</h3>"
        note = problems.get(cid, [])
        if cid == "lanes":
            foot = src(cid)
            for a in x["agents"]:
                busy = any(r["lane"] == a["lane"] for r in runs) or bool(loop.working(x, a["lane"]))
                cards.append({"key": f'lane:{a["lane"]}', "section": "lane",
                              "cls": f'agent {cls}{"" if busy else " idle"}'.strip(),
                              "style": f'--c:{a["colour"]}', "html": _with_note(guard(_lane_card, a, x, runs), note) + foot})
        elif cid == "cursors":
            # app.js redraws only the rows of this card (its pointer layer stays): the line goes in them
            rows = _note(note) + guard(_cursor_rows, x) + src(cid)
            cards.append({"key": cid, "section": cid, "cls": f"ws {cls}".strip(), "style": "", "heading": heading,
                          "rows": rows,
                          "html": f'{h3}<div class="where"><div class="rows">{rows}</div>'
                                  f'<div class="layer" aria-hidden="true"></div></div>'})
        elif cid == "needs_look":
            body, on = guard(_needs_look, x, runs), False
            if isinstance(body, tuple):
                body, on = body
            cards.append({"key": cid, "section": cid, "cls": f'{cls}{" alert" if on else ""}'.strip(), "style": "",
                          "html": h3 + _note(note) + body + src(cid)})
        elif cid in plain:
            cards.append({"key": cid, "section": cid, "cls": f"card-{cid} {cls}".strip(), "style": "",
                          "html": h3 + _note(note) + guard(plain[cid], x) + src(cid)})
    return cards


def _page_cfg(x: dict) -> tuple[dict, dict, dict, dict]:
    """The page's look, compact, focus and layout blocks; a broken one costs the page that block, never its data."""
    try:
        look = look_cfg()
    except Exception:  # noqa: BLE001 -- a broken look block costs the page its sizes, never its data
        look = {}
    try:
        cx = compact_cfg()
        compact = {k: cx[k] for k in ("widths", "compact_at", "first", "storage_key", "vars")}
    except Exception:  # noqa: BLE001 -- a broken compact block: the page has one layout, never no data
        compact = {}
    try:
        focus = focus_page(x["now"])
    except Exception:  # noqa: BLE001 -- a broken focus block: no focus view, never no data
        focus = {}
    try:
        lay = layout_cfg()
        layout = {k: lay[k] for k in LAYOUT_PAGE_KEYS if k in lay} if lay.get("on") else {}
    except Exception:  # noqa: BLE001 -- a broken layout block: the grid as it was, never no data
        layout = {}
    return look, compact, focus, layout


def build(x: dict) -> dict:
    """The board for live.collect()'s data. x: now, t (snapshot tables), state, agents, usage,
    where, timeline, progress, markets, power, live_words, titles."""
    b = _b()
    x, got = _start(x, b)
    problems, guard = _problems(x, b, got), _guarded(b)
    runs, verdict, header = _top(x, b)
    plain = _plain_cards(x, b, problems)
    # each card's own sources and their age, apart from the header's build time (atrium/freshness.py)
    from . import freshness
    try:
        fc = freshness.cfg()
        seen = freshness.gather(x, b, fc)
    except Exception:  # noqa: BLE001 -- no source lines: the cards themselves still render
        fc, seen = {}, {}
    try:  # Orchestra paused: its old sources said once, under the header, not on every card
        header += freshness.paused_notice(seen, x["now"], x.get("idle") or "", fc) if seen else ""
    except Exception:  # noqa: BLE001 -- no notice; the cards' own lines still say paused
        pass

    def src(cid):
        try:
            return freshness.card_line(cid, seen, x["now"], fc, b.get("source_why") or {}) if seen else ""
        except Exception:  # noqa: BLE001 -- that card without its line
            return ""
    cards = _cards(x, b, problems, plain, runs, guard, src)
    look, compact, focus, layout = _page_cfg(x)
    return _page(x, b, verdict, header, runs, guard, cards, look, compact, focus, layout)


def _page(x, b, verdict, header, runs, guard, cards, look, compact, focus, layout) -> dict:
    """The dict live.collect() hands the page."""
    theme = b["theme"]
    return {"compact": compact, "focus": focus, "layout": layout, "title": b["title"], "verdict": verdict, "header": header, "running_n": len(runs),
            "rings": guard(_rings, x), "cards": cards,
            "look": {"vars": look.get("vars") or {}, "bars": look.get("bars", "")}, "legend": guard(legend, look),
            "theme": theme, "theme_storage_key": b["theme_storage_key"], "clock": b["clock"],
            "theme_default": b.get("theme_default", ""), "theme_cycle": b.get("theme_cycle") or list(theme),
            "favicon": dict(b["favicon"], arcs=[a["colour"] for a in x["agents"]],
                            dot=theme[b["favicon"]["scheme"]][verdict["level"]], dot_r=b["favicon"]["dot"]),
            "cursor_cfg": x["where"]["cursor_cfg"], "bar_full_pct": b["lane_card"]["bar_full_pct"],
            "words": {k: b["words"][k] for k in ("timer", "timer_limit")},
            "ix": interact.page_cfg(), "tabs": guard(tabs_cfg), "fx": b.get("fx") or {}}


def card_html(card: dict) -> str:
    style = f' style="{e(card["style"])}"' if card["style"] else ""
    return (f'<div class="w {e(card["cls"])}" data-key="{e(card["key"])}" data-section="{e(card["section"])}"'
            f'{style}>{card["html"]}</div>')


def render(data: dict) -> str:
    """The whole page as one HTML document, from collect()'s data: the same header, rings and
    cards app.js puts on screen (it only adds the clock, the timers and the gliding pointers)."""
    b = data["board"]
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{e(b["title"])}</title></head><body>'
            f'<header class="top" id="top" data-section="header">{b["header"]}</header>'
            f'<div class="rings" id="rings" data-section="rings">{b["rings"]}</div>'
            f'<div class="grid" id="grid">{"".join(card_html(c) for c in b["cards"])}</div></body></html>')


# -- the cards, one module each (they reach back here as B.<name>; imported last on purpose) --
from .board_rings import (  # noqa: E402,F401
    _ring_figures, _loops_running, _quiet, _rings)
from .board_needs import (  # noqa: E402,F401
    needs_cfg, _dur, need_rows, _need_li, _needs_look)
from .board_tree import (  # noqa: E402,F401
    _node, _roadmap_kids, _tree, _tree_kids)
from .board_projects import (  # noqa: E402,F401
    _projects, read_roadmap, parse_roadmap, roadmap_items, roadmap_problem, match_item, roadmap_activity,
    _title_of, item_title, ROADMAPS_KEYS, roadmaps_cfg, project_files, _git_commit, last_commit, parse_status,
    _git_status, _work_due, work_status, work_due, work_settle, work_line, _project_line, project_row,
    _roadmaps)
from .board_local import (  # noqa: E402,F401
    _tile, _local, _token_sum, _tokens, _credits, _limits, _lane_limits)
from .board_allowance import (  # noqa: E402,F401
    allowance_cfg, _span, _allow_text, allowance_rows, _windows, _window_name, allowance_limits,
    allowance_note, _allow_row)
from .board_today import (  # noqa: E402,F401
    today_cfg, day_start, _orchestra_today, _loop_today, _due_today, today_rows, _today)
from .board_sponsors import (  # noqa: E402,F401
    _read_sponsors, _sponsors)
from .board_markets import (  # noqa: E402,F401
    _markets, _num, _insiders, _read_funds, _funds)
