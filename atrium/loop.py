"""The Loop card of the live Atrium page: each project's Claude Code loop (Chuen, 18 Nov 2026).

The loop is tools/fable_loop.py in steal-a-specimen (`--repo` points it at another repo); it
writes <repo>/.claude-loop/loop.log, one line per event, and one session-*.log per session. This
reads those two files, nothing else, and says where the loop is: building / sleeping until the
usage reset / stopped / roadmap done, the item it is on and for how long, the last actions of
the newest session and how many sessions started today. A log only says what the loop last
wrote, so a loop whose window was closed is told by silence: no session output for quiet_min,
no line gone_after_s after one that always has a next, no waking wake_grace_min after the reset.

Two buttons, off unless the config turns them on, through live.py's POST guard and the page's
per-run token (as atrium/run_claude.py): Start opens the config's command line in a new console
window, Stop writes the STOP file the loop looks for before each session. Nothing here ever
kills a process. Every word, path, pattern, limit and argv: atrium/config.json "live" ->
"board" -> "loop" (defaults: atrium/config_defaults.json "live" -> "loop").
"""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import shutil
import subprocess
from pathlib import Path

from . import board, conf, run_claude, snapshot

DEFAULTS = Path(__file__).with_name("config_defaults.json")


def _over(base, top):
    """top laid over base, dict by dict; "_" keys are notes."""
    if not (isinstance(base, dict) and isinstance(top, dict)):
        return top
    out = {k: v for k, v in base.items() if not k.startswith("_")}
    for k, v in top.items():
        if not k.startswith("_"):
            out[k] = _over(out.get(k), v) if k in out else v
    return out


def cfg() -> dict:
    """ "live" -> "board" -> "loop" over the defaults file's "live" -> "loop", so a config copy
    older than the card still serves (it lists no project and has no buttons)."""
    try:
        base = json.loads(DEFAULTS.read_text(encoding="utf-8"))["live"]["loop"]
    except (OSError, ValueError, KeyError):
        base = {}
    return _over(base, conf.section("live")["board"].get("loop") or {})


def buttons(c: dict | None = None) -> dict | None:
    """The "buttons" block, or None while it is off."""
    b = (c or cfg()).get("buttons") or {}
    return b if b.get("on") else None


def page_cfg() -> dict | None:
    """What app.js needs to press a button: the path, the token, its words. None: no buttons."""
    c = cfg()
    b = buttons(c)
    if not b:
        return None
    return {"http_path": b["http_path"], "token": run_claude.TOKEN, "said_s": b["said_s"],
            "words": {k: c["words"][k] for k in b["page_words"]}}


def _dir(p: dict, c: dict) -> Path:
    return board._path(p["repo"]) / c["dir"]


def watch_files() -> list[Path]:
    """What live.fingerprint() watches for this card: each loop's log and its STOP file, so a new
    line or a stop shows at once. (The session log changes with every tool call; it is read again
    on the page's own refresh, not watched.) Stat only, by the caller."""
    c = cfg()
    out = []
    for p in c.get("projects") or []:
        d = _dir(p, c)
        out += [d / c["log_file"], d / c["stop_file"]]
    return out


# -- reading the log ------------------------------------------------------------------
def events(lines: list[str], c: dict) -> list[dict]:
    """The log's lines the config knows, oldest first: {event, at, and the pattern's groups}."""
    line_re = re.compile(c["line_pattern"])
    known = [(ev["event"], re.compile(ev["pattern"])) for ev in c["events"]]
    out = []
    for l in lines:
        m = line_re.match(l)
        if not m:
            continue
        try:
            at = dt.datetime.strptime(m.group("stamp"), c["stamp_format"])
        except ValueError:
            continue
        for name, pat in known:
            hit = pat.match(m.group("rest"))
            if hit:
                out.append(dict(hit.groupdict(), event=name, at=at))
                break
    return out


def read_state(lines: list[str], now: dt.datetime, c: dict, heard: dt.datetime | None = None) -> dict:
    """Where the loop is, from its log's lines: {state, why, event, at, item, since, until, n,
    today}. state: the last known line's (config "states"), or what silence makes of it (see the
    module note). heard: when the newest session log was last written (a building loop's sign of
    life), if known. item / since: the last session's item and when the loop first took it up in
    this run of sessions on it. today: sessions started today."""
    evs = events(lines, c)
    w = c["words"]["reason"]
    out = {"state": c["never_state"], "why": "", "event": "", "at": None, "item": "", "since": None,
           "until": None, "n": "", "today": 0}
    if not evs:
        return out
    last = evs[-1]
    sessions = [ev for ev in evs if ev["event"] == c["session_event"]]
    out.update(state=c["states"].get(last["event"], c["never_state"]), event=last["event"], at=last["at"],
               why=w.get(last["event"], "").format(**{k: v or "" for k, v in last.items()}),
               n=last.get("n") or "",
               today=sum(ev["at"].date() == now.date() for ev in sessions))
    if sessions:
        out["item"] = sessions[-1].get("item") or ""
        for ev in reversed(sessions):  # the same item again (a retry, a restart): still that item
            if (ev.get("item") or "") != out["item"]:
                break
            out["since"] = ev["at"]
    stamp = lambda t: board._when(t, now, c["time_today"], c["time_other"])  # noqa: E731
    age = (now - last["at"]).total_seconds()
    if last["event"] == c["sleep_event"]:
        out["until"] = last["at"] + dt.timedelta(minutes=int(last.get("min") or 0))
        if (now - out["until"]).total_seconds() > c["wake_grace_min"] * 60:
            out.update(state=c["gone_state"], why=w["gone_sleep"].format(time=stamp(out["until"])))
    elif last["event"] == c["session_event"]:
        quiet = (now - max(heard, last["at"]) if heard else now - last["at"]).total_seconds()
        if quiet > c["quiet_min"] * 60:
            out.update(state=c["quiet_state"], why=w["quiet"], quiet_min=int(quiet // 60))
    elif last["event"] in c["gone_after_s"] and age > c["gone_after_s"][last["event"]]:
        out.update(state=c["gone_state"], why=w["gone"].format(time=stamp(last["at"])))
    return out


def actions(lines: list[str], c: dict, repo: Path | None = None) -> list[tuple[str, str]]:
    """The last max_actions tool calls in a session log's lines, oldest first: (tool, what)."""
    pat = re.compile(c["action_pattern"])
    out = []
    for l in lines:
        m = pat.match(l)
        if m:
            arg = m.group("arg").strip()
            if repo:  # a path inside the repo reads as its repo-relative one
                for lead in (str(repo) + "\\", repo.as_posix() + "/"):
                    arg = arg.replace(lead, "")
            out.append((m.group("tool"), arg))
    return out[-c["max_actions"]:] if c["max_actions"] else []


def _newest_session(d: Path, c: dict) -> tuple[Path, dt.datetime] | None:
    best = None
    try:
        for p in d.glob(c["session_glob"]):
            try:
                t = p.stat().st_mtime
            except OSError:
                continue
            if best is None or t > best[1]:
                best = (p, t)
    except OSError:
        return None
    return (best[0], dt.datetime.fromtimestamp(best[1])) if best else None


def status(p: dict, c: dict, now: dt.datetime) -> dict:
    """read_state() for one project, with what its folder adds: log (is there one), stop (the
    STOP file is in place), session / heard / actions (the newest session log) and live (the
    loop is taken to be running: Start would make a second one)."""
    d = _dir(p, c)
    log = d / c["log_file"]
    newest = _newest_session(d, c)
    st = read_state(snapshot.tail_lines(log, c["log_lines"]), now, c, newest[1] if newest else None)
    st.update(log=log.is_file(), stop=(d / c["stop_file"]).exists(), session="", heard=None, actions=[])
    if newest:
        st.update(session=newest[0].name, heard=newest[1],
                  actions=actions(snapshot.tail_lines(newest[0], c["session_tail_lines"]), c,
                                  board._path(p["repo"])))
    st["live"] = st["state"] in c["live_states"]
    return st


# -- the card -------------------------------------------------------------------------
def _dur(seconds: float, w: dict) -> str:
    m = max(0, int(seconds // 60))
    return w["dur_h"].format(h=m // 60, m=m % 60) if m >= 60 else w["dur_min"].format(m=m)


def _title(item: str, c: dict) -> str:
    """The item's title as the Projects card cuts it (the log holds the line's first characters)."""
    return board._cut(board.item_title(item, board.roadmaps_cfg()["parse"]) or item, c["item_chars"])


def _button(action: str, p: dict, w: dict) -> str:
    ask = f' data-confirm="{board.e(w["confirm_" + action].format(name=p["name"]))}"' if w.get("confirm_" + action) else ""
    return (f'<button type="button" data-loop-act="{board.e(action)}" data-loop-key="{board.e(p["key"])}"{ask}>'
            f'{board.e(w[action])}</button>')


def row(p: dict, c: dict, now: dt.datetime) -> str:
    """One project's loop: its name, the state, sessions today and the buttons; the item and how
    long it has been on it; why it stopped; the newest session's last actions."""
    e, w = board.e, c["words"]
    st = status(p, c, now)
    stamp = lambda t: board._when(t, now, c["time_today"], c["time_other"])  # noqa: E731
    name = f'<b class="pn">{e(p["name"])}</b>'
    if not st["at"]:  # never run here, or a log with no line the config knows: say which
        head = (f'<span class="lstate"><span class="sd {e(c["state_class"].get(st["state"], ""))}"></span>'
                f'{e(w["state"][st["state"]])}</span><span class="cd sub"></span>')
        where = (Path(p["repo"]) / c["dir"] / c["log_file"]).as_posix()
        lines = f'<div class="none">{e((w["no_lines"] if st["log"] else w["no_log"]).format(path=where))}</div>'
    else:
        label = w["state"][st["state"]].format(time=stamp(st["until"]) if st["until"] else "",
                                               min=st.get("quiet_min", 0))
        n = st["today"]
        count = w["sessions_none"] if not n else w["sessions_one"] if n == 1 else w["sessions_many"].format(n=n)
        head = (f'<span class="lstate"><span class="sd {e(c["state_class"].get(st["state"], ""))}"></span>'
                f'{e(label)}</span><span class="cd sub">{e(count)}</span>')
        lines = ""
        if st["item"]:
            on_it = st["event"] == c["session_event"]  # a session on it is the last thing the log says
            since = st["since"] or st["at"]
            when = (w["since"].format(time=stamp(since), dur=_dur((now - since).total_seconds(), w)) if on_it
                    else w["last_line"].format(time=stamp(st["at"])))
            lines += board._project_line(w["item"] if on_it else w["last_item"], _title(st["item"], c), when)
        else:
            lines += board._project_line(w["last_item"], w["no_item"], w["last_line"].format(time=stamp(st["at"])))
        if st["why"]:
            lines += board._project_line(w["why"], st["why"])
        if st["stop"]:
            lines += f'<div class="none cant">{e(w["stop_pending"] if st["live"] else w["stop_left"])}</div>'
        if st["session"]:
            lines += f'<div class="mh">{e(w["actions"].format(file=st["session"], time=stamp(st["heard"])))}</div>'
            lines += ("".join(f'<div class="lg"><span class="t">{e(tool)}</span>'
                              f'<span class="x">{e(board._cut(arg, c["action_chars"]))}</span></div>'
                              for tool, arg in st["actions"])
                      or f'<div class="none">{e(w["no_actions"])}</div>')
    btns = ""
    if buttons(c):
        shown = ((["start"] if p.get("start") and not st["live"] else [])
                 + (["stop"] if st["state"] in c["stop_states"] and not st["stop"] else []))
        btns = f'<span class="lbtn">{"".join(_button(a, p, w) for a in shown)}</span>'
    return (f'<div class="proj loop" data-loop="{e(p["key"])}"><div class="ph">{name}{head}{btns}</div>{lines}'
            f'<div class="lsaid" data-loop-said="{e(p["key"])}" role="status"></div></div>')


def card(x: dict) -> str:
    c = cfg()
    rows = []
    for p in c.get("projects") or []:
        try:
            rows.append(row(p, c, x["now"]))
        except Exception as exc:  # noqa: BLE001 -- one loop's failure is its own line, not the card's
            name = p.get("name", "") if isinstance(p, dict) else ""
            why = x["words"].get("cant_build", "{why}").format(why=type(exc).__name__)
            rows.append(f'<div class="proj loop"><div class="ph"><b class="pn">{board.e(name)}</b></div>'
                        f'<div class="none cant">{board.e(why)}</div></div>')
    return "".join(rows) or f'<div class="none">{board.e(c["words"]["none"])}</div>'


# -- the buttons ----------------------------------------------------------------------
def _start(p: dict, c: dict, b: dict, now: dt.datetime, popen) -> dict:
    w, name = c["words"], p["name"]
    if status(p, c, now)["live"]:
        return {"ok": False, "said": w["running"].format(name=name)}
    repo = board._path(p["repo"])
    stop = repo / c["dir"] / c["stop_file"]
    cleared = False
    if stop.exists():  # the loop would read it and stop at once
        if not b.get("clear_stop_on_start"):
            return {"ok": False, "said": w["stop_in_place"].format(name=name, path=str(stop))}
        stop.unlink()
        cleared = True
    argv = [str(a).replace("{repo}", str(repo)) for a in p["start"]["argv"]]
    exe = shutil.which(argv[0])
    if not exe:
        raise FileNotFoundError(f"{argv[0]} is not on PATH")
    cwd = board._path(p["start"].get("cwd") or p["repo"])
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if b.get("new_console", True) else 0
    proc = popen([exe, *argv[1:]], cwd=str(cwd), creationflags=flags)
    try:  # a command that dies at once (a wrong path) must not be reported as started
        code = proc.wait(timeout=b["check_s"])
    except subprocess.TimeoutExpired:
        code = None
    if code is not None:
        return {"ok": False, "said": w["exited"].format(name=name, code=code)}
    return {"ok": True, "said": w["started_cleared" if cleared else "started"].format(name=name)}


def _stop(p: dict, c: dict, b: dict, now: dt.datetime) -> dict:
    w, name = c["words"], p["name"]
    repo = board._path(p["repo"])
    if not repo.is_dir():
        raise ValueError(f"no folder at {repo}")
    stop = repo / c["dir"] / c["stop_file"]
    if stop.exists():
        return {"ok": True, "said": w["already_stop"].format(name=name)}
    stop.parent.mkdir(exist_ok=True)
    stop.write_text(b["stop_text"].format(time=now.strftime(b["stop_time"])), encoding="utf-8")
    return {"ok": True, "said": w["stopped"].format(name=name)}


def act(body: dict, popen=subprocess.Popen, now: dt.datetime | None = None) -> dict:
    """The POST's work: {"action": "start" | "stop", "key": a project's key, "token"}. Only the
    key comes from the page; the command line and every path are the config's. Returns
    {"ok", "said"}: what was done, in words for the page."""
    c = cfg()
    b = buttons(c)
    if not b:
        raise ValueError(c["words"]["off"])
    if not secrets.compare_digest(str(body.get("token", "")), run_claude.TOKEN):
        raise PermissionError("bad token")
    p = next((p for p in c.get("projects") or [] if isinstance(p, dict) and p.get("key") == body.get("key")), None)
    if not p:
        raise ValueError(f"unknown loop {body.get('key')!r}")
    now = now or dt.datetime.now()
    action = body.get("action")
    if action == "start" and not p.get("start"):
        raise ValueError(f"no start command for {body.get('key')!r}")
    if action not in ("start", "stop"):
        raise ValueError(f"unknown action {action!r}")
    try:
        return _start(p, c, b, now, popen) if action == "start" else _stop(p, c, b, now)
    except OSError as exc:  # no such command, a file that cannot be written: said, not taken for a bad token
        raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
