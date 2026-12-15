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
kills a process. Presses for one repo (by its canonical path, whatever key names it) are taken
one at a time (Codex review, 20 Nov 2026), and a Start that launched is remembered as pending
until the process list shows the loop (or its command exits, or buttons.pending_s runs out):
until then the card reads starting_state and a second Start is refused, however slow the new
loop is to write its first line. A STOP file Start had to clear is put back when the launch
fails, so a Stop asked for is not lost to a start that never happened. Every word, path, pattern, limit and argv: atrium/config.json "live" ->
"board" -> "loop" (defaults: atrium/config_defaults.json "live" -> "board" -> "loop").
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
from types import MappingProxyType

from . import board, conf, run_claude, snapshot

ALIVE, DEAD, UNKNOWN = "alive", "dead", "unknown"  # what the process list says of one loop


def cfg() -> dict:
    """ "live" -> "board" -> "loop" over the defaults file's "live" -> "board" -> "loop" (conf.layered, dict
    by dict), so a config copy older than the card still serves (it lists no project and has no
    buttons)."""
    return conf.layered(("live", "board", "loop"), ("live", "board", "loop"))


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
    line or a stop shows at once, worktree copies included (projects()). (The session log changes
    with every tool call; it is read again on the page's own refresh, not watched.) Stat only, by
    the caller."""
    c = cfg()
    out = []
    for p in projects(c):
        try:
            d = _dir(p, c)
        except (KeyError, TypeError):  # a broken entry: the card says so, nothing to watch
            continue
        out += [d / c["log_file"], d / c["stop_file"]]
    return out


# -- every loop: the configured repos and their git worktrees (Chuen, 25 Nov 2026) ------------
_TREES: dict[str, tuple[float, list[dict] | None]] = {}  # canonical repo -> (time.time(), its worktrees)
_TREES_LOCK = threading.Lock()


def parse_worktrees(text: str) -> list[dict]:
    """`git worktree list --porcelain` as [{path, branch, detached, prunable}]: one block per
    worktree, blank lines between; branch is the short name ("" while detached)."""
    out, one = [], None
    for line in text.splitlines() + [""]:
        if not line.strip():
            if one and one.get("path"):
                out.append(one)
            one = None
            continue
        word, _, rest = line.partition(" ")
        if word == "worktree":
            one = {"path": rest, "branch": "", "detached": False, "prunable": False}
        elif one is None:
            continue
        elif word == "branch":
            one["branch"] = rest.removeprefix("refs/heads/")
        elif word == "detached":
            one["detached"] = True
        elif word == "prunable":
            one["prunable"] = True
    return out


def _git_worktrees(repo: Path, wc: dict) -> list[dict] | None:
    """The repo's worktrees as git lists them (the main checkout first), None when git cannot say
    (no git, not a repo, too slow)."""
    argv = [str(a).replace("{repo}", str(repo)) for a in wc["argv"]]
    exe = shutil.which(argv[0])
    if not exe:
        return None
    # no inherited GIT_* (a lane's GIT_DIR would point the call at another repo), as in board.py / cursors.py
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(wc.get("env") or {})
    try:
        run = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=wc["timeout_s"], env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_worktrees(run.stdout) if run.returncode == 0 else None


def worktrees(repo: Path, wc: dict) -> list[dict] | None:
    """_git_worktrees(repo), kept for worktrees.cache_s seconds (it is asked on every build and
    every fingerprint)."""
    key = _canon(repo) or str(repo)
    with _TREES_LOCK:
        got = _TREES.get(key)
        if got and time.time() - got[0] < wc["cache_s"]:
            return got[1]
    trees = _git_worktrees(repo, wc)
    with _TREES_LOCK:
        _TREES[key] = (time.time(), trees)
    return trees


def projects(c: dict) -> list[dict]:
    """Every loop the card shows: the config's projects (each given its checkout's folder and
    branch when git lists it), then each worktree of their repos that holds a loop log of its own
    (config "worktrees"): {key, name, repo, folder, branch, worktree_of}, with no start command (a
    copy's loop is started where it was made; Stop still writes its STOP file). A worktree whose
    folder was removed (prunable, or no folder) is left out; so is one where no loop ever ran.
    No repo name or path is written here: they all come from the config and from git. A broken
    worktrees block costs only the copies: the config's own loops are still listed."""
    try:
        return _discover(c)
    except Exception:  # noqa: BLE001
        return list(c.get("projects") or [])


def _discover(c: dict) -> list[dict]:
    mine = list(c.get("projects") or [])
    wc = c.get("worktrees") or {}
    if not wc.get("on"):
        return mine
    out, seen, found = [], set(), []
    for p in mine:
        if not isinstance(p, dict) or "repo" not in p:
            out.append(p)
            continue
        own = repo_key(p)
        seen.add(own)
        trees = worktrees(board._path(p["repo"]), wc) or []
        here = next((t for t in trees if _canon(t["path"]) == own), None)
        out.append(dict(p, folder=Path(here["path"]).name, branch=here["branch"]) if here else p)
        found += [(p, t) for t in trees]
    strip = re.compile(wc["key_strip"])
    for p, t in found:
        path = Path(t["path"])
        canon = _canon(path)
        if not canon or canon in seen or t["prunable"] or not path.is_dir():
            continue  # the checkout itself, one listed twice, or a folder that was removed
        if not (path / c["dir"] / c["log_file"]).is_file():
            continue  # no loop has run in this copy
        seen.add(canon)
        said = {"key": p["key"], "name": p.get("name", ""), "folder": path.name, "branch": t["branch"]}
        out.append({"key": strip.sub("-", wc["key"].format(**said)), "name": wc["name"].format(**said),
                    "repo": str(path), "folder": path.name, "branch": t["branch"], "worktree_of": p["key"]})
    return out


def stale(p: dict, st, c: dict, now: dt.datetime) -> bool:
    """A worktree copy's loop that is over and long quiet (worktrees.hide_after_h since its log's
    last line, its process not seen): the card leaves it out. The config's own loops always show."""
    wc = c.get("worktrees") or {}
    if not p.get("worktree_of") or st is None or st.get("proc") == ALIVE or st.get("pending"):
        return False
    last = st.get("at") or st.get("heard")
    return last is None or (now - last).total_seconds() > wc["hide_after_h"] * 3600


def shown(ob: "Observations") -> list[tuple[dict, object, Exception | None]]:
    """The build's loops as the cards show them: [(project, its frozen status or None, the error
    reading it raised or None)], the long-over worktree copies left out (stale)."""
    c, out = ob.cfg, []
    for p in ob.projects():
        try:
            st, err = ob.of(p), None
        except Exception as exc:  # noqa: BLE001 -- the card says it, each row its own
            st, err = None, exc
        if err is None and stale(p, st, c, ob.now):
            continue
        out.append((p, st, err))
    return out


def working(x: dict, lane: str) -> list[tuple[dict, object]]:
    """The loops that are working now for an agent lane (config "lane": its lane, working_states):
    in one of those states and live (running, or may be), for the lane card to count as working."""
    try:
        ob = observed(x)
        c = ob.cfg
        lc = c.get("lane") or {}
        if not lc.get("lane") or lc["lane"] != lane:
            return []
        return [(p, st) for p, st, err in shown(ob)
                if err is None and st["state"] in lc["working_states"] and st["live"]]
    except Exception:  # noqa: BLE001 -- a loop that cannot be read is the Loop card's to say, not the lane's
        return []


def lane_rows(loops: list[tuple[dict, object]], now: dt.datetime) -> str:
    """working()'s loops as lane card rows: the loop's name (and checkout), the item it is on,
    since when. Words: words.lane_task / lane_since."""
    c = cfg()
    e, w = board.e, c["words"]
    out = ""
    for p, st in loops:
        since = st["since"] or st["at"]
        when = (w["lane_since"].format(time=board._when(since, now, c["time_today"], c["time_other"]),
                                       dur=_dur((now - since).total_seconds(), w)) if since else "")
        where = w["lane_where"].format(folder=p.get("folder") or "", branch=p.get("branch") or "") if p.get("folder") else ""
        out += (f'<div class="task">{e(w["lane_task"].format(name=p.get("name", "")))}</div>'
                + (f'<div class="file">{e(_title(st["item"], c))}</div>' if st["item"] else "")
                + (f'<div class="meta">{e(w["join"].join(s for s in (where, when) if s))}</div>' if where or when else ""))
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
# the buttons: one lock per canonical repo, and each Start launched whose loop has not shown yet
_LOCKS: dict[str, threading.Lock] = {}
_PENDING: dict[str, dict] = {}  # repo -> {at (the page's clock), t (time.time()), proc (Popen's), pid}
_BUTTON_LOCK = threading.Lock()  # guards the two dicts themselves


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


def sessions(evs: list[dict], c: dict) -> list[dict]:
    """The sessions in events()' list, oldest first: {n, model, item, at, end, end_at, next}: end
    is the event of the line after the session's own (its end line, or what cut it short: a usage
    limit, a new loop start...), with next that line's groups and end_at its time; None / None / {}
    for a session on the log's last line (still running, or its loop gone: status() says which)."""
    out = []
    for i, ev in enumerate(evs):
        if ev["event"] != c["session_event"]:
            continue
        nxt = evs[i + 1] if i + 1 < len(evs) else None
        out.append({"n": ev.get("n") or "", "model": ev.get("model") or "", "item": ev.get("item") or "",
                    "at": ev["at"], "end": nxt["event"] if nxt else None, "end_at": nxt["at"] if nxt else None,
                    "next": nxt or {}})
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


def repo_key(p: dict) -> str:
    """The canonical repo a project's buttons lock and its pending Start are kept under: two keys
    naming one repo share both."""
    path = board._path(p["repo"])
    return _canon(path) or os.path.normcase(str(path))


def _exited(rec: dict) -> bool:
    """The command a pending Start launched has ended (a Popen without poll() is taken as running)."""
    poll = getattr(rec["proc"], "poll", None)
    try:
        return poll is not None and poll() is not None
    except OSError:
        return False


def controls_busy() -> bool:
    """A Start or Stop being handled now, or a Start this hub launched whose loop has not shown
    yet (within buttons.pending_s): what a hub restart would forget (atrium/backend.py waits)."""
    b = cfg().get("buttons") or {}
    with _BUTTON_LOCK:
        if any(lock.locked() for lock in _LOCKS.values()):
            return True
        return any(not _exited(r) and time.time() - r["t"] <= b.get("pending_s", 0) for r in _PENDING.values())


def pending(p: dict, c: dict, seen: dict | None = None) -> dict | None:
    """The Start launched for this project's repo whose loop has not shown yet, or None. It is
    settled (and forgotten) once the process list shows the loop (seen: liveness()'s answer),
    once the launched command has exited, or after buttons.pending_s seconds; after that the log
    and the process list say where the loop is, as they always do."""
    key = repo_key(p)
    with _BUTTON_LOCK:
        rec = _PENDING.get(key)
        if not rec:
            return None
        b = c.get("buttons") or {}
        if ((seen or {}).get("proc") == ALIVE or _exited(rec)
                or time.time() - rec["t"] > b.get("pending_s", 0)):
            _PENDING.pop(key, None)
            return None
        return rec


def status(p: dict, c: dict, now: dt.datetime, fresh: bool = False) -> dict:
    """read_state() for one project, with its process looked up (fresh: now, not from the kept
    list) and what its folder adds: log (is there one), stop (the STOP file is in place),
    session / heard / actions (the newest session log), pending (a Start launched from the hub
    whose loop has not shown in the process list yet: the state is then starting_state and
    Start is not offered, whatever an older log says), events (the log's known lines, for the
    Today card's sessions)."""
    d = _dir(p, c)
    log = d / c["log_file"]
    newest = _newest_session(d, c)
    try:
        written = log.stat().st_mtime
    except OSError:
        written = None
    launched = pending(p, c)  # a list older than the launch cannot show the new loop: read it again once
    if launched:
        written = max(written or 0, launched["t"])
    proc = liveness(p, c, processes(c, fresh=fresh, newer_than=written))
    got = _tail(log, c["log_lines"])
    st = read_state(got.lines if got else [], now, c, newest[1] if newest else None, proc)
    launched = pending(p, c, proc)
    if launched:
        when = board._when(launched["at"], now, c["time_today"], c["time_other"])
        st.update(state=c["starting_state"], why=c["words"]["reason"]["launching"].format(time=when, pid=launched["pid"] or ""),
                  note="", live=True, startable=False)
    word = c["words"]["reason"].get("log_partial", "")
    partial = [board.tail_problem(got, log.name, c["log_lines"], word)]
    st.update(log=log.is_file(), stop=(d / c["stop_file"]).exists(), session="", heard=None, actions=[],
              pending=launched, events=events(got.lines if got else [], c))
    if newest:
        said = _tail(newest[0], c["session_tail_lines"])
        partial.append(board.tail_problem(said, newest[0].name, c["session_tail_lines"], word))
        st.update(session=newest[0].name, heard=newest[1],
                  actions=actions(said.lines if said else [], c, board._path(p["repo"])))
    st["partial"] = [x for x in partial if x]
    return st


def _freeze(v):
    """v with every dict a read-only mapping and every list a tuple, all the way down (other
    objects, such as a pending Start's Popen, are left as they are)."""
    if isinstance(v, dict):
        return MappingProxyType({k: _freeze(x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        return tuple(_freeze(x) for x in v)
    return v


class Observations:
    """One board build's view of the loops (Codex review, 23 Nov 2026): status() is asked once
    per canonical repo (repo_key), whichever card asks first, and every later card gets that same
    frozen answer, so a loop that starts or stops while the page is being built cannot read
    "building" on one card and "exited" on the next. A repo that could not be read raises the
    same error for every card. cfg: the Loop config the observations were made under (read once,
    on first use), which the cards read the states with. Start / Stop never use this: they call
    status(fresh=True) themselves. One object per build; a lock keeps two threads of one build
    from reading a repo twice."""

    def __init__(self, now: dt.datetime, c: dict | None = None):
        self.now, self._c, self._got, self._lock = now, c, {}, threading.Lock()
        self._projects = None

    @property
    def cfg(self) -> dict:
        if self._c is None:
            self._c = cfg()
        return self._c

    def projects(self) -> list[dict]:
        """projects(cfg) as first listed in this build: every card sees the same loops."""
        with self._lock:
            if self._projects is None:
                self._projects = projects(self.cfg)
            return self._projects

    def of(self, p: dict):
        """p's frozen status() as first seen in this build."""
        key = repo_key(p)
        with self._lock:
            if key not in self._got:
                try:
                    self._got[key] = (_freeze(status(p, self.cfg, self.now)), None)
                except Exception as exc:  # noqa: BLE001 -- kept, and raised to each card that asks
                    self._got[key] = (None, exc)
            got, exc = self._got[key]
        if exc is not None:
            raise exc
        return got


SEEN_KEY = "loop_seen"  # where board.build keeps the build's Observations in its data


def observed(x: dict) -> Observations:
    """The build's Observations (board.build puts one in x when observe.per_build is on); a new
    one otherwise, so a card built on its own reads the loops as it always did."""
    ob = x.get(SEEN_KEY) if isinstance(x, dict) else None
    return ob if isinstance(ob, Observations) else Observations(x["now"])


def observing(x: dict) -> dict:
    """x with a new Observations for this build, unless observe.per_build is off (or the Loop
    config cannot be read: then each card reads, and says, for itself)."""
    try:
        c = cfg()
        on = (c.get("observe") or {}).get("per_build", True)
    except Exception:  # noqa: BLE001
        return x
    return dict(x, **{SEEN_KEY: Observations(x["now"], c)}) if on else x


def _tail(p: Path, n: int) -> snapshot.Tail | None:
    """snapshot.tail(p, n), None when p can't be read (no log yet, locked)."""
    try:
        return snapshot.tail(p, n)
    except OSError:
        return None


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


def row(p: dict, c: dict, now: dt.datetime, st=None) -> str:
    """One project's loop: its name, the state, sessions today and the buttons; the item and how
    long it has been on it; why it stopped; the newest session's last actions. st: its status as
    this build observed it (Observations.of), else read now."""
    e, w = board.e, c["words"]
    st = status(p, c, now) if st is None else st
    stamp = lambda t: board._when(t, now, c["time_today"], c["time_other"])  # noqa: E731
    name = f'<b class="pn">{e(p["name"])}</b>'
    if not st["at"]:  # never run here, or a log with no line the config knows: say which
        head = (f'<span class="lstate"><span class="sd {e(c["state_class"].get(st["state"], ""))}"></span>'
                f'{e(w["state"][st["state"]])}</span><span class="cd sub"></span>')
        where = (Path(p["repo"]) / c["dir"] / c["log_file"]).as_posix()
        lines = f'<div class="none">{e((w["no_lines"] if st["log"] else w["no_log"]).format(path=where))}</div>'
        if st["why"]:
            lines += board._project_line(w["why"], st["why"])
        lines += "".join(f'<div class="none cant">{e(t)}</div>' for t in st.get("partial") or [])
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
        lines += "".join(f'<div class="none cant">{e(t)}</div>' for t in st.get("partial") or [])
        if st["stop"]:
            lines += f'<div class="none cant">{e(w["stop_pending"] if st["live"] else w["stop_left"])}</div>'
        if st["session"]:
            said = w["actions"].format(file=st["session"], time=stamp(st["heard"]))
            acts =("".join(f'<div class="lg"><span class="t">{e(tool)}</span>'
                            f'<span class="x">{e(board._cut(arg, c["action_chars"]))}</span></div>'
                            for tool, arg in st["actions"])
                    or f'<div class="none">{e(w["no_actions"])}</div>')
            # the action log folds away in the compact view (board.fold); the state and buttons stay
            lines += (board.fold(f'loop-actions:{p["key"]}', said, acts) if board.folds("loop_actions")
                      else f'<div class="mh">{e(said)}</div>{acts}')
    if p.get("folder"):  # which checkout and branch (projects(): from git, worktree copies too)
        said = w["where_line" if p.get("branch") else "where_no_branch"].format(folder=p["folder"], branch=p.get("branch", ""))
        lines = board._project_line(w["where"], said, w["where_copy"] if p.get("worktree_of") else "") + lines
    btns = ""
    if buttons(c):
        shown = ((["start"] if p.get("start") and st["startable"] else [])
                 + (["stop"] if st["state"] in c["stop_states"] and not st["stop"] else []))
        btns = f'<span class="lbtn">{"".join(_button(a, p, w) for a in shown)}</span>'
    anchor = f' id="{e(c["anchor"].format(key=p["key"]))}"' if c.get("anchor") else ""  # the Needs a look card links here
    return (f'<div class="proj loop"{anchor} data-loop="{e(p["key"])}"><div class="ph">{name}{head}{btns}</div>{lines}'
            f'<div class="lsaid" data-loop-said="{e(p["key"])}" role="status"></div></div>')


def card(x: dict) -> str:
    ob = observed(x)
    c = ob.cfg
    rows = []
    for p, st, err in shown(ob):  # the config's loops, then their worktree copies'
        try:
            if err is not None:
                raise err
            rows.append(row(p, c, x["now"], st))
        except Exception as exc:  # noqa: BLE001 -- one loop's failure is its own line, not the card's
            name = p.get("name", "") if isinstance(p, dict) else ""
            why = x["words"].get("cant_build", "{why}").format(why=type(exc).__name__)
            rows.append(f'<div class="proj loop"><div class="ph"><b class="pn">{board.e(name)}</b></div>'
                        f'<div class="none cant">{board.e(why)}</div></div>')
    from . import keats_pull  # the KEATS pull row, when config turns it on (atrium/keats_pull.py)
    return ("".join(rows) or f'<div class="none">{board.e(c["words"]["none"])}</div>') + keats_pull.card_row(x)


# -- the buttons ----------------------------------------------------------------------
def _start(p: dict, c: dict, b: dict, now: dt.datetime, popen) -> dict:
    w, name = c["words"], p["name"]
    st = status(p, c, now, fresh=True)  # the processes as they are now, not as last listed
    if st["pending"]:  # this hub launched one a moment ago and it has not shown yet
        when = board._when(st["pending"]["at"], now, c["time_today"], c["time_other"])
        return {"ok": False, "said": w["launching"].format(name=name, time=when)}
    if not st["startable"]:  # running, or its process could not be checked: a second loop is not risked
        sure = st["proc"] != UNKNOWN
        return {"ok": False, "said": w["running" if sure else "not_verified"].format(name=name)}
    repo = board._path(p["repo"])
    stop = repo / c["dir"] / c["stop_file"]
    if stop.exists() and not b.get("clear_stop_on_start"):  # the loop would read it and stop at once
        return {"ok": False, "said": w["stop_in_place"].format(name=name, path=str(stop))}
    # everything that can be checked before the STOP file is touched: a Stop asked for stays asked for
    argv = [str(a).replace("{repo}", str(repo)) for a in p["start"]["argv"]]
    exe = shutil.which(argv[0])
    if not exe:
        raise FileNotFoundError(f"{argv[0]} is not on PATH")
    cwd = board._path(p["start"].get("cwd") or p["repo"])
    if not cwd.is_dir():
        raise FileNotFoundError(f"no folder at {cwd}")
    kept = None  # the STOP file's bytes, while Start has it out of the way
    if stop.exists():
        kept = stop.read_bytes()
        stop.unlink()

    def put_back():
        if kept is not None and not stop.exists():  # a Stop written meanwhile is newer: it stands
            stop.write_bytes(kept)
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if b.get("new_console", True) else 0
    try:
        proc = popen([exe, *argv[1:]], cwd=str(cwd), creationflags=flags)
    except BaseException:
        put_back()
        raise
    try:  # a command that dies at once (a wrong path) must not be reported as started
        code = proc.wait(timeout=b["check_s"])
    except subprocess.TimeoutExpired:
        code = None
    if code is not None:
        put_back()
        return {"ok": False, "said": w["exited_kept" if kept is not None else "exited"].format(name=name, code=code)}
    with _BUTTON_LOCK:  # until the process list shows it, this is the loop for this repo
        _PENDING[repo_key(p)] = {"at": now, "t": time.time(), "proc": proc, "pid": getattr(proc, "pid", None)}
    return {"ok": True, "said": w["started_cleared" if kept is not None else "started"].format(name=name)}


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
    # the config's loops and their worktree copies (Stop only for a copy: it has no start command)
    p = next((p for p in projects(c) if isinstance(p, dict) and p.get("key") == body.get("key")), None)
    if not p:
        raise ValueError(f"unknown loop {body.get('key')!r}")
    now = now or dt.datetime.now()
    action = body.get("action")
    if action == "start" and not p.get("start"):
        raise ValueError(f"no start command for {body.get('key')!r}")
    if action not in ("start", "stop"):
        raise ValueError(f"unknown action {action!r}")
    key = repo_key(p)
    with _BUTTON_LOCK:
        lock = _LOCKS.setdefault(key, threading.Lock())
    # one press at a time per repo: a second Start waits for the first and then finds it pending
    if not lock.acquire(timeout=b["lock_wait_s"]):
        return {"ok": False, "said": c["words"]["busy_server"].format(name=p["name"])}
    try:
        return _start(p, c, b, now, popen) if action == "start" else _stop(p, c, b, now)
    except OSError as exc:  # no such command, a file that cannot be written: said, not taken for a bad token
        raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        lock.release()
