"""The Loop card of the live Atrium page: each project's Claude Code loop (Chuen, 18 Nov 2026).

The loop is tools/fable_loop.py in steal-a-specimen (`--repo` points it at another repo); it
writes <repo>/.claude-loop/loop.log, one line per event, and one session-*.log per session. This
reads those two files and says where the loop is: building / sleeping until the usage reset /
stopped / roadmap done, the item it is on and for how long, the last actions of the newest
session and how many sessions started today.

A log only says what the loop last wrote, so whether the loop is still there is asked of the
running processes (Codex review, 20 Nov 2026): a process whose command line runs the loop's
script for this repo (config "process"). Three answers, kept apart: the process is there (the
loop is live however quiet its log is, and Start is refused), it is not (a log that ends without
a stop line is a confirmed unexpected exit; one that ends with a stop line is a clean stop), or
it could not be checked (the log's silence then reads "status unknown", never "stopped", and
Start is held back). Nothing here says why a loop went quiet: no closed window, no sleeping
laptop is claimed.

Two buttons, off unless the config turns them on, through live.py's POST guard and the page's
per-run token (as atrium/run_claude.py): Start opens the config's command line in a new console
window, Stop writes the STOP file the loop looks for before each session. Nothing here ever
kills a process. Every word, path, pattern, limit and argv: atrium/config.json "live" ->
"board" -> "loop" (defaults: atrium/config_defaults.json "live" -> "loop").
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import board, conf, run_claude, snapshot

DEFAULTS = Path(__file__).with_name("config_defaults.json")
ALIVE, DEAD, UNKNOWN = "alive", "dead", "unknown"  # what the process list says of one loop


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


# -- the running process ----------------------------------------------------------------
def _from_psutil(pc: dict) -> list[dict] | None:
    """The interpreter processes (name_pattern) as psutil sees them. Only the name is asked of
    every process (asking each for more took 4.8 s here on 20 Nov 2026); the rest of the few."""
    try:
        import psutil
    except ImportError:
        return None
    name_re = re.compile(pc["name_pattern"])
    out = []
    for pr in psutil.process_iter(["name"]):
        if not name_re.search(pr.info.get("name") or ""):
            continue
        one = {"pid": pr.pid, "name": pr.info["name"], "argv": None, "cwd": None, "created": None}
        try:
            one["argv"] = list(pr.cmdline()) or None
            one["created"] = dt.datetime.fromtimestamp(pr.create_time())
        except psutil.NoSuchProcess:
            continue  # it ended while it was being read
        except (psutil.Error, OSError, ValueError):
            pass  # not ours to read: argv stays None, which liveness() takes for "cannot tell"
        try:
            one["cwd"] = pr.cwd()
        except (psutil.Error, OSError):
            pass
        out.append(one)
    return out


def _from_command(pc: dict) -> list[dict] | None:
    """The same from the config's command (JSON on stdout: pid, name, cmdline, created), for a
    Python without psutil. It knows no working directory."""
    cc = pc["command"]
    exe = shutil.which(cc["argv"][0])
    if not exe:
        return None
    run = subprocess.run([exe, *cc["argv"][1:]], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=cc["timeout_s"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if run.returncode != 0:
        return None
    rows = json.loads(run.stdout) if run.stdout.strip() else []
    name_re, split_re = re.compile(pc["name_pattern"]), re.compile(cc["split_pattern"])
    out = []
    for r in [rows] if isinstance(rows, dict) else rows:
        if not name_re.search(str(r.get("name") or "")):
            continue
        try:
            created = dt.datetime.strptime(str(r.get("created")), cc["created_format"])
        except ValueError:
            created = None
        argv = ["".join(m) for m in split_re.findall(str(r.get("cmdline") or ""))]
        out.append({"pid": r.get("pid"), "name": r.get("name"), "argv": argv or None, "cwd": None, "created": created})
    return out


SOURCES = {"psutil": _from_psutil, "command": _from_command}
_SEEN = {"at": None, "procs": None}
_SEEN_LOCK = threading.Lock()


def _scan(pc: dict) -> list[dict] | None:
    """The first of the config's sources that answers; None: no process information at all."""
    for name in pc["sources"]:
        try:
            got = SOURCES[name](pc)
        except Exception:  # noqa: BLE001 -- a source that fails is a source that does not answer
            got = None
        if got is not None:
            return got
    return None


def processes(c: dict, fresh: bool = False, newer_than: float | None = None) -> list[dict] | None:
    """The interpreter processes running now, each {pid, name, argv, cwd, created}; None when
    they cannot be listed. Kept for cache_s seconds (the card is built under the page's lock),
    but read again when fresh (a button) or when the list is older than newer_than (a log
    written since: a loop that has just started or stopped)."""
    pc = c["process"]
    with _SEEN_LOCK:
        at = _SEEN["at"]
        if fresh or at is None or time.time() - at >= pc["cache_s"] or (newer_than is not None and newer_than >= at):
            _SEEN.update(procs=_scan(pc), at=time.time())
        return _SEEN["procs"]


def _canon(path) -> str | None:
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except (OSError, ValueError, RuntimeError):
        return None


def _loop_repo(pr: dict, pc: dict):
    """Which repo a process's loop works on: False (it does not run the loop's script), None (it
    may, but which repo cannot be told), or the repo's canonical path: the argument after
    repo_flag, else the script's own repo (script_repo_parents folders up), as the loop does."""
    argv = pr.get("argv")
    if not argv:
        return None
    script_re = re.compile(pc["script_pattern"])
    at = next((i for i, a in enumerate(argv) if script_re.search(str(a))), None)
    if at is None:
        return False
    rest, flag = argv[at + 1:], pc["repo_flag"]
    own = not (flag and flag in rest[:-1])
    target = Path(argv[at] if own else rest[rest.index(flag) + 1])
    if not target.is_absolute():
        if not pr.get("cwd"):
            return None
        target = Path(pr["cwd"]) / target
    if own:
        try:
            target = target.resolve().parents[pc["script_repo_parents"]]
        except (IndexError, OSError, RuntimeError):
            return None
    return _canon(target)


def liveness(p: dict, c: dict, procs: list[dict] | None) -> dict:
    """Is this project's loop running? {proc: ALIVE (a process runs the loop's script for this
    repo; pid / created: the oldest such), DEAD (the processes could all be read and none
    does) or UNKNOWN (no process list, or an interpreter whose command line or repo could not
    be read: it may be the loop), pid, created}. A process is known by what it runs and when
    it was created, never by its pid alone: a pid can be handed to another program."""
    pc = c["process"]
    want = _canon(board._path(p["repo"]))
    unsure = procs is None or want is None
    mine = []
    for pr in procs or []:
        repo = _loop_repo(pr, pc)
        if repo is None:
            unsure = True
        elif repo and repo == want:
            mine.append(pr)
    if mine:
        first = min(mine, key=lambda pr: (pr.get("created") is None, pr.get("created") or dt.datetime.min))
        return {"proc": ALIVE, "pid": first.get("pid"), "created": first.get("created")}
    return {"proc": UNKNOWN if unsure else DEAD, "pid": None, "created": None}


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


def read_state(lines: list[str], now: dt.datetime, c: dict, heard: dt.datetime | None = None,
               proc: dict | None = None) -> dict:
    """Where the loop is, from its log's lines and what liveness() said of its process (proc;
    None: not checked): {state, why, note, event, at, item, since, until, n, today, proc, pid,
    live, startable}. state: the last known line's (config "states"), unless the process says
    otherwise: a log that ends mid-run with no process is exited_state; one gone silent
    (quiet_min, gone_after_s, wake_grace_min, unknown_after_s) keeps its state while the
    process is there and is unknown_state when the process could not be checked; a process newer
    than the log's last line is a loop that has not written yet (starting_state). live: a
    loop is, or may be, running, so Start would make a second one. startable: Start is safe.
    heard: when the newest session log was last written. item / since: the last session's
    item and when the loop first took it up in this run of sessions on it. today: sessions
    started today."""
    evs = events(lines, c)
    w, pc = c["words"]["reason"], c["process"]
    seen = (proc or {}).get("proc") or UNKNOWN
    pid, born = (proc or {}).get("pid") or "", (proc or {}).get("created")
    out = {"state": c["never_state"], "why": "", "note": "", "event": "", "at": None, "item": "", "since": None,
           "until": None, "n": "", "today": 0, "proc": seen, "pid": pid, "live": seen == ALIVE}
    if not evs:
        if seen == ALIVE:  # a loop is there and its log has no line yet (or none the config knows)
            out.update(state=c["starting_state"], why=w["newer"].format(pid=pid))
        out["startable"] = not out["live"]
        return out
    last = evs[-1]
    sessions = [ev for ev in evs if ev["event"] == c["session_event"]]
    base = c["states"].get(last["event"], c["never_state"])
    out.update(state=base, event=last["event"], at=last["at"],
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
    late = ""  # which of the log's silences has run out, if any
    if last["event"] == c["sleep_event"]:
        out["until"] = last["at"] + dt.timedelta(minutes=int(last.get("min") or 0))
        if (now - out["until"]).total_seconds() > c["wake_grace_min"] * 60:
            late = "sleep"
    elif last["event"] == c["session_event"]:
        quiet = (now - max(heard, last["at"]) if heard else now - last["at"]).total_seconds()
        if quiet > c["quiet_min"] * 60:
            late = "quiet"
            out["quiet_min"] = int(quiet // 60)
    elif age > c["gone_after_s"].get(last["event"], float("inf")):
        late = "line"
    said = {"time": stamp(out["until"] or last["at"]), "pid": pid, "min": out.get("quiet_min", 0)}
    if seen == ALIVE and born and (born - last["at"]).total_seconds() > pc["newer_s"]:
        out.update(state=c["starting_state"], why=w["newer"].format(**said))  # the log is an older loop's
    elif base in c["live_states"]:  # the log ends mid-run
        if seen == DEAD:
            out.update(state=c["exited_state"], why=w["exited"].format(**dict(said, time=stamp(last["at"]))))
        elif seen == ALIVE:
            if late:
                out.update(state=c["quiet_state"] if late == "quiet" else base, why=w["alive_" + late].format(**said))
        elif late or age > c["unknown_after_s"].get(last["event"], float("inf")):
            out.update(state=c["unknown_state"], why=w["unknown_" + (late or "line")].format(**said), live=True)
        else:  # nothing overdue: the log is taken at its word, and the card says it was not checked
            out.update(note=w["unverified"], live=True)
    elif seen == ALIVE:  # the log ends with a stop line and a loop process is still there
        if age > pc["exit_grace_s"]:
            out["note"] = w["still_running"].format(**said)
        else:
            out["live"] = False  # it wrote that line a moment ago and is on its way out
    out["startable"] = not out["live"] or (out["state"] == c["unknown_state"] and bool(pc["start_when_unknown"]))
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


def status(p: dict, c: dict, now: dt.datetime, fresh: bool = False) -> dict:
    """read_state() for one project, with its process looked up (fresh: now, not from the kept
    list) and what its folder adds: log (is there one), stop (the STOP file is in place),
    session / heard / actions (the newest session log)."""
    d = _dir(p, c)
    log = d / c["log_file"]
    newest = _newest_session(d, c)
    try:
        written = log.stat().st_mtime
    except OSError:
        written = None
    proc = liveness(p, c, processes(c, fresh=fresh, newer_than=written))
    st = read_state(snapshot.tail_lines(log, c["log_lines"]), now, c, newest[1] if newest else None, proc)
    st.update(log=log.is_file(), stop=(d / c["stop_file"]).exists(), session="", heard=None, actions=[])
    if newest:
        st.update(session=newest[0].name, heard=newest[1],
                  actions=actions(snapshot.tail_lines(newest[0], c["session_tail_lines"]), c,
                                  board._path(p["repo"])))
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
        if st["why"]:
            lines += board._project_line(w["why"], st["why"])
    else:
        label = w["state"][st["state"]].format(time=stamp(st["until"]) if st["until"] else "",
                                               min=st.get("quiet_min", 0))
        n = st["today"]
        count = w["sessions_none"] if not n else w["sessions_one"] if n == 1 else w["sessions_many"].format(n=n)
        head = (f'<span class="lstate"><span class="sd {e(c["state_class"].get(st["state"], ""))}"></span>'
                f'{e(label)}</span><span class="cd sub">{e(count)}</span>')
        lines = ""
        if st["item"]:
            # a session on it is the last thing the log says, and the loop is not known or feared gone
            on_it = st["event"] == c["session_event"] and st["state"] in c["on_item_states"]
            since = st["since"] or st["at"]
            when = (w["since"].format(time=stamp(since), dur=_dur((now - since).total_seconds(), w)) if on_it
                    else w["last_line"].format(time=stamp(st["at"])))
            lines += board._project_line(w["item"] if on_it else w["last_item"], _title(st["item"], c), when)
        else:
            lines += board._project_line(w["last_item"], w["no_item"], w["last_line"].format(time=stamp(st["at"])))
        if st["why"]:
            lines += board._project_line(w["why"], st["why"])
        if st["note"]:
            lines += f'<div class="none cant">{e(st["note"])}</div>'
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
        shown = ((["start"] if p.get("start") and st["startable"] else [])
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
    st = status(p, c, now, fresh=True)  # the processes as they are now, not as last listed
    if not st["startable"]:  # running, or its process could not be checked: a second loop is not risked
        sure = st["proc"] != UNKNOWN
        return {"ok": False, "said": w["running" if sure else "not_verified"].format(name=name)}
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
