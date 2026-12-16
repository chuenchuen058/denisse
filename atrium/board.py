"""The v3 mission board of the live Atrium page: its figures and its HTML.

live.collect() hands over what it already read (snapshot tables, the runner's state.json, the
agents, cursors, timeline, power); this adds the few reads the board needs on top (runner.log
lines, hot.md sections, Ollama /api/ps, the GPU, the exam and digest state files), all read-only,
and renders every section as HTML here, so the page app.js shows is the page a test can check.
Nothing here is sample data: a section with nothing to read shows the empty word. Every word,
colour, limit, path and log pattern: atrium/config.json "live" -> "board". Layout after
atrium/design/mission-board-reference.html.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import math
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

from . import conf, context, interact, run_claude, snapshot, usage_ledger as tokens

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
        rows.append({"id": r["id"], "lane": r["lane"], "task": r["task"], "file": files.get(r["id"], ""),
                     "start_h": round((since - midnight).total_seconds() / 3600, 4), "timeout_s": timeout,
                     "stuck": bool(timeout and (x["now"] - since).total_seconds() > timeout)})
    return rows


def _fmt_n(n: float, c: dict) -> str:
    for size, unit in c["units"]:
        if n >= size:
            return c["unit_format"].format(n=n / size, unit=unit)
    return str(int(n))


def _ring_figures(x: dict) -> dict:
    usage = x["t"]["usage"]
    spend = (x["t"]["spend"] or [{}])[0]
    n = x["counts"]
    return {"pass": (n["passed"], n["runs"]),
            "slots": (sum(u.get("busy", 0) for u in usage), sum(u.get("slots", 0) for u in usage)),
            "ready": (sum(a["state"] != "bad" for a in x["agents"]), len(x["agents"])),
            "spend": (spend.get("cost_usd", 0) or 0, spend.get("cap_usd", 0) or 0),
            "loops": _loops_running(x)}


def _loops_running(x: dict):
    """(Claude Code loops running, loops configured) as this build observed them (the Loop card's
    own look, loop.Observations), or None when the loops could not be read."""
    from . import loop  # atrium/loop.py imports this module
    try:
        ob = loop.observed(x)
        projects = [p for p in ob.cfg.get("projects") or [] if isinstance(p, dict)]
        return sum(bool(ob.of(p).get("live")) for p in projects), len(projects)
    except Exception:  # noqa: BLE001 -- the tile says it could not count, the others are drawn
        return None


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


def _quiet(r: dict, v, m, x: dict) -> bool:
    """Whether a stat tile would say nothing (its config "quiet" rules): "empty" = nothing to
    count, "zero" = nothing counted, "paused_zero" = nothing counted while Orchestra is paused."""
    rules = r.get("quiet") or []
    return (("empty" in rules and not m) or ("zero" in rules and bool(m) and not v)
            or ("paused_zero" in rules and bool(m) and not v and bool(x.get("idle_paused"))))


def _rings(x: dict) -> str:
    """The stat tiles. The ones that would say nothing (no data, a paused source: their "quiet"
    rules) are not tiles: they collapse into one short line after the others (layout.rings)."""
    b = _b()
    g, figures, out, hushed = b["ring"], _ring_figures(x), [], []
    try:
        lay = layout_cfg().get("rings") or {}
    except Exception:  # noqa: BLE001 -- a broken layout block: every tile drawn, as before
        lay = {}
    labels = b["counts"]["labels"]
    circ = 2 * math.pi * g["radius"]
    for r in b["rings"]:
        got = figures.get(r["key"], (0, 0))
        v, m = got if got is not None else (0, 0)
        pct = min(100, round(100 * v / m)) if m else 0
        value = r["value"].format(v=v, m=m, pct=pct) if m else x["words"]["dash"]
        label = (labels.get(f'ring_{r["key"]}', r["label"]).format(v=v, m=m, pct=pct) if m
                 else r.get("cant", r["empty"]) if got is None else r["empty"])
        if lay and _quiet(r, v, m, x):
            hushed.append(lay["text"].format(value=value, label=label) if m else label)
            continue
        circle = (f'<circle cx="{g["box"] / 2}" cy="{g["box"] / 2}" r="{g["radius"]}" fill="none" '
                  f'stroke-width="{g["stroke"]}"')
        out.append(f'<div class="w rg" data-ring="{e(r["key"])}"><svg viewBox="0 0 {g["box"]} {g["box"]}">'
                   f'{circle} stroke="var(--line)"/>'
                   + (f'{circle} stroke="{e(_colour(r["colour"], x))}" stroke-linecap="round" '
                      f'stroke-dasharray="{circ * pct / 100:.1f} {circ:.1f}"/>' if pct else "")
                   + f'</svg><div><div class="v">{e(value)}</div><div class="l">{e(label)}</div></div></div>')
    if hushed:
        lead = lay.get("lead", "").format(idle=x.get("idle") or "") if x.get("idle_paused") else ""
        text = lay["join"].join([t for t in [lead] if t] + hushed)
        out.append(f'<div class="rg-quiet" data-ring-quiet data-span="{int(lay.get("quiet_span", 1))}">'
                   f'<span class="sd idle"></span><span class="t">{e(text)}</span></div>')
    return "".join(out)


def _lane_card(a: dict, x: dict, runs: list[dict]) -> str:
    w, c = x["words"], _b()["lane_card"]
    mine = [r for r in runs if r["lane"] == a["lane"]]
    from . import loop  # atrium/loop.py imports this module
    loops = loop.working(x, a["lane"])  # the Claude Code loops running on this agent (config live.board.loop.lane)
    u = x["usage"].get(a["lane"], {})
    body, meta = "", []
    if mine or loops:
        state = w["state_working"]
        for r in mine[:c["max_tasks"]]:
            body += (f'<div class="task">{e(r["task"])}</div>'
                     + (f'<div class="file">{e(r["file"])}</div>' if r["file"] else "")
                     + f'<div class="prog"><i></i></div><div class="meta" data-timer data-start-h="{r["start_h"]}" '
                       f'data-timeout-s="{r["timeout_s"] or ""}"></div>')
        body += loop.lane_rows(loops[:max(0, c["max_tasks"] - len(mine))], x["now"])
        if len(mine) + len(loops) > c["max_tasks"]:
            body += f'<div class="meta">{e(loop.cfg()["words"]["lane_more"].format(n=len(mine) + len(loops) - c["max_tasks"]))}</div>'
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


# -- needs a look: what needs Chuen (config "needs"; Codex review, 20 Nov 2026) ---------
def needs_cfg() -> dict:
    """ "live" -> "board" -> "needs" over atrium/config_defaults.json "live" -> "board" -> "needs", dict by
    dict, so a config copy older than the strip still serves."""
    return conf.layered(("live", "board", "needs"), ("live", "board", "needs"))


def _dur(seconds: float, w: dict) -> str:
    m = max(0, int(seconds // 60))
    return w["dur_h"].format(h=m // 60, m=m % 60) if m >= 60 else w["dur_min"].format(m=m)


def need_rows(x: dict, runs: list[dict], c: dict) -> tuple[list[dict], list[str]]:
    """(rows, problems): every thing that needs Chuen, each {kind, key, title, reason, task (its
    id, or ""), loop (the project, or None), restart (Start is offered)}, sorted by c's order and
    one per key (a loop's canonical repo, a task's id: the kind earlier in order wins); problems:
    a "can't read" line for each loop whose state could not be read. Reads only what the page
    reads already: the loops' logs and processes (loop.status), the running tasks, the tasks table."""
    from . import loop
    nw, rows, problems = c["words"], [], []
    ob = loop.observed(x)  # the build's one look at each loop, shared with the other cards
    lc = ob.cfg
    on = loop.buttons(lc)
    for p, st, err in loop.shown(ob):  # the config's loops and their worktree copies
        name = p.get("name", "") if isinstance(p, dict) else ""
        try:
            if err is not None:
                raise err
            key = ("loop", loop.repo_key(p))
        except Exception as exc:  # noqa: BLE001 -- one loop that cannot be read is said, not taken for a need
            problems.append(nw["cant_loop"].format(name=name, why=type(exc).__name__))
            continue
        kind = c["loop_states"].get(st["state"])
        if not kind or st.get("pending"):  # running, starting, a clean stop, done: nothing to do
            continue
        reason = st["why"] or lc["words"]["state"].get(st["state"], st["state"]).format(time="", min="")
        rows.append({"kind": kind, "key": key, "title": name, "reason": reason, "task": "", "loop": p,
                     "restart": bool(on and p.get("start") and st["startable"] and kind in c["restart_kinds"])})
    labels = {a["lane"]: a["label"] for a in x.get("agents") or []}
    midnight = dt.datetime.combine(x["now"].date(), dt.time())
    for r in runs or []:
        if r.get("stuck"):
            ran = (x["now"] - midnight).total_seconds() - r["start_h"] * 3600
            rows.append({"kind": "stuck_run", "key": ("task", r["id"]), "title": r["task"], "task": r["id"],
                         "reason": nw["stuck"].format(lane=labels.get(r["lane"], r["lane"]), dur=_dur(ran, nw),
                                                      limit=_dur(r["timeout_s"] or 0, nw)),
                         "loop": None, "restart": False})
    for t in x["t"].get("tasks") or []:
        kind = c["task_statuses"].get(t.get("status"))
        if not kind:
            continue
        if t["status"] == "parked":
            try:
                reason = snapshot.parked_reason(t, snapshot._c()["waiting"])[0]
            except Exception as exc:  # noqa: BLE001 -- the task stays listed, its reason said to be missing
                reason = nw["no_reason"].format(why=type(exc).__name__)
        else:
            reason = nw["draft_reason"]
        rows.append({"kind": kind, "key": ("task", t["id"]), "title": t.get("task") or t["id"], "task": t["id"],
                     "reason": reason, "loop": None, "restart": False})
    order = c["order"]
    rows.sort(key=lambda r: order.index(r["kind"]) if r["kind"] in order else len(order))  # stable: config order within a kind
    seen, out = set(), []
    for r in rows:
        if r["key"] not in seen:
            seen.add(r["key"])
            out.append(r)
    return out, problems


def _need_li(r: dict, c: dict) -> str:
    from . import loop
    nw = c["words"]
    label = nw["kind"].get(r["kind"], r["kind"])
    dot = f'<span class="sd {e(c["class"].get(r["kind"], ""))}"></span><b>{e(label)}</b>'
    title, reason = _cut(r["title"], c["title_chars"]), _cut(r["reason"], c["reason_chars"])
    if r["task"]:  # a click opens its task drawer (interact: rows carrying a task id)
        return (f'<li data-task="{e(r["task"])}" data-status="{e(label)}">{dot}<span class="t">{e(title)}</span>'
                f'<span class="why">{e(reason)}</span></li>')
    p, lc = r["loop"], loop.cfg()
    href = f' href="#{e(lc["anchor"].format(key=p["key"]))}"' if lc.get("anchor") else ""
    btn = ""
    if r["restart"]:  # the Loop card's own Start (same POST, token and checks), worded as a restart
        btn = (f'<span class="lbtn"><button type="button" data-loop-act="start" data-loop-key="{e(p["key"])}" '
               f'data-confirm="{e(nw["confirm_restart"].format(name=p.get("name", "")))}">{e(nw["restart"])}</button></span>')
    return (f'<li class="need-loop">{dot}<a class="t"{href}>{e(title)}</a>{btn}'
            f'<span class="why">{e(reason)}</span>'
            f'<span class="lsaid" data-loop-said="{e(p["key"])}" role="status"></span></li>')


def _needs_look(x: dict, runs: list[dict] | None = None) -> tuple[str, bool]:
    """The Needs a look card: how many things need Chuen, the count of each kind, and one row
    each (need_rows), the alert tint while one of alert_kinds is among them."""
    w, c = x["words"], needs_cfg()
    rows, problems = need_rows(x, runs if runs is not None else _running(x), c)
    nw = c["words"]
    n: dict[str, int] = {}
    for r in rows:
        n[r["kind"]] = n.get(r["kind"], 0) + 1
    sub = nw["count_join"].join(nw["count"].get(k, "{n}").format(n=v) for k, v in n.items()) or w["needs_none"]
    shown = rows[:c["max"]]
    # an alert kind's row says so (data-need-alert): the study focus view keeps only those (focus_cfg)
    items = "".join(_need_li(r, c).replace(">", ' data-need-alert="">', 1) if r["kind"] in c["alert_kinds"]
                    else _need_li(r, c) for r in shown)
    if len(rows) > len(shown):
        items += f'<li class="more">{e(nw["more"].format(n=len(rows) - len(shown)))}</li>'
    html_out = (f'<div class="big">{len(rows)}</div><div class="why">{e(sub)}</div>'
                + (f'<ul class="needs">{items}</ul>' if items else "") + _note(problems))
    return html_out, any(r["kind"] in c["alert_kinds"] for r in rows)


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


def _node(cls: str, text: str, small: str = "") -> str:
    return (f'<span class="nd {e(cls)}"><i></i>{e(text)}'
            + (f' <small>{e(small)}</small>' if small else "") + '</span>')


def read_roadmap(g: dict) -> dict:
    """A project's ROADMAP.md checklist (`- [x]` done, `- [!]` blocked, `- [ ]` to do) as
    {items: [{title, status, text}], error, why}: error None, "missing" (no such file) or
    "unreadable" (it could not be opened or decoded; why says how, with no file text). The path goes
    through _path (~ and %VARS%, relative = this checkout); it is decoded as g's encoding / errors
    (roadmaps.parse: utf-8-sig drops the BOM Windows editors write, which kept a first-line item from
    matching), and CRLF / lone CR read as LF (Codex review, 20 Nov 2026). Which item is being built
    is not read here: it is what a running loop's session says it is on (roadmap_activity)."""
    out = {"items": [], "error": None, "why": ""}
    rc = roadmaps_cfg()
    g, w = {**rc["parse"], **g}, rc["words"]  # a group without its own decoding keys reads as the card's
    enc = g["encoding"]
    try:
        raw = _path(g["path"]).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return dict(out, error="missing")
    except OSError as exc:
        return dict(out, error="unreadable", why=exc.strerror or type(exc).__name__)
    try:
        text = raw.decode(enc, g["errors"])
    except UnicodeDecodeError as exc:
        return dict(out, error="unreadable", why=w["why_bytes"].format(encoding=enc, at=exc.start))
    except LookupError:  # an encoding or errors name Python does not know: the config's mistake
        return dict(out, error="unreadable", why=w["why_encoding"].format(encoding=enc))
    out["items"] = parse_roadmap(text, g)
    return out


def parse_roadmap(text: str, g: dict) -> list[dict]:
    """A roadmap's decoded text as its checklist items [{title, status, text}], read as g's
    item_pattern / marks / title_end / title_lead (over roadmaps.parse); CRLF / lone CR as LF.
    read_roadmap reads the file; the weekly digest (digest.weekly) reads older versions from git."""
    g = {**roadmaps_cfg()["parse"], **g}
    text = re.sub(r"\r\n?", "\n", text)
    item, end = re.compile(g["item_pattern"], re.M), re.compile(g["title_end"])
    lead = re.compile(g["title_lead"]) if g.get("title_lead") else None
    return [{"title": _title_of(m.group("text"), end, lead), "status": g["marks"].get(m.group("mark"), "todo"),
             "text": m.group("text").strip()} for m in item.finditer(text)]


def roadmap_items(g: dict) -> list[dict]:
    """read_roadmap(g)'s items: [] for a missing or unreadable file as for one with no checklist."""
    return read_roadmap(g)["items"]


def roadmap_problem(r: dict, path) -> str:
    """The words for a read_roadmap result that has no items ("" if it has some): no file, a file
    that could not be read (and why), or a file with no checklist line. path: as the config has it."""
    if r["items"]:
        return ""
    w = roadmaps_cfg()["words"]
    if r["error"] == "unreadable":
        return w["unreadable"].format(path=path, why=r["why"])
    return (w["no_roadmap"] if r["error"] == "missing" else w["no_items"]).format(path=path)


def match_item(said: str, items: list[dict], min_chars: int) -> int | None:
    """The index of the one item whose checklist text starts with what a loop logged for its
    session (tools/fable_loop.py logs the line's first characters), or None: nothing logged, no
    item, or more than one. Fewer than min_chars logged must be an item's whole text."""
    said = (said or "").strip()
    if not said:
        return None
    hits = [i for i, r in enumerate(items)
            if (r.get("text", "").startswith(said) if len(said) >= min_chars else r.get("text") == said)]
    return hits[0] if len(hits) == 1 else None


def roadmap_activity(key, items: list[dict], now: dt.datetime, c: dict, ob=None) -> dict:
    """What the loop under live.board.loop key `key` is doing to a roadmap's items: {mode, index,
    label, why}. mode: none (no loop key, or no such loop), active (index: the open item its session
    is on, the loop's process confirmed running), idle (the loop is not on an item: stopped,
    sleeping, between sessions...) or unknown (it is, or may be, on one, but which item or whether
    its process runs could not be told). label: the Loop card's words for its state; why: the
    roadmaps words.act_* saying why no item is claimed. c: roadmaps_cfg(). ob: the build's
    loop.Observations (loop.observed), else the loop is read now."""
    out = {"mode": "none", "index": None, "label": "", "why": ""}
    if not key or not items:
        return out
    from . import loop  # atrium/loop.py imports this module
    ob = ob or loop.Observations(now)
    lc = ob.cfg
    p = next((p for p in lc.get("projects") or [] if isinstance(p, dict) and p.get("key") == key), None)
    if not p:
        return out
    w, states = c["words"], lc["words"]["state"]
    try:
        st = ob.of(p)
    except Exception:  # noqa: BLE001 -- a loop that cannot be read claims no item
        return dict(out, mode="unknown", label=states.get(lc["unknown_state"], ""), why=w["act_unverified"])
    when = _when(st["until"], now, lc["time_today"], lc["time_other"]) if st.get("until") else ""
    out.update(mode="idle", label=states.get(st["state"], st["state"]).format(time=when, min=st.get("quiet_min", 0)))
    on_item = st["state"] in lc["on_item_states"]
    if st["state"] == lc["unknown_state"]:
        out.update(mode="unknown", why=w["act_unverified"])
    elif on_item and st["event"] == lc["session_event"]:
        i = match_item(st["item"], items, c["min_match_chars"])
        if st["proc"] != loop.ALIVE:  # the log says a session, but no process was seen running it
            out.update(mode="unknown", why=w["act_unverified"])
        elif i is None:
            out.update(mode="unknown", why=w["act_unknown_item"])
        elif items[i]["status"] == "todo":
            out.update(mode="active", index=i, why="")
        elif items[i]["status"] == "done":  # ticked by the session, which is still committing
            out["why"] = w["act_finishing"]
        else:
            out.update(mode="unknown", why=w["act_unknown_item"])
    elif on_item:  # its last line ended a session (or switched model): the next has not begun
        out["why"] = w["act_between"]
    return out


def _title_of(line: str, end, lead) -> str:
    line = line.strip()
    # a flag word before the title ("URGENT - lag trim (...)") is kept with it, not taken for it
    flag = lead.match(line) if lead else None
    head = flag.group(0) if flag else ""
    return (head + end.split(line[len(head):], maxsplit=1)[0]).strip()


def item_title(line: str, g: dict) -> str:
    """A checklist item's title from its text, as roadmap_items cuts it (g: title_end, title_lead)."""
    return _title_of(line, re.compile(g["title_end"]), re.compile(g["title_lead"]) if g.get("title_lead") else None)


def _roadmap_kids(g: dict, c: dict, now: dt.datetime | None = None, ob=None) -> list[str]:
    rc = roadmaps_cfg()
    r = read_roadmap(g)  # the group's own keys over the Projects card's reading (roadmaps.parse)
    items = r["items"]
    if r["error"] == "unreadable":  # said in this branch, the others kept (Codex review, 20 Nov 2026)
        return [f'<li>{_node(g.get("error_class", ""), _cut(roadmap_problem(r, g["path"]), c["item_chars"]))}</li>']
    if not items:  # no file or no checklist: no branch, as an empty hot.md section has none
        return []
    act = roadmap_activity(g.get("loop"), items, now or dt.datetime.now(), rc, ob)
    if act["mode"] == "active":  # only the item a running session is on is "now"
        items[act["index"]] = dict(items[act["index"]], status="now")
    kids = []
    for s in g["statuses"]:
        rows = [r for r in items if r["status"] == s["status"]]
        if s.get("newest_first"):
            rows.reverse()
        if not rows:
            continue
        shown = rows[:s.get("max", g["max_per_status"])]
        leaves = "".join(f'<li>{_node(s["class"], _cut(r["title"], c["item_chars"]))}</li>' for r in shown)
        more = len(rows) - len(shown)
        if more > 0:
            leaves += f'<li>{_node(s["class"], g["more"].format(n=more))}</li>'
        kids.append(f'<li>{_node(s["class"], s["label"], str(len(rows)))}<ul>{leaves}</ul></li>')
    if act["mode"] in ("idle", "unknown") and g.get("loop_line"):  # why no item is "Building now"
        kids.insert(0, f'<li>{_node((g.get("loop_class") or {}).get(act["mode"], ""), g["loop_line"].format(state=act["label"]), act["why"])}</li>')
    if items and g.get("progress"):
        done = sum(r["status"] == "done" for r in items)
        kids.insert(0, f'<li>{_node(g["progress_class"], g["progress"].format(done=done, total=len(items), pct=round(100 * done / len(items))))}</li>')
    return kids


def _tree(x: dict) -> str:
    c = _b()["tree"]
    done_re = re.compile(c["done_pattern"])
    skip = {s.upper() for s in c["skip"]}
    labels = {a["lane"]: a["label"] for a in x["agents"]}
    branches = []
    for g in c["groups"]:
        try:
            kids = _tree_kids(g, c, x, done_re, skip, labels)
        except Exception as exc:  # noqa: BLE001 -- one group's failure is its own branch, not the tree's
            why = x["words"].get("cant_build", "{why}").format(why=type(exc).__name__)
            kids = [f'<li>{_node(g.get("error_class", ""), why)}</li>']
        if kids:
            branches.append(f'<ul data-group="{e(interact.group_key(g))}"><li><span class="nd">{e(g.get("title", ""))}</span>'
                            f'<ul>{"".join(kids)}</ul></li></ul>')
    if not branches:
        return _none(x["words"])
    legend = "".join(_node(l["class"], l["text"]) for l in c["legend"])
    # the branches flow down balanced columns (style.css .tree), no more columns than branches,
    # so a short branch leaves no hole under it (25 Nov 2026: Roblox far left, Parked far right)
    return (f'{interact.filter_bar()}<div class="tree" style="--tree-n:{len(branches)}">{"".join(branches)}</div>'
            f'{interact.filter_empty(x["words"])}<div class="leg">{legend}</div>')


def _tree_kids(g: dict, c: dict, x: dict, done_re, skip: set, labels: dict) -> list[str]:
    """One tree group's nodes (its source: hot.md section, Orchestra queue or a roadmap)."""
    kids = []
    if g["source"] == "hot":
        opened, done = [], []
        for t in _hot_bullets(c["note"], g["section"], c["skip_block"]):
            if not t or t.upper() in skip or snapshot.done_line(t):  # struck = done: not waiting
                continue
            m = done_re.match(t)
            (done if m else opened).append(m.group("text") if m else t)
        # an open bullet carries its whole text, so a click can run it in Claude (atrium/run_claude.py)
        run = ' data-run="hot" data-group="{g}" data-text="{t}"' if run_claude.cfg() else ""
        kids = ([f'<li{run.format(g=e(g["title"]), t=e(t))}>{_node(c["open_class"], _cut(t, c["item_chars"]))}</li>'
                 for t in opened[:c["max_open"]]]
                + [f'<li>{_node(c["done_class"], _cut(t, c["item_chars"]))}</li>' for t in done[:c["max_done"]]])
    elif g["source"] == "queue":
        queued = {t["id"] for t in _queued(x)}
        for s in g["statuses"]:
            rows = [t for t in x["t"]["tasks"] if t["status"] == s["status"]
                    and (s["status"] != "queued" or t["id"] in queued)]
            if not rows:
                continue
            leaves = "".join(
                f'<li data-task="{e(t["id"])}" data-status="{e(s["label"])}">' + _node(g["urgent_class"] if t["priority"] in g["urgent_priorities"] else s["class"],
                               _cut(t["task"], c["item_chars"]), labels.get(t["lane"], t["lane"])) + "</li>"
                for t in rows[:g["max_per_status"]])
            more = len(rows) - g["max_per_status"]
            if more > 0:
                leaves += f'<li>{_node(s["class"], x["live_words"]["more_files"].format(n=more))}</li>'
            kids.append(f'<li>{_node(s["class"], s["label"], str(len(rows)))}<ul>{leaves}</ul></li>')
    elif g["source"] == "roadmap":
        from . import loop  # atrium/loop.py imports this module
        kids = _roadmap_kids(g, c, x["now"], loop.observed(x))
    return kids


def _tile(name: str, dot: str, s: str = "", m: str = "", f: str = "") -> str:
    return (f'<div class="lt"><div class="n"><span class="sd {dot}"></span>{e(name)}</div>'
            f'<div class="s">{e(s)}</div>' + (f'<div class="m">{e(m)}</div>' if m else "")
            + (f'<div class="f">{e(f)}</div>' if f else "") + '</div>')


def _local(x: dict) -> str:
    c = _b()["local"]
    w, empty, now = c["words"], x["words"]["empty"], x["now"]
    stamp = lambda t: _when(t, now, c["time_today"], c["time_other"])
    tiles = []
    for t in c["tiles"]:
        kind, name = t["kind"], t["name"]
        if kind == "ollama":
            o = _cached("ollama", c["cache_s"], _ollama)
            if o is None:
                tiles.append(_tile(name, "bad", w["ollama_down"]))
                continue
            names = ", ".join(m["name"] for m in o["models"]) or w["no_model"]
            vram = sum(m["vram"] for m in o["models"]) / c["bytes_per_gb"]
            tiles.append(_tile(name, "run" if o["models"] else "", w["ollama_up"], names,
                               w["vram"].format(used=vram) if vram else ""))
        elif kind == "gpu":
            g = _cached("gpu", c["cache_s"], _gpu)
            tiles.append(_tile(name, "idle", empty) if g is None else
                         _tile(name, "", w["gpu_busy"].format(pct=g["pct"]),
                               w["gpu_mem"].format(used=g["used"], total=g["total"])))
        elif kind == "don":
            consult_re = re.compile(_b()["runner_log"]["consult_line"])
            hits = [(when, m) for when, rest in x["log"] if when.date() == now.date()
                    for m in [consult_re.match(rest)] if m]
            if not hits:
                tiles.append(_tile(name, "idle", w["no_consults"]))
                continue
            when, m = hits[-1]
            tiles.append(_tile(name, "", w["consults"].format(n=len(hits)), "",
                               w["last_consult"].format(time=stamp(when), confidence=m.group("confidence"))))
        elif kind == "evals":
            run = _json_file(snapshot.REVIEW / c["evals_file"])
            rows = {k[len(c["evals_prefix"]):]: v for k, v in (run.get("results") or {}).items()
                    if k.startswith(c["evals_prefix"])}
            got = [re.match(r"^(\d+)/(\d+)$", str(v)) for v in rows.values()]
            if not rows or not all(got):
                tiles.append(_tile(name, "idle", empty))
                continue
            v, m = sum(int(g.group(1)) for g in got), sum(int(g.group(2)) for g in got)
            done = _dt(run.get("finished"))
            tiles.append(_tile(name, "", w["evals"].format(v=v, m=m),
                               w["eval_join"].join(w["eval_row"].format(name=k, result=r) for k, r in rows.items()),
                               w["evals_last"].format(time=stamp(done)) if done else ""))
        elif kind == "digest":
            last = _dt(_json_file(context.VAULT / conf.section("digest")["state_file"]).get("last"))
            tiles.append(_tile(name, "", w["digest_last"].format(time=stamp(last))) if last
                         else _tile(name, "idle", empty))
    return f'<div class="local">{"".join(tiles)}</div>' if tiles else _none(x["words"])


def _token_sum(tokens, keys) -> int:
    return sum(int(tokens.get(k) or 0) for k in keys) if isinstance(tokens, dict) else 0


def _tokens(x: dict) -> str:
    c, w, now = _b()["tokens"], x["words"], x["now"]
    # day x agent totals: Orchestra's runs plus the Claude Code and Codex logs, via the ledger
    got = tokens.update(x["state"], now)
    days, notes = got["days"], got.get("notes") or []
    runs = [(dt.date.fromisoformat(d), agent, t) for d, agents in days.items() for agent, t in agents.items()]
    if not runs:
        return _none(w)
    week_from = now.date() - dt.timedelta(days=c["week_days"] - 1)
    first_any = min(d for d, _, _ in runs)
    all_from = dt.date.fromisoformat(c["all_from"]) if c.get("all_from") else first_any
    inside = {"today": lambda d: d == now.date(), "week": lambda d: d >= week_from,
              "month": lambda d: (d.year, d.month) == (now.year, now.month), "all": lambda d: d >= all_from}
    first = min((d for d, _, _ in runs if d >= all_from), default=first_any)
    since = dt.datetime.combine(all_from, dt.time()).strftime(c["since_format"])
    first_s = dt.datetime.combine(first, dt.time()).strftime(c["since_format"])
    cells = []
    for p in c["periods"]:
        rows = [t for d, _, t in runs if inside[p["key"]](d)]
        total = sum(_token_sum(t, c["all_keys"]) for t in rows)
        fresh = sum(_token_sum(t, c["fresh_keys"]) for t in rows)
        label = p["label"].format(fresh=_fmt_n(fresh, c), days=c["week_days"], since=since, first=first_s)
        cells.append(f'<div><div class="big mid">{e(_fmt_n(total, c) if rows else w["dash"])}</div>'
                     f'<div class="why">{e(label)}</div></div>')
    per = {}
    for d, agent, t in runs:
        if inside["all"](d):
            per[agent] = per.get(agent, 0) + _token_sum(t, c["all_keys"])
    lanes = c["lane_join"].join(
        (c["lane"].format(label=a["label"], tokens=_fmt_n(per[a["lane"]], c)) if a["lane"] in per
         else c["lane_unknown"].format(label=a["label"])) for a in x["agents"])
    return (f'<div class="cells">{"".join(cells)}</div>'
            f'<div class="why note">{e(c["lane_join"].join([lanes, c["note"], *notes]))}</div>')


def _credits(x: dict) -> str:
    c, tc, w, now = _b()["credits"], _b()["tokens"], x["words"], x["now"]
    labels = {a["lane"]: a["label"] for a in x["agents"]}
    runs = sorted(((slug, h, end) for slug, h, end in _runs(x["state"]) if end.date() == now.date()),
                  key=lambda r: r[2], reverse=True)[:c["max"]]
    if not runs:
        return idle_line(x)
    items = []
    for slug, h, _ in runs:
        spent = str(h.get("spent") or "")
        f = {"label": labels.get(h.get("lane"), h.get("lane") or ""),
             "spent": spent if any(ch.isdigit() for ch in spent) else c["spent_unknown"],
             "tokens": _fmt_n(_token_sum(h.get("tokens"), tc["all_keys"]), tc)}
        row = (c["row"] if isinstance(h.get("tokens"), dict) else c["row_no_tokens"]).format(**f)
        items.append(f'<li data-task="{e(slug)}"><span class="t">{e(x["titles"].get(slug, slug))}</span>'
                     f'<span class="why">{e(row)}</span></li>')
    return f'<ul>{"".join(items)}</ul>'


def _limits(x: dict) -> str:
    try:
        allow = allowance_rows(x)
    except Exception as exc:  # noqa: BLE001 -- the lanes' own rows still show
        a = allowance_cfg()
        allow = f'<div class="none cant">{e(a["words"]["cant"].format(why=type(exc).__name__))}</div>'
    if not x["agents"]:
        return allow or _none(x["words"])
    return _lane_limits(x) + allow


def allowance_cfg() -> dict:
    """ "live" -> "board" -> "allowance" over the defaults file's "live" -> "board" -> "allowance", dict by
    dict, so a config copy older than the allowance rows still serves (they are then off)."""
    return conf.layered(("live", "board", "allowance"), ("live", "board", "allowance"))


def _span(secs: float, w: dict) -> str:
    """A length of time in words (allowance words.dur_*): minutes, hours and minutes, days and hours."""
    m = max(0, int(secs // 60))
    if m < 60:
        return w["dur_m"].format(m=m)
    if m < 1440:
        return w["dur_h"].format(h=m // 60, m=m % 60)
    return w["dur_d"].format(d=m // 1440, h=(m % 1440) // 60)


def _allow_text(f: dict, now: dt.datetime, a: dict) -> tuple[str, str]:
    """(text, state class key) of one allowance window from usage_ledger.forecast()."""
    w = a["words"]
    f = dict(f, left=round(f["left"]))
    base = w["left"].format(left=f["left"], reset=_until(f["reset"], now),
                            **{"in": _span((f["reset"] - now).total_seconds(), w)})
    st = f["state"]
    if st == "reset":
        return w["reset"].format(time=_until(f["reset"], now)), "ok"
    if st == "stale":
        return w["stale"].format(left=f["left"], ago=_span((now - f["at"]).total_seconds(), w),
                                 reset=_until(f["reset"], now)), "warn"
    if st == "out":
        return w["out"].format(reset=_until(f["reset"], now),
                               **{"in": _span((f["reset"] - now).total_seconds(), w)}), "bad"
    if st == "runs_out":
        tail = w["runs_out"].format(time=_until(f["out_at"], now), **{"in": _span((f["out_at"] - now).total_seconds(), w)})
        return w["join"].join([base, tail]), "warn"
    return w["join"].join([base, w[st]]), "ok"


def allowance_rows(x: dict) -> str:
    """The Limits card's allowance rows (Codex review, 23 Nov 2026): per configured group (one
    provider allowance, the lanes and loops that draw on it) one row per window the provider
    reports in its session logs (usage_ledger quota: % left, the reset and how long until it,
    when it would run out at the recent rate), else one row saying the remaining allowance is
    unknown and why; under it, who shares it and what the lanes' and loops' own reset records
    say (a lane limited until, a loop asleep until the reset). "" when off or no group."""
    a = allowance_cfg()
    if not a.get("on") or not a.get("groups"):
        return ""
    from . import loop  # atrium/loop.py imports this module
    w, now, cls = a["words"], x["now"], a["classes"]
    quota = tokens.update(x["state"], now).get("quota") or {}
    reporting = {s.get("agent") for s in _b()["tokens"]["sources"] if isinstance(s.get("quota"), dict)}
    agents = {ag["lane"]: ag for ag in x.get("agents") or []}
    ob = loop.observed(x)
    lc = ob.cfg
    loops = {p.get("key"): p for p in lc.get("projects") or [] if isinstance(p, dict)}
    out = []
    for g in a["groups"]:
        colour = g.get("colour") or next((agents[ln]["colour"] for ln in g.get("lanes") or [] if ln in agents),
                                         a["colour"])
        users, records = [], []
        for lane in g.get("lanes") or []:
            ag = agents.get(lane)
            if not ag:
                continue
            users.append(w["user_lane"].format(label=ag["label"]))
            until = _dt(ag.get("until"))
            # a limit read off the allowance itself is the rows above, not a record of the lane's
            if until and until > now and ag.get("limit_source") != "allowance":
                records.append((until, w["lane_limited"].format(who=ag["label"], time=_until(until, now))))
            plan = ((x.get("usage") or {}).get(lane) or {}).get("allowance_left_pct")
            if isinstance(plan, (int, float)) and not isinstance(plan, bool):
                records.append((None, w["lane_plan"].format(who=ag["label"], left=round(plan))))
        for key in g.get("loops") or []:
            p = loops.get(key)
            if not p:
                continue
            who = p.get("name") or key
            users.append(w["user_loop"].format(name=who))
            try:
                st = ob.of(p)
            except Exception:  # noqa: BLE001 -- the Loop card says why; here it adds no record
                continue
            if st["state"] in a["sleep_states"] and st.get("until") and st["until"] > now:
                records.append((st["until"], w["loop_sleeping"].format(who=who, time=_until(st["until"], now))))
            elif st["state"] in a["limit_states"]:
                records.append((None, w["loop_limit"].format(who=who)))
        windows = _windows(quota, g, now, a)
        for f in windows:
            name = _window_name(f, a)
            text, k = _allow_text(f, now, a)
            out.append(_allow_row(w["row_name"].format(label=g["label"], window=name), colour, f["left"], text, cls[k]))
        if not windows:
            held = min((u for u, _ in records if u), default=None)
            if held:
                text, k = w["unknown_held"].format(time=_until(held, now)), "bad"
            else:
                text, k = w["unknown"].format(why=w["no_samples" if g["agent"] in reporting else "no_quota"]), "ok"
            out.append(_allow_row(g["label"], colour, 0, text, cls[k]))
        note = ([w["shared"].format(users=w["users_join"].join(users))] if len(users) > 1 else []) + [t for _, t in records]
        if note:
            out.append(f'<div class="why note">{e(w["join"].join(note))}</div>')
    if not out:
        return ""
    return f'<div class="why allow">{e(w["heading"])}</div>' + "".join(out)


def _windows(quota: dict, g: dict, now: dt.datetime, a: dict) -> list[dict]:
    """The forecasts of one allowance group's windows (usage_ledger), shortest window first."""
    mine = [v for v in quota.values() if isinstance(v, dict) and v.get("agent") == g.get("agent") and v.get("samples")]
    return sorted((f for f in (tokens.forecast(v, now, a) for v in mine) if f), key=lambda f: f["minutes"])


def _window_name(f: dict, a: dict) -> str:
    return a["window_names"].get(str(f["minutes"])) or a["window_other"].format(h=round(f["minutes"] / 60))


def allowance_limits(state: dict, now: dt.datetime) -> dict:
    """lane -> {until, since, left, window} for each lane of an allowance group (config live.board.
    allowance) whose provider reports a window at or below limit_left_pct % left that has not reset
    yet (25 Nov 2026: Codex at 1% of its 5 h window showed "not limited" and "Free"). Held until
    the latest such window resets; since = that window's start. A window last seen long ago
    (stale) still counts: use only rises within a window. No samples (unknown): no limit here."""
    a = allowance_cfg()
    th = a.get("limit_left_pct")
    if not a.get("on") or not a.get("groups") or not isinstance(th, (int, float)) or isinstance(th, bool):
        return {}
    quota = tokens.update(state, now).get("quota") or {}
    out = {}
    for g in a["groups"]:
        hits = [f for f in _windows(quota, g, now, a) if f["state"] != "reset" and f["reset"] > now and f["left"] <= th]
        if not hits:
            continue
        f = max(hits, key=lambda f: f["reset"])
        hit = {"until": f["reset"], "since": f["reset"] - dt.timedelta(minutes=f["minutes"]),
               "left": round(f["left"]), "window": _window_name(f, a)}
        for lane in g.get("lanes") or []:
            if lane not in out or out[lane]["until"] < hit["until"]:
                out[lane] = hit
    return out


def allowance_note(hit: dict) -> str:
    """What an allowance_limits() hit says beside its reset (allowance words.lane_out)."""
    return allowance_cfg()["words"]["lane_out"].format(left=hit["left"], window=hit["window"])


def _allow_row(name: str, colour: str, left: float, text: str, cls: str) -> str:
    return (f'<div class="reset" style="--c:{e(colour)}"><b>{e(name)}</b>'
            f'<div class="bar"><i style="width:{round(max(0, min(100, left)))}%"></i></div>'
            f'<span class="{e(cls)}">{e(text)}</span></div>')


def _lane_limits(x: dict) -> str:
    c, w, now = _b()["limits"], x["words"], x["now"]
    lanes = x["state"].get("lanes") if isinstance(x["state"].get("lanes"), dict) else {}
    ran: dict = {}  # lane -> when its newest run ended
    for _, h, end in _runs(x["state"]):
        ran[h.get("lane")] = max(end, ran.get(h.get("lane"), end))
    rows = []
    for a in x["agents"]:
        rec = lanes.get(a["lane"]) if isinstance(lanes.get(a["lane"]), dict) else {}
        own = _dt(rec.get("limited_until"))
        # the lane's own limit (live._collect: the runner's record, a provider's limit message or
        # the allowance), the one its card and the verdict show; else the runner's past record
        until = _dt(a.get("until")) or own
        since = _dt(a.get("since")) or (_dt(rec.get("since")) if until == own else None)
        if until and until > now:
            span = (until - since).total_seconds() if since and since < until else 0
            pct = round(min(100, max(0, 100 * (now - since).total_seconds() / span))) if span else 0
            days = (until.date() - now.date()).days
            text = (w["limit_far"].format(time=_until(until, now), days=days) if days >= c["far_days"]
                    else w["limit_until"].format(time=_until(until, now)))
            if a.get("limit_note"):
                text = w["join"].join([text, a["limit_note"]])
            cls = "cd bad"
        elif a.get("quota"):
            pct, text, cls = 0, a["quota"], "cd bad"
        elif (until and (now - until).days < c["passed_days"]
              and not (a["lane"] in ran and ran[a["lane"]] > until)):
            # the reset has passed but the lane has not run since: free on paper, not yet tried
            pct, text, cls = 100, w["limit_passed"].format(time=_until(until, now)), "cd sub"
        else:
            pct, text, cls = 0, w["limit_none"], "cd sub"
        rows.append(f'<div class="reset" style="--c:{e(a["colour"])}"><b>{e(a["label"])}</b>'
                    f'<div class="bar"><i style="width:{pct}%"></i></div><span class="{cls}">{e(text)}</span></div>')
    return "".join(rows)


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


def today_cfg() -> dict:
    """ "live" -> "board" -> "today" over atrium/config_defaults.json "live" -> "board" -> "today", dict by
    dict, so a config copy older than the combined Today card still serves."""
    return conf.layered(("live", "board", "today"), ("live", "board", "today"))


def day_start(now: dt.datetime, c: dict) -> dt.datetime:
    """When "today" began: day_start_hour (local time) today, or yesterday's while it is not yet."""
    start = dt.datetime.combine(now.date(), dt.time(int(c["day_start_hour"])))
    return start if now >= start else start - dt.timedelta(days=1)


def _orchestra_today(x: dict, c: dict, since: dt.datetime) -> list[dict]:
    """Orchestra's runs that ended since `since` (state.json's history) and the ones running now
    (the timeline's open rows), each a Today row."""
    w, oc = c["words"], c["orchestra"]
    tl = conf.section("live")["timeline"]
    titles = x.get("titles") or {}
    rows = []
    for slug, h, end in _runs(x.get("state") or {}):
        if end < since:
            continue
        result = h.get("result") or ""
        rows.append({"status": oc["results"].get(result, oc["result_default"]), "source": w["orchestra"],
                     "at": end - dt.timedelta(seconds=h.get("seconds") or 0), "title": titles.get(slug, slug),
                     "what": result or w["no_result"], "cls": tl["classes"].get(result, tl["default_class"]),
                     "task": slug, "href": "", "key": ("run", slug, end)})
    midnight = dt.datetime.combine(x["now"].date(), dt.time())
    for r in x.get("timeline") or []:
        if r.get("end") is None:  # a run going now; its start is hours since midnight (negative: before it)
            rows.append({"status": "running", "source": w["orchestra"], "at": midnight + dt.timedelta(hours=r["start"]),
                         "title": r.get("task") or r.get("id", ""), "what": w["running"], "cls": c["class"]["running"],
                         "task": r.get("id") or "", "href": "", "key": ("run", r.get("id"), None)})
    return rows


def _loop_today(p: dict, lc: dict, c: dict, now: dt.datetime, since: dt.datetime, st=None) -> list[dict]:
    """One loop's sessions today as Today rows: the sessions on one item (retries, a model
    fallback) are one row, its status the last one's. A session's status: its end line's result
    (loop.results), what cut it short (loop.cut), or, for the log's last session, the loop's
    verified state: running only while its process is confirmed (loop.status). st: its status as
    this build observed it (loop.Observations.of), else read now."""
    from . import loop
    w, cl = c["words"], c["loop"]
    st = loop.status(p, lc, now) if st is None else st
    source = w["loop_source"].format(name=p.get("name", ""))
    href = "#" + lc["anchor"].format(key=p["key"]) if lc.get("anchor") else ""
    rows: dict[str, dict] = {}
    for s in loop.sessions(st["events"], lc):
        if s["end"] is None:  # the log's last line: what the loop is doing now says how it went
            on = st["state"] in lc["on_item_states"] and st["event"] == lc["session_event"]
            states = lc["words"]["state"]
            if on and st["proc"] == loop.ALIVE:
                status, what = "running", w["running"]
            elif on:  # the log says a session, but its process could not be checked: not claimed as running
                status, what = cl["state_default"], states.get(lc["unknown_state"], lc["unknown_state"])
            else:
                status = cl["state_status"].get(st["state"], cl["state_default"])
                what = states.get(st["state"], st["state"]).format(time="", min=st.get("quiet_min", 0))
            if status != "running" and s["at"] < since:
                continue
        else:
            if s["end_at"] < since:
                continue
            if s["end"] == cl["end_event"]:
                result = s["next"].get("result") or ""
                status = cl["results"].get(result, cl["result_default"])
                what = w["result"].get(result, w["result_other"]).format(result=result)
            else:
                status = cl["cut"].get(s["end"], cl["cut_default"])
                what = w["cut"].get(s["end"], w["cut_other"]).format(model=s["next"].get("model") or "", event=s["end"])
        item = s["item"]
        row = rows.get(item)
        if row is None:
            rows[item] = {"status": status, "source": source, "at": s["at"], "title": loop._title(item, lc) or w["no_item"],
                          "what": what, "cls": c["class"].get(status, ""), "task": "", "href": href,
                          "key": ("loop", loop.repo_key(p), item), "n": 1}
        else:  # the same item again: one row, how the newest try went
            row.update(status=status, what=what, cls=c["class"].get(status, ""), n=row["n"] + 1)
    for row in rows.values():
        if row["n"] > 1:
            row["what"] += w["tries"].format(n=row["n"])
    return list(rows.values())


def _due_today(x: dict, c: dict) -> list[dict]:
    """The Do next card's own suggestions (as it shows them now) that carry a due date within
    due_days; the ones without a date are not today's and are left to that card."""
    w, now = c["words"], x["now"]
    rows = []
    for it in (x.get("do_next") or {}).get("items") or []:
        due = it.get("due")
        if not hasattr(due, "toordinal"):  # no deadline found in it (a date or datetime otherwise)
            continue
        due = due.date() if hasattr(due, "date") else due
        days = (due - now.date()).days
        if days > c["due_days"]:
            continue
        what = w["due_today"] if days <= 0 else w["due_in"].format(days=days, date=due.strftime(c["due_format"]))
        rows.append({"status": "due", "source": w["do_next"], "at": dt.datetime.combine(due, dt.time()), "due": due,
                     "title": it.get("title", ""), "what": what, "cls": c["class"]["due"], "task": "",
                     "href": it.get("link") or "", "key": ("due", it.get("id")), "sg": it.get("id") or ""})
    return rows


def today_rows(x: dict, c: dict | None = None) -> tuple[list[dict], list[str], bool]:
    """(rows, problems, orchestra_ran): everything today from the sources the page already reads,
    in c's sources order: Orchestra's runs, each configured loop's sessions, the Do next card's
    dated suggestions. Each row: {status (running / done / failed / due / unknown), source, at,
    title, what, cls, task (its drawer), href (its card or file)}; one per key (a run, a loop repo's
    item, a suggestion); sorted by c's order, newest first within one (due: soonest first).
    problems: one line per source that could not be read. orchestra_ran: any Orchestra row."""
    c = c or today_cfg()
    w, now = c["words"], x["now"]
    since = day_start(now, c)
    rows, problems, ran = [], [], False
    for src in c["sources"]:
        try:
            if src == "orchestra":
                got = _orchestra_today(x, c, since)
                ran = bool(got)
                rows += got
            elif src == "loop":
                from . import loop
                ob = loop.observed(x)
                lc = ob.cfg
                repos = set()
                for p in lc.get("projects") or []:
                    name = p.get("name", "") if isinstance(p, dict) else ""
                    try:
                        key = loop.repo_key(p)
                        if key in repos:  # two entries naming one repo: its sessions once
                            continue
                        repos.add(key)
                        rows += _loop_today(p, lc, c, now, since, ob.of(p))
                    except Exception as exc:  # noqa: BLE001 -- one loop that cannot be read is its own line
                        problems.append(w["cant_source"].format(name=w["loop_source"].format(name=name), why=type(exc).__name__))
            elif src == "do_next":
                rows += _due_today(x, c)
        except Exception as exc:  # noqa: BLE001 -- one source's failure is a line, the others still show
            problems.append(w["cant_source"].format(name=w.get(src, src), why=type(exc).__name__))
    seen, out = set(), []
    for r in rows:
        if r["key"] not in seen:
            seen.add(r["key"])
            out.append(r)
    order = c["order"]
    out.sort(key=lambda r: r["at"], reverse=True)
    out.sort(key=lambda r: r["at"] if r["status"] == "due" else dt.datetime.min)  # due: soonest first
    out.sort(key=lambda r: order.index(r["status"]) if r["status"] in order else len(order))
    return out, problems, ran


def _today(x: dict) -> str:
    """The Today card: what ran, is running, failed or is due today, from every source the page
    reads (today_rows); counts by status on top. When Orchestra has nothing today its reason (the
    idle line: paused, game mode, battery...) is said under its own heading, not as the whole day."""
    c = today_cfg()
    w, now = c["words"], x["now"]
    rows, problems, ran = today_rows(x, c)
    if not rows:
        return _note(problems) + idle_line(x)
    n: dict[str, int] = {}
    for r in rows:
        n[r["status"]] = n.get(r["status"], 0) + 1
    order = c["order"]
    sub = w["count_join"].join(w["count"].get(k, "{n}").format(n=n[k])
                               for k in sorted(n, key=lambda k: order.index(k) if k in order else len(order)))
    items = []
    for r in rows[:c["max"]]:
        if r.get("due"):
            at = r["due"].strftime(c["due_format"])
        else:
            at = r["at"].strftime(c["time_format"])
        what = r["what"]
        if not r.get("due") and r["at"].date() != now.date():  # began before midnight
            what += w["earlier"].format(day=r["at"].strftime(c["day_format"]))
        title = _cut(r["title"], c["title_chars"])
        attrs = (f' data-today="{e(r["status"])}"' + (f' data-task="{e(r["task"])}"' if r["task"] else "")
                 + (f' data-sg="{e(r["sg"])}"' if r.get("sg") else ""))  # whose deadline: for the focus view
        name = (f'<a class="t" href="{e(r["href"])}">{e(title)}</a>' if r["href"] and not r["task"]
                else f'<span class="t">{e(title)}</span>')
        items.append(f'<li{attrs}><b>{e(at)}</b>{name}'
                     f'<span class="why {e(r["cls"])}">{e(w["row"].format(source=r["source"], what=what))}</span></li>')
    more = len(rows) - c["max"]
    if more > 0:
        items.append(f'<li class="more"><span class="why">{e(w["more"].format(n=more))}</span></li>')
    out = f'<div class="why">{e(sub)}</div>' + _note(problems) + f'<ul>{"".join(items)}</ul>'
    if not ran and "orchestra" in c["sources"]:  # Orchestra did nothing today; the loops or Do next did
        out += f'<div class="mh">{e(w["orchestra"])}</div>' + idle_line(x)
    return out


def _projects(x: dict) -> str:
    c = _b()["projects"]
    lead = re.compile(c["lead_pattern"])
    skip = tuple(s.upper() for s in c["skip"])
    rows = []
    for t in _hot_bullets(c["note"], c["section"]):
        if not t or t.upper().startswith(skip) or snapshot.done_line(t):  # struck through = finished
            continue
        m = lead.match(t)
        who, text = (m.group("who") or "", m.group("text")) if m else ("", t)
        try:
            day = dt.date.fromisoformat(m.group("date")) if m and m.group("date") else None
        except ValueError:
            day = None
        rows.append((day, who, text))
    if c.get("newest_first"):  # dated lines newest first, undated after them, each in the note's order
        rows.sort(key=lambda r: (r[0] is None, -r[0].toordinal() if r[0] else 0))
    items = [f'<li><b>{e(who)}</b><span>{e(_cut(text, c["item_chars"]))}</span>'
             + (f'<span class="why">{e(day.strftime(c["date_format"]))}</span>' if day and c.get("date_format") else "")
             + '</li>' for day, who, text in rows[:c["max"]]]
    return f'<ul>{"".join(items)}</ul>' if items else _none(x["words"])


# -- projects: one row per roadmap (config "roadmaps") -------------------------------
# the blocks laid key by key (conf.overlay); the working-tree summary's own blocks too
ROADMAPS_KEYS = ("words", "git", "parse", "work", "work.words", "work.class", "work.codes")


def roadmaps_cfg() -> dict:
    """ "live" -> "board" -> "roadmaps": config.json's keys laid over atrium/config_defaults.json
    (ROADMAPS_KEYS key by key), so a config copy older than the card still serves."""
    return conf.layered(("live", "board", "roadmaps"), ("live", "board", "roadmaps"), ROADMAPS_KEYS)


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
    much blank space', 25 Nov 2026) and how the stat tiles that say nothing collapse. config.json's
    block laid over atrium/config_defaults.json "live" -> "board" -> "layout" dict by dict."""
    return conf.layered(("live", "board", "layout"), ("live", "board", "layout"))


FOCUS_PAGE_KEYS = ("storage_key", "override", "cards", "rows", "keep", "pick", "pick_card", "pick_fallback",
                   "due", "due_card", "due_attr", "due_fallback", "folds", "words")


def focus_cfg() -> dict:
    """ "live" -> "board" -> "focus": the study focus view (ROADMAP 'Add a study focus view', Codex
    23 Nov 2026). config.json's keys laid over atrium/config_defaults.json "live" -> "board" -> "focus"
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


def project_files() -> list[Path]:
    """What live.fingerprint() watches for the Projects card: each roadmap, and each repo's head
    file (it changes with every commit). Stat only, by the caller."""
    c = roadmaps_cfg()
    out = []
    wk = c.get("work") or {}
    for p in c.get("projects") or []:
        if p.get("roadmap"):
            out.append(_path(p["roadmap"]))
        if p.get("repo"):
            out.append(_path(p["repo"]) / c["git"]["head_file"])
            if wk.get("on"):  # staging or a commit moves the index: the work line redraws at once
                out += [_path(p["repo"]) / f for f in wk.get("watch") or []]
    return out


def _git_commit(repo: Path, g: dict) -> dict | None:
    """{when, subject} of the repo's newest commit, or None (no repo, no commit, no git)."""
    # no inherited GIT_* (a lane's GIT_DIR would point the call at another repo), as in cursors.py
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(g.get("env") or {})
    try:
        r = subprocess.run([a.format(repo=repo) for a in g["argv"]], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=g["timeout_s"], env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    stamp, sep, subject = (r.stdout.splitlines() or [""])[0].partition(g["sep"])
    if r.returncode != 0 or not sep:
        return None
    try:
        when = dt.datetime.fromtimestamp(int(stamp))
    except (ValueError, OverflowError, OSError):
        return None
    return {"when": when, "subject": subject.strip()}


def last_commit(repo: Path) -> dict | None:
    """_git_commit(repo), asked again only when the repo's head file changed or cache_s passed."""
    g = roadmaps_cfg()["git"]
    try:
        st = (repo / g["head_file"]).stat()
        mark = (st.st_mtime_ns, st.st_size)
    except OSError:
        mark = None
    mine, key = f"commit:{repo}:", f"commit:{repo}:{mark}"
    for k in [k for k in _cache if k.startswith(mine) and k != key]:
        _cache.pop(k, None)  # the head moved: the older answer is never asked for again
    return _cached(key, g["cache_s"], lambda: _git_commit(repo, g))


# -- work awaiting review: the repo's working tree (ROADMAP 'Show work awaiting review', Codex 23 Nov) --
def parse_status(out: str) -> dict:
    """`git status --porcelain=v2 --branch -z` read: {oid, branch (None = detached), upstream (None =
    none set), ahead, behind (None = not known: no upstream, or one git cannot find), files: [{path,
    staged, unstaged (a status letter or ''), kind: change / untracked / conflict}]}."""
    got = {"oid": None, "branch": None, "upstream": None, "ahead": None, "behind": None, "files": []}
    fields = out.split("\0")
    i = 0
    while i < len(fields):
        f = fields[i]
        i += 1
        if not f:
            continue
        if f.startswith("# "):
            key, _, val = f[2:].partition(" ")
            if key == "branch.oid":
                got["oid"] = None if val == "(initial)" else val
            elif key == "branch.head":
                got["branch"] = None if val == "(detached)" else val
            elif key == "branch.upstream":
                got["upstream"] = val
            elif key == "branch.ab":
                a, _, b = val.partition(" ")
                try:
                    got["ahead"], got["behind"] = int(a.lstrip("+")), abs(int(b))
                except ValueError:
                    pass
            continue
        tag = f[:1]
        if tag == "?":
            got["files"].append({"path": f[2:], "staged": "", "unstaged": "", "kind": "untracked"})
        elif tag in ("1", "2", "u"):
            # 1: 8 fields then the path; 2: 9 then the path and (next NUL field) where it came from; u: 10
            parts = f.split(" ", {"1": 8, "2": 9, "u": 10}[tag])
            if len(parts) < 2:
                continue
            xy = parts[1] + ".."
            path = parts[-1]
            if tag == "2" and i < len(fields):
                i += 1  # the original path of a rename / copy
            x, y = ("" if xy[0] == "." else xy[0]), ("" if xy[1] == "." else xy[1])
            got["files"].append({"path": path, "staged": x, "unstaged": y,
                                 "kind": "conflict" if tag == "u" else "change"})
    return got


def _git_status(repo: Path, paths: list, g: dict, wk: dict) -> dict:
    """parse_status of the repo (only under paths when given), or {error, why}. Read-only: git's
    optional locks off (no index refresh, no write), no inherited GIT_*, never waits past timeout_s."""
    if not repo.is_dir():
        return {"error": True, "why": wk["words"]["why_missing"]}
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(g.get("env") or {})
    env.update(wk.get("env") or {})
    argv = [a.format(repo=repo) for a in wk["argv"]] + ([wk["paths_sep"], *map(str, paths)] if paths else [])
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=wk["timeout_s"], env=env)
    except subprocess.TimeoutExpired:
        return {"error": True, "why": wk["words"]["why_timeout"].format(s=wk["timeout_s"])}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": True, "why": wk["words"]["why_no_git"].format(why=type(exc).__name__)}
    if r.returncode != 0:
        line = next((l.strip() for l in (r.stderr or "").splitlines() if l.strip()), "")
        return {"error": True, "why": wk["words"]["why_git"].format(rc=r.returncode, said=_cut(line, wk["said_chars"]))}
    return parse_status(r.stdout)


def work_status(repo: Path, paths: list | None = None) -> dict:
    """_git_status(repo), cached: asked again when a watched file (the index, the head) changed and
    min_s has passed, or after cache_s (an edit to a file moves nothing git keeps, so only the clock
    sees it). One repo's slow or broken git is its own answer, never another project's."""
    c = roadmaps_cfg()
    g, wk = c["git"], c["work"]
    marks = []
    for f in [g["head_file"], *(wk.get("watch") or [])]:
        try:
            st = (repo / f).stat()
            marks.append((st.st_mtime_ns, st.st_size))
        except OSError:
            marks.append(None)
    key = f"work:{repo}:{list(paths or [])}"
    hit = _cache.get(key)
    age = time.monotonic() - hit[0] if hit else None
    if hit and age < wk["min_s"] and hit[1][0] != marks:
        # moved too soon after the last read: the old answer now, and a read owed at hit + min_s.
        # The Hub has already taken the new fingerprint, so without this nothing asks again until
        # its refresh_s (Codex review 3, 25 Nov 2026); work_due() tells it when.
        _work_due[key] = hit[0] + wk["min_s"]
        return hit[1][1]
    if hit and (age < wk["min_s"] or (hit[1][0] == marks and age < wk["cache_s"])):
        return hit[1][1]
    value = _git_status(repo, list(paths or []), g, wk)
    _cache[key] = (time.monotonic(), (marks, value))
    _work_due.pop(key, None)
    return value


_work_due: dict[str, float] = {}  # work_status key -> the monotonic time its deferred read is owed


def work_due() -> float | None:
    """The earliest monotonic time a working-tree read deferred by min_s is owed (None: none is)."""
    return min(_work_due.values(), default=None)


def work_settle(now: float) -> None:
    """Forget the deferred reads owed by now: the caller is about to build, which reads each of
    them again (past min_s), or, for a project no longer shown, never will, so it must not stay
    owed and rebuild the board on every poll."""
    for k in [k for k, t in _work_due.items() if t <= now]:
        _work_due.pop(k, None)


def work_line(p: dict, c: dict) -> tuple[str, str]:
    """(the row's working-tree line, the opened row's changed-file block) for a project with a repo."""
    wk = c["work"]
    w, cls = wk["words"], wk["class"]
    paths = p.get("work_paths") or []
    st = work_status(_path(p["repo"]), paths)
    if st.get("error"):
        return _project_line(w["label"], w["unavailable"].format(repo=p["repo"]), st["why"], cls["unavailable"]), ""
    files = st["files"]
    n = {"staged": sum(1 for f in files if f["staged"] and f["kind"] == "change"),
         "unstaged": sum(1 for f in files if f["unstaged"] and f["kind"] == "change"),
         "untracked": sum(1 for f in files if f["kind"] == "untracked"),
         "conflicted": sum(1 for f in files if f["kind"] == "conflict")}
    if st["branch"] is None:
        where = w["detached"].format(oid=(st["oid"] or "")[:wk["oid_chars"]])
    elif st["oid"] is None:
        where = w["initial"].format(branch=st["branch"])
    else:
        where = w["branch"].format(branch=st["branch"])
    counts = [w[k].format(n=v) for k, v in n.items() if v]
    said = [where, *(counts or [w["clean"]])]
    if paths:
        said.append(w["scope"].format(paths=w["scope_join"].join(map(str, paths))))
    if st["branch"] is None:
        up, up_cls = w["no_upstream_detached"], cls["no_upstream"]
    elif not st["upstream"]:
        up, up_cls = w["no_upstream"], cls["no_upstream"]
    elif st["ahead"] is None:
        up, up_cls = w["upstream_gone"].format(upstream=st["upstream"]), cls["upstream_gone"]
    elif st["ahead"] and st["behind"]:
        up, up_cls = w["diverged"].format(ahead=st["ahead"], behind=st["behind"], upstream=st["upstream"]), cls["diverged"]
    elif st["ahead"]:
        up, up_cls = w["ahead"].format(n=st["ahead"], upstream=st["upstream"]), cls["ahead"]
    elif st["behind"]:
        up, up_cls = w["behind"].format(n=st["behind"], upstream=st["upstream"]), cls["behind"]
    else:
        up, up_cls = w["even"].format(upstream=st["upstream"]), cls["even"]
    if not files:
        return _project_line(w["label"], w["join"].join(said), up, up_cls or cls["clean"]), ""
    line = _project_line(w["label"], w["join"].join(said), up, up_cls or cls["dirty"])
    codes = wk["codes"]

    def state(f: dict) -> str:
        if f["kind"] == "untracked":
            return w["file_untracked"]
        if f["kind"] == "conflict":
            return w["file_conflict"]
        sides = [w[word].format(what=codes.get(f[side], f[side]))
                 for side, word in (("staged", "file_staged"), ("unstaged", "file_unstaged")) if f[side]]
        return w["file_join"].join(sides)

    listed = files[:wk["max_files"]]
    body = ("".join(f'<div class="lg"><span class="t">{e(state(f))}</span>'
                    f'<span class="x">{e(_cut(f["path"], wk["path_chars"]))}</span></div>' for f in listed)
            + (f'<div class="none">{e(c["words"]["more"].format(n=len(files) - len(listed)))}</div>'
               if len(files) > len(listed) else ""))
    head = w["list_head"].format(n=len(files))
    if "changes" in (folds("lists") or []):
        return line, fold(f'roadmap:{p.get("key") or p["name"]}:changes', head, body)
    return line, f'<div class="mh">{e(head)}</div>' + body


def _project_line(key: str, text: str, why: str = "", cls: str = "") -> str:
    return (f'<div class="pl"><span class="k">{e(key)}</span><span class="x">{e(text)}</span>'
            + (f'<span class="why {e(cls)}">{e(why)}</span>' if why else "") + '</div>')


def project_row(p: dict, c: dict, x: dict) -> str:
    """One project: its name, a bar (done of total), what is being built now, the last commit; and,
    hidden until the row is clicked (app.js, by data-open), its up next / blocked / done lists."""
    w = c["words"]
    read = read_roadmap({**c["parse"], **p, "path": p["roadmap"]})
    items = read["items"]
    style = f' style="--c:{e(_colour(p.get("colour") or c["colour"], x))}"'
    name = f'<b class="pn">{e(p["name"])}</b>'
    commit = ""
    if p.get("repo"):
        got = last_commit(_path(p["repo"]))
        commit = (_project_line(w["commit"], _cut(got["subject"], c["commit_chars"]),
                                _when(got["when"], x["now"], c["time_today"], c["time_other"])) if got
                  else _project_line(w["commit"], w["no_commit"].format(repo=p["repo"])))
    work, changes = "", ""
    if p.get("repo") and (c.get("work") or {}).get("on"):
        try:
            work, changes = work_line(p, c)
        except Exception as exc:  # noqa: BLE001 -- a broken work block costs its line, not the row
            work = _project_line(c["work"]["words"]["label"], w.get("cant_work", "{why}").format(why=type(exc).__name__),
                                 "", "bad")
    commit += work
    if not items:  # no file, an unreadable one or no checklist line: said, with the path as the config has it
        opens = f' data-open="{e("roadmap:" + str(p.get("key") or p["name"]))}"' if changes else ""
        return (f'<div class="proj"{opens}{style}><div class="ph">{name}</div>'
                f'<div class="none cant">{e(roadmap_problem(read, p["roadmap"]))}</div>{commit}'
                + (f'<div class="more"><div>{changes}</div></div>' if changes else "") + '</div>')
    by: dict[str, list] = {}
    for r in items:
        by.setdefault(r["status"], []).append(r)
    done, total, blocked = len(by.get("done", [])), len(items), len(by.get("blocked", []))
    pct = round(100 * done / total)
    flag = w["blocked"].format(n=blocked) if blocked else ""
    from . import loop  # atrium/loop.py imports this module
    act = roadmap_activity(p.get("loop"), items, x["now"], c, loop.observed(x))
    # on the row: the item a running session is on, else the first open one (as up next)
    shown = act["index"] if act["mode"] == "active" else next((i for i, r in enumerate(items) if r["status"] == "todo"), None)
    if shown is not None:
        now = _project_line(w["now" if act["mode"] == "active" else "next"],
                            _cut(items[shown]["title"], c["item_chars"]), flag, "bad")
    else:
        now = _project_line(w["all_done"] if done == total else w["none_open"], "", flag, "bad")
    if act["mode"] in ("idle", "unknown"):  # the loop's state, and why no item is claimed
        now += _project_line(w["loop"], act["label"], act["why"], (c.get("activity_class") or {}).get(act["mode"], ""))
    blocks = []
    folded = folds("lists") or []  # the lists (by status) that fold away in the compact view
    for l in c["lists"]:
        rows = [r for i, r in enumerate(items) if r["status"] == l["status"] and i != shown]
        if not rows:
            continue
        if l.get("newest_first"):
            rows.reverse()
        listed = rows[:l["max"]]  # (was `shown`, which then no longer held the row's item for a later list)
        more = len(rows) - len(listed)
        head = w["list_head"].format(label=l["label"], n=len(rows))
        body = ("".join(f'<div class="lg"><span class="x">{e(_cut(r["title"], c["item_chars"]))}</span></div>'
                        for r in listed)
                + (f'<div class="none">{e(w["more"].format(n=more))}</div>' if more > 0 else ""))
        if l["status"] in folded:
            blocks.append(fold(f'roadmap:{p.get("key") or p["name"]}:{l["status"]}', head, body))
        else:
            blocks.append(f'<div class="mh">{e(head)}</div>' + body)
    if changes:  # the working tree's changed files, after the roadmap's lists
        blocks.append(changes)
    opens =f' data-open="{e("roadmap:" + str(p.get("key") or p["name"]))}"' if blocks else ""
    return (f'<div class="proj"{opens}{style}><div class="ph">{name}'
            f'<div class="bar"><i style="width:{pct}%"></i></div>'
            f'<span class="cd">{e(w["progress"].format(done=done, total=total, pct=pct))}</span></div>'
            f'{now}{commit}'
            + (f'<div class="more"><div>{"".join(blocks)}</div></div>' if blocks else "") + '</div>')


def _roadmaps(x: dict) -> str:
    c = roadmaps_cfg()
    rows = []
    for p in c.get("projects") or []:
        try:
            rows.append(project_row(p, c, x))
        except Exception as exc:  # noqa: BLE001 -- one project's failure is its own line, not the card's
            name = p.get("name", "") if isinstance(p, dict) else ""
            why = x["words"].get("cant_build", "{why}").format(why=type(exc).__name__)
            rows.append(f'<div class="proj"><div class="ph"><b class="pn">{e(name)}</b></div>'
                        f'<div class="none cant">{e(why)}</div></div>')
    return "".join(rows) or f'<div class="none">{e(c["words"]["none"])}</div>'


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


def _markets(x: dict) -> str:
    c = _b()["markets"]
    items = []
    for r in x["markets"] or []:
        if not isinstance(r, dict) or not r.get("ticker"):
            continue
        try:
            pct = float(r.get("day_change_pct"))
            change = c["row_change"].format(sign=c["up"] if pct >= 0 else c["down"], pct=pct)
            cls = "ok" if pct >= 0 else "bad"
        except (TypeError, ValueError):
            change, cls = "", ""
        price = next((r[k] for k in c.get("price_keys") or ["price"] if r.get(k) not in (None, "")), "")
        items.append(f'<li><b>{e(r["ticker"])}</b><span class="t">{e(price)}</span>'
                     f'<span class="why {cls}">{e(change)}</span></li>')
    info = x.get("markets_info") or {}
    job = x.get("markets_job")  # atrium/markets_job.view: None while the hub's own job is off
    stamp = lambda t: _when(t, x["now"], c["time_today"], c["time_other"])  # noqa: E731
    written = info.get("written")
    if items:
        html = f'<ul>{"".join(items)}</ul>'
        if written and (x["now"] - written).total_seconds() > c["stale_hours"] * 3600:
            html += f'<div class="none cant">{e(c["stale"].format(time=stamp(written)))}</div>'
        if job and info.get("scope") in (job.get("sample_scopes") or []):  # sample prices: never pretend
            html += f'<div class="none cant">{e(job["sample"].format(scope=info["scope"]))}</div>'
    elif info.get("why") == "missing" and job:  # never written, but the hub's job will write it
        html = f'<div class="none">{e(job["none_missing"].format(file=info.get("file", "")))}</div>'
    elif info.get("why") == "missing":  # never written: say so, and what would write it
        html = f'<div class="none">{e(c["none_missing"].format(file=info.get("file", "")))}</div>'
    elif info.get("why"):
        why = (_b().get("source_why") or {}).get(info["why"], info["why"])
        html = f'<div class="none cant">{e(x["words"]["cant_read"].format(name=info.get("file", ""), why=why))}</div>'
    elif written:
        html = f'<div class="none">{e(c["none_empty"].format(file=info.get("file", ""), time=stamp(written)))}</div>'
    else:
        html = _none(x["words"])
    if job:  # when the snapshot last ran, or why it failed, and when the next is due
        html += f'<div class="none{" " + e(job["cls"]) if job.get("cls") else ""}">{e(job["text"])}</div>'
    return html + _insiders(x.get("insiders"), c)


def _num(v, fmt: str) -> str:
    try:
        return fmt.format(float(v))
    except (TypeError, ValueError):
        return "?"


def _insiders(ins, c: dict) -> str:
    """The "Insiders buying" list under the tickers: markets.json's `insiders` block
    (markets/insiders.py), newest first, already over the value threshold."""
    if not isinstance(ins, dict):
        return ""
    w = c.get("insiders") or {}
    rows = []
    for r in ins.get("rows") or []:
        if not isinstance(r, dict):
            continue
        text = w.get("row", "{who}").format(who=r.get("who", ""), role=r.get("role", ""), date=r.get("date", ""),
                                            shares=_num(r.get("shares"), w.get("shares_fmt", "{}")),
                                            price=_num(r.get("price"), w.get("price_fmt", "{}")),
                                            value=_num(r.get("value"), w.get("value_fmt", "{}")))
        rows.append(f'<li><b>{e(r.get("ticker", ""))}</b><span>{e(text)}</span></li>')
    body = f'<ul>{"".join(rows)}</ul>' if rows else ""
    note = ins.get("message") or ("" if rows else w.get("empty", ""))
    head = ins.get("heading") or w.get("heading", "")
    return (f'<h4 class="date">{e(head)}</h4>' + body + (f'<div class="none">{e(note)}</div>' if note else ""))


def _read_funds(c: dict):
    try:
        data = json.loads((snapshot.REVIEW / c["path"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _funds(x: dict) -> str:
    """Who's trading what: big funds' 13F-HR moves from .review/hub/funds.json (markets/funds.py,
    each move already worded there). Watchlist moves first, then each fund's newest filing and
    its top moves, every one with the quarter it covers and the date it was filed; then the
    Form 4 insiders list; then the small print on how late 13F filings are."""
    c = _b()["funds"]
    data = x["funds"] if "funds" in x else _read_funds(c)
    if not isinstance(data, dict):
        return _none(x["words"])
    out = []
    if data.get("message"):
        out.append(f'<div class="none">{e(data["message"])}</div>')
    watch = [m for m in data.get("watch") or [] if isinstance(m, dict)][: c["max_watch"]]
    if watch:
        rows = "".join(f'<li class="watch"><b>{e(m.get("label", ""))}</b><span>'
                       f'{e(c["watch_row"].format(fund=m.get("fund", ""), text=m.get("text", ""), quarter=m.get("quarter", ""), filed=m.get("filed", "")))}'
                       f'</span></li>' for m in watch)
        out.append(f'<h4 class="date">{e(c["watch_heading"])}</h4><ul>{rows}</ul>')
    for f in [f for f in data.get("funds") or [] if isinstance(f, dict)][: c["max_funds"]]:
        latest = f.get("latest")
        if not isinstance(latest, dict):
            out.append(f'<h4 class="date">{e(c["fund_none"].format(name=f.get("name", "")))}</h4>')
            continue
        out.append(f'<h4 class="date">{e(c["fund_head"].format(name=f.get("name", ""), **{k: latest.get(k, "") for k in ("quarter", "filed", "period")}))}</h4>')
        moves = [m for m in f.get("card_moves") or [] if isinstance(m, dict)]
        if moves:
            watch_cls = ' class="watch"'
            out.append("<ul>" + "".join(f'<li{watch_cls if m.get("on_watchlist") else ""}>'
                                        f'<b>{e(m.get("label", ""))}</b><span>{e(m.get("text", ""))}</span></li>'
                                        for m in moves) + "</ul>")
        else:
            out.append(f'<div class="none">{e(c["no_moves"])}</div>')
    out.append(_insiders(data.get("insiders"), _b()["markets"]))
    out.append(f'<p class="fine">{e(data.get("small_print") or c["small_print"])}</p>')
    return "".join(out)


# -- KCLMSoc sponsors (config "sponsors") -----------------------------------------------
def _read_sponsors(c: dict) -> list[dict] | None:
    """The tracker's rows from its CSV export in the vault, each keyed by config columns."""
    import csv
    try:
        with (context.VAULT / c["path"]).open(encoding=c.get("encoding", "utf-8-sig"), newline="") as f:
            rows = list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeError):
        return None
    cols = c["columns"]
    return [{k: (r.get(name) or "").strip() for k, name in cols.items()} for r in rows
            if (r.get(cols["org"]) or "").strip()]


def _sponsors(x: dict) -> str:
    """KCLMSoc sponsors (Chuen, 1 Dec 2026): stat tiles by status, one bar of the whole pipeline,
    then the rows that are his move and the ones waiting on them, from the shared tracker's CSV
    export (config path). Statuses, groupings, colours and words all come from config."""
    c = _b()["sponsors"]
    w = c["words"]
    rows = x["sponsors"] if "sponsors" in x else _read_sponsors(c)
    if rows is None:
        return f'<div class="none cant">{e(w["cant_read"].format(path=c["path"]))}</div>'
    if not rows:
        return _none(x["words"])
    hidden = set(c.get("hide") or [])
    live = [r for r in rows if r["status"] not in hidden]
    cls = c.get("status_class") or {}
    now = x["now"]

    def ago(r):
        try:
            d = dt.date.fromisoformat(r.get("last", "")[:10])
        except ValueError:
            return ""
        n = (now.date() - d).days
        return w["ago_today"] if n <= 0 else w["ago"].format(n=n)

    tiles = []
    for t in c["tiles"]:
        n = sum(r["status"] in t["statuses"] for r in rows)
        tiles.append(f'<div class="sp-tile {e(t.get("class", ""))}"><b>{n}</b><span>{e(t["label"])}</span></div>')
    out = [f'<div class="sp-tiles">{"".join(tiles)}</div>']
    if live:
        seg = []
        for status in c["bar_order"]:
            n = sum(r["status"] == status for r in live)
            if n:
                seg.append(f'<i class="{e(cls.get(status, ""))}" style="flex:{n}" '
                           f'title="{e(w["bar_part"].format(status=status, n=n))}"></i>')
        out.append(f'<div class="sp-bar" role="img" aria-label="{e(w["bar_label"].format(n=len(live)))}">{"".join(seg)}</div>')
    for lst in c["lists"]:
        mine = [r for r in rows if r["status"] in lst["statuses"]]
        if not mine:
            continue
        order = {s: i for i, s in enumerate(lst["statuses"])}
        mine.sort(key=lambda r: (order[r["status"]], r.get("last", "")))
        total, items = len(mine), []
        for status, text in (lst.get("collapse") or {}).items():
            group = [r for r in mine if r["status"] == status]
            if len(group) >= lst.get("collapse_min", 2):
                mine = [r for r in mine if r["status"] != status]
                items.append(f'<li class="{e(cls.get(status, ""))}"><b>{e(status)}</b><span class="t">'
                             f'{e(text.format(n=len(group), names=w["join"].join(r["org"] for r in group)))}</span></li>')
        for r in mine[: lst["max"]]:
            meta = w["meta"].format(owner=r.get("owner") or w["no_owner"], ago=ago(r)).strip(" ·")
            items.append(f'<li class="{e(cls.get(r["status"], ""))}"><b title="{e(r["status"])}">{e(r["org"])}</b>'
                         f'<span class="t">{e(_cut(r.get("next") or r["status"], c["next_chars"]))}</span>'
                         f'<span class="why">{e(meta)}</span></li>')
        out.append(f'<h4 class="date">{e(lst["heading"].format(n=total))}</h4><ul>{"".join(items)}</ul>')
    if c.get("link"):
        out.append(f'<p class="fine"><a href="{e(c["link"])}" target="_blank" rel="noopener">{e(w["link"])}</a></p>')
    return "".join(out)


# -- the board --------------------------------------------------------------------
def build(x: dict) -> dict:
    """The board for live.collect()'s data. x: now, t (snapshot tables), state, agents, usage,
    where, timeline, progress, markets, power, live_words, titles."""
    b = _b()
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

    def guard(make, *args):
        """One card's html; its own failure is a line on that card, never the page's."""
        try:
            return make(*args)
        except Exception as exc:  # noqa: BLE001 -- the rest of the board still renders
            return f'<div class="none cant">{e(b["words"].get("cant_build", "{why}").format(why=type(exc).__name__))}</div>'

    try:
        runs = _running(x)
    except Exception:  # noqa: BLE001 -- no timers, but every card still renders
        runs = []
    try:
        verdict, header = _header(x, runs)
    except Exception as exc:  # noqa: BLE001
        verdict = {"level": "bad", "text": b["words"].get("cant_build", "{why}").format(why=type(exc).__name__), "pill": ""}
        header = f'<div><h1 data-section="title">{e(b["title"])}</h1><div class="none cant">{e(verdict["text"])}</div></div>'

    plain = {"tree": _tree, "local": _local, "merged": _merged, "up_next": _up_next, "tokens": _tokens,
             "credits": _credits, "limits": _limits, "activity": _activity, "today": _today,
             "projects": _projects, "roadmaps": _roadmaps, "loop": _loop, "progress": _progress, "markets": _markets, "funds": _funds,
             "sponsors": _sponsors}
    if _dive_on():  # off: a "dive" entry in cards draws nothing
        plain["dive"] = _dive
    if _study_on():  # off: a "study" entry in cards draws nothing
        plain["study"] = _study
    if any(card["id"] == "do_next" for card in b["cards"]):
        # the Do next card's inputs, each guarded: a bad parked reason or a dead model check
        # costs the card those inputs (and says so), never the build (Codex review, 20 Nov 2026)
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
        # ones with a due date (Codex review, 20 Nov 2026); a failure is the Do next card's line
        from . import suggest  # the Do next card: atrium/suggest.py
        try:
            x["do_next"], do_err = suggest.current(x["now"], needs, model_up=up), None
        except Exception as exc:  # noqa: BLE001 -- raised again inside the card's guard
            x["do_next"], do_err = None, exc

        def _do_next(x, err=do_err):
            if err is not None:
                raise err
            return suggest.card(x["do_next"])
        plain["do_next"] = _do_next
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
    theme = b["theme"]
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
    return {"compact": compact, "focus": focus, "layout": layout, "title": b["title"], "verdict": verdict, "header": header, "running_n": len(runs),
            "rings": guard(_rings, x), "cards": cards,
            "look": {"vars": look.get("vars") or {}, "bars": look.get("bars", "")}, "legend": guard(legend, look),
            "theme": theme, "theme_storage_key": b["theme_storage_key"], "clock": b["clock"],
            "theme_default": b.get("theme_default", ""), "theme_cycle": b.get("theme_cycle") or list(theme),
            "favicon": dict(b["favicon"], arcs=[a["colour"] for a in x["agents"]],
                            dot=theme[b["favicon"]["scheme"]][verdict["level"]], dot_r=b["favicon"]["dot"]),
            "cursor_cfg": x["where"]["cursor_cfg"], "bar_full_pct": b["lane_card"]["bar_full_pct"],
            "words": {k: b["words"][k] for k in ("timer", "timer_limit")},
            "ix": interact.page_cfg()}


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
