"""python -m atrium digest [--since HOURS] [--dry]: the laptop side, saved to the vault.

What happened on this laptop since the last digest, from local sources only:
Orchestra's runner.log (tasks started, passed, parked, merged, pushed; spend), the
Denisse repo's git log, the vault's git log (Don's notes, ingest results), Don's
progress pages that changed, and the queue (what's waiting, what needs Chuen).

The digest goes under its own heading in the day's chat note and adds one line to
the day's handoff note (atrium.chatlog, the same path the hub chat's digest uses);
only those two files are committed in the vault. The last digested moment is kept in
a small state file in the vault, so runs never repeat. When no activity section has a
line, nothing is written. Sources, wording, order, limits and the state file live in
atrium/config.json ("digest"); nothing from the vault is written to the repo.

weekly() (python -m atrium digest --weekly; the hourly task runs it after the digest) writes
one entry per project of the Projects card (live.board.roadmaps.projects) per finished week:
the roadmap items ticked that week, the scope added or dropped,
the blockers still open and the next unchecked item, all read from the roadmap's own git
history (the version before the week against the week's versions), with the commits that
ticked or added each one; the repo's commits; its Claude Code loop's sessions (loop.log); the
Orchestra runs whose task matches the project; and links to those sources. Same writing path
as the digest (chatlog, writer "weekly"); a state file in the vault and a marker in the entry
keep it to one entry per project and week however often it runs. No vault note is read but
the state file and the day note it appends to. Everything in config.json digest.weekly.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import chatlog, conf, handoff

REPO = Path(__file__).resolve().parent.parent


def _c() -> dict:
    return conf.section("digest")


def repo_root() -> Path:
    """settings.repo() (DENISSE_REPO / config.json), else the checkout this file is in."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    try:
        import settings
        return Path(settings.repo())
    except Exception:  # noqa: BLE001 -- the checkout itself is always a fine answer
        return REPO


# Every source keeps what falls in [since, now): now is taken (to the second) before any
# source is read, so a line stamped in now's own second may not exist yet; it goes to the
# next run, whose since is this now. Nothing is lost and nothing is told twice.
def _local(s: str) -> dt.datetime | None:
    """An ISO time as naive local time (git's %cI carries an offset; runner.log doesn't)."""
    try:
        t = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t


# -- state -----------------------------------------------------------------
def state_path(vault: Path) -> Path:
    return vault / _c()["state_file"]


def last_point(vault: Path) -> dt.datetime | None:
    try:
        return _local(json.loads(state_path(vault).read_text(encoding="utf-8"))["last"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _save_point(vault: Path, now: dt.datetime) -> None:
    p = state_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps({"last": now.isoformat(timespec="seconds")}), encoding="utf-8")
    tmp.replace(p)


# -- sources ---------------------------------------------------------------
def _runner(s: dict, since, now, repo: Path, vault: Path) -> list[str]:
    try:
        text = (repo / s["log"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    order: list[str] = []
    for v in s["events"].values():
        for label in (v.values() if isinstance(v, dict) else [v]):
            if label not in order:
                order.append(label)
    found: dict[str, list[str]] = {}
    spend, runs = 0.0, 0
    spend_re = re.compile(s["spend_pattern"])
    only = re.compile(s["task_pattern"]) if s.get("task_pattern") else None  # the weekly digest's per-project runs
    for line in text.splitlines():
        parts = line.split(" ", 3)
        if len(parts) < 3:
            continue
        t = _local(parts[0])
        if not t or not (since <= t < now) or parts[1] not in s["events"]:
            continue
        ev, task, rest = s["events"][parts[1]], parts[2], parts[3] if len(parts) > 3 else ""
        for junk in s["task_strip"]:
            task = task.replace(junk, "")
        if only and not only.search(task):
            continue
        if isinstance(ev, dict):
            ev = next((label for start, label in ev.items() if rest.startswith(start)), None)
            if not ev:
                continue
        items = found.setdefault(ev, [])
        if task not in items:
            items.append(task)
        if parts[1] in s["spend_events"]:
            m = spend_re.search(rest)
            if m:
                spend += float(m.group(1))
                runs += 1
    lines = [s["line"].format(label=l, items=", ".join(found[l])) for l in order if l in found]
    if runs:
        lines.append(s["spend"].format(total=spend, runs=runs))
    return lines


def _git(s: dict, since, now, repo: Path, vault: Path) -> list[str]:
    where = repo if s["where"] == "repo" else vault
    c = conf.section("chatlog")
    try:
        out = subprocess.run([*c["git"], *s["args"], f"--since={since.isoformat(timespec='seconds')}"],
                             cwd=where, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=c["git_timeout_s"])
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode:
        return []
    skip = tuple(s["skip_prefixes"])
    lines = []
    for row in out.stdout.splitlines():
        bits = row.split("\t", 2)
        if len(bits) < 3:
            continue
        t = _local(bits[0])
        if not t or not (since <= t < now) or (skip and bits[2].startswith(skip)):
            continue
        lines.append(s["line"].format(hash=bits[1], subject=bits[2]))
    return lines[::-1]  # oldest first, like the other sections


def _pages(s: dict, since, now, repo: Path, vault: Path) -> list[str]:
    lo, hi = since.timestamp(), now.timestamp()
    seen, lines = set(), []
    for g in s["globs"]:
        for p in sorted(vault.glob(g)):
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if p.is_file() and lo <= m < hi and p not in seen:
                seen.add(p)
                lines.append(s["line"].format(stem=p.stem, path=p.relative_to(vault).as_posix()))
    return lines


def _field(text: str, name: str) -> str:
    """A task file's "Name: value" header line (Orchestra's task format)."""
    for l in text.splitlines():
        if l.startswith(name + ":"):
            return l.split(":", 1)[1].strip()
    return ""


def _title(p: Path) -> tuple[str, str]:
    text = p.read_text(encoding="utf-8", errors="replace")
    return next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), p.stem), text


def _queue(s: dict, since, now, repo: Path, vault: Path) -> list[str]:
    review = repo / s["review"]
    n = s["title_chars"]
    waiting, drafts = [], []
    for p in sorted((review / "queue").glob("*.md")):
        try:
            title, text = _title(p)
        except OSError:
            continue
        (waiting if _field(text, "Queue").lower() == s["auto"] else drafts).append(title[:n])
    parked = []
    for p in sorted((review / "parked").glob("*.md")):
        if p.name.count(".") == 1:  # <slug>.md; its .report.md / .review.md siblings aren't tasks
            try:
                parked.append(_title(p)[0][:n])
            except OSError:
                continue
    lines = []
    if waiting:
        shown = waiting[:s["titles_max"]]
        lines.append(s["waiting"].format(n=len(waiting), titles=s["titles_lead"] + s["titles_sep"].join(shown)))
    lines += [s["draft"].format(task=t) for t in drafts]
    lines += [s["parked"].format(task=t) for t in parked]
    return lines


KINDS = {"runner": _runner, "git": _git, "pages": _pages, "queue": _queue}


# -- the digest ------------------------------------------------------------
def build(since: dt.datetime, now: dt.datetime, repo: Path, vault: Path) -> tuple[str, list[str], int]:
    """(markdown body, titles of sections with lines, line count); body "" = nothing happened."""
    c = _c()
    room, cut = c["max_lines"], c["line_chars"]
    blocks, titles, active, count = [], [], False, 0
    for s in c["sections"]:
        lines = [l if len(l) <= cut else l[:cut - len(c["ellipsis"])] + c["ellipsis"] for l in KINDS[s["kind"]](s, since, now, repo, vault)]
        if not lines:
            continue
        active = active or bool(s.get("counts_as_activity"))
        keep = min(len(lines), c["section_max_lines"], room)
        if keep <= 0:
            break
        shown = lines[:keep]
        if keep < len(lines):
            shown.append(c["more"].format(n=len(lines) - keep))
        room -= keep
        count += keep
        titles.append(s["title"])
        blocks.append(c["section_heading"].format(title=s["title"]) + "\n\n" + "\n".join(shown))
    if not active:
        return "", [], 0
    return "\n\n".join(blocks), titles, count


def run(since_hours: float | None = None, dry: bool = False, repo: Path | None = None,
        vault: Path | None = None, now: dt.datetime | None = None, commit: bool = True) -> str:
    c = _c()
    repo = Path(repo) if repo else repo_root()
    vault = Path(vault) if vault else handoff.VAULT
    now = now or dt.datetime.now().replace(microsecond=0)
    if since_hours is not None:
        since = now - dt.timedelta(hours=since_hours)
    else:
        since = last_point(vault) or now - dt.timedelta(hours=c["first_run_hours"])
    label = since.strftime(c["since_format"])
    body, titles, count = build(since, now, repo, vault)
    if dry:
        return c["dry_header"] + "\n\n" + (body or c["nothing"].format(since=label))
    if not body:
        _save_point(vault, now)
        return c["nothing"].format(since=label)
    out = chatlog.save("atrium", body, vault=vault, now=now, commit=commit, since=label, lines=count,
                       sections=", ".join(titles))
    _save_point(vault, now)
    msg = c["saved"].format(note=out["note"])
    return msg + (f" (not committed: {out['error']})" if out["error"] else "")


# -- weekly project digests --------------------------------------------------
def _wc() -> dict | None:
    """digest.weekly, or None when an older config copy has no such block."""
    return _c().get("weekly")


def week_start(t: dt.datetime, c: dict) -> dt.datetime:
    """The start of the reporting week t falls in: week_start_weekday (0 = Monday) at
    day_start_hour, local time (before that hour it is still the day before)."""
    h = dt.timedelta(hours=c["day_start_hour"])
    d = (t - h).date()
    d -= dt.timedelta(days=(d.weekday() - c["week_start_weekday"]) % 7)
    return dt.datetime.combine(d, dt.time()) + h


def due_weeks(now: dt.datetime, c: dict) -> list[dt.datetime]:
    """The finished weeks to report, oldest first: the last catch_up_weeks before this one."""
    cur = week_start(now, c)
    return [cur - dt.timedelta(days=7 * k) for k in range(max(1, int(c["catch_up_weeks"])), 0, -1)]


def _week_id(start: dt.datetime) -> str:
    return start.date().isoformat()


def _wgit(repo: Path, args: list[str], g: dict) -> str | None:
    """git's output in repo, or None (no git, not a repo, a timeout, a failure). No inherited
    GIT_* (a lane's GIT_DIR would point the call at another repo), as board._git_commit."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(g.get("env") or {})
    try:
        r = subprocess.run([*g["argv"], "-C", str(repo), *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=g["timeout_s"], env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _no_commit(repo: Path, g: dict) -> bool:
    """repo is a git repo with no commit yet (git log fails there as it does without git)."""
    return _wgit(repo, ["rev-parse", "--git-dir"], g) is not None and \
        _wgit(repo, ["rev-parse", "-q", "--verify", "HEAD"], g) is None


def _keyed(items: list[dict]) -> dict:
    """Items by (title, how many of that title came before): a ticked item keeps its title."""
    out, seen = {}, {}
    for it in items:
        n = seen.get(it["title"], 0)
        seen[it["title"]] = n + 1
        out[(it["title"], n)] = it
    return out


def _history(p: dict, start: dt.datetime, end: dt.datetime, c: dict) -> dict:
    """The roadmap at the week's start and its versions committed in the week, from git:
    {before: items, versions: [(hash, items)] oldest first, why: "" or a words.history key}."""
    from . import board
    g = c["git"]
    out = {"before": [], "versions": [], "why": ""}
    if not p.get("repo"):
        return dict(out, why="no_repo")
    repo, path = board._path(p["repo"]), board._path(p["roadmap"])
    try:
        rel = path.resolve().relative_to(repo.resolve()).as_posix()
    except (ValueError, OSError):
        return dict(out, why="outside")
    log = _wgit(repo, ["log", f"-n{g['roadmap_scan']}", "--format=%H%x09%cI", "--", rel], g)
    if log is None:  # a repo with no commit yet fails git log too: that is not git failing
        return dict(out, why="uncommitted" if _no_commit(repo, g) else "git")
    rows = []
    for line in log.splitlines():
        h, _, when = line.partition("\t")
        t = _local(when) if when else None
        if t:
            rows.append((h, t))
    if not rows:
        return dict(out, why="uncommitted")
    parse = {**p, "path": p["roadmap"]}

    def items_at(h: str) -> list[dict] | None:
        text = _wgit(repo, ["show", f"{h}:{rel}"], g)
        return None if text is None else board.parse_roadmap(text.lstrip(chr(0xFEFF)), parse)

    before = next((h for h, t in rows if t < start), None)
    if before is None and len(rows) >= g["roadmap_scan"]:
        return dict(out, why="cut")  # older than the commits read: where the week began is not known
    week = [h for h, t in reversed(rows) if start <= t < end][-g["max_versions"]:]
    if before:
        got = items_at(before)
        if got is None:
            return dict(out, why="git")
        out["before"] = got
    for h in week:
        got = items_at(h)
        if got is None:
            return dict(out, why="git")
        out["versions"].append((h, got))
    return out


def _hash(h: str, p: dict, w: dict) -> str:
    """A commit as evidence: a link when the project has a commit_url, else its short hash."""
    short = h[:w["hash_chars"]]
    url = p.get("commit_url")
    return w["commit_link"].format(hash=short, url=url.format(hash=h)) if url else w["commit"].format(hash=short)


def _cut(s: str, n: int) -> str:
    ell = _c()["ellipsis"]
    return s if len(s) <= n else s[:n - len(ell)] + ell


def _roadmap_parts(p: dict, start, end, c: dict, w: dict) -> tuple[dict, bool, str]:
    """{section: lines} for completed / added / dropped / blockers / next, whether the
    roadmap changed in the week, and why its history is not known ("" = it is)."""
    from . import board
    hist = _history(p, start, end, c)
    n, ref = c["title_chars"], re.compile(c["commit_ref"])
    lines: dict[str, list[str]] = {k: [] for k in ("completed", "added", "dropped", "blockers", "next", "unknown")}

    def item(it: dict, ev: list[str]) -> str:
        return w["item"].format(title=_cut(it["title"], n),
                                evidence=(w["evidence_lead"] + w["evidence_join"].join(ev)) if ev else "")

    if hist["why"]:  # no history: what is open now is still worth telling, the changes are not
        end_items = board.read_roadmap({**p, "path": p["roadmap"]})["items"]
        lines["unknown"].append(w["history_none"].format(why=w["history"][hist["why"]]))
        changed = False
    else:
        before = _keyed(hist["before"])
        vers = [(h, _keyed(items)) for h, items in hist["versions"]]
        end_items = hist["versions"][-1][1] if vers else hist["before"]
        after = vers[-1][1] if vers else before
        done = c["done_status"]

        def first(test):
            return next((h for h, k in vers if test(k)), None)

        for k, it in after.items():
            if it["status"] == done and (k not in before or before[k]["status"] != done):
                ev = [w["ref"].format(hash=_hash(m.group("hash"), p, w)) for m in ref.finditer(it["text"])]
                tick = first(lambda v, k=k: k in v and v[k]["status"] == done)
                if tick:
                    ev.append(w["ticked"].format(hash=_hash(tick, p, w)))
                lines["completed"].append(item(it, ev))
            if k not in before:
                h = first(lambda v, k=k: k in v)
                lines["added"].append(item(it, [w["added_in"].format(hash=_hash(h, p, w))] if h else []))
        for k, it in before.items():
            if k not in after:
                h = first(lambda v, k=k: k not in v)
                lines["dropped"].append(item(it, [w["dropped_in"].format(hash=_hash(h, p, w))] if h else []))
        changed = bool(vers)
    lines["blockers"] = [item(it, []) for it in end_items if it["status"] == c["blocked_status"]]
    nxt = next((it for it in end_items if it["status"] == c["todo_status"]), None)
    lines["next"] = [item(nxt, [])] if nxt else [w["next_none"] if end_items else w["no_items"]]
    return lines, changed, hist["why"]


def _commit_lines(p: dict, start, end, c: dict, w: dict) -> list[str] | None:
    """The repo's commits in the week: a count line, then the oldest max_commits of them;
    None when git could not read them (an empty repo has none)."""
    from . import board
    if not p.get("repo"):
        return []
    pad = dt.timedelta(days=1)  # git's own date filter widened; the week is cut exactly here
    out = _wgit(board._path(p["repo"]), ["log", "--no-merges", "--format=%H%x09%cI%x09%s",
                                         f"--since={(start - pad).isoformat()}",
                                         f"--until={(end + pad).isoformat()}",
                                         *(["--", *p["commit_paths"]] if p.get("commit_paths") else [])], c["git"])
    if out is None:
        return [] if _no_commit(board._path(p["repo"]), c["git"]) else None
    skip = tuple(c["commit_skip_prefixes"])
    rows = []
    for line in out.splitlines():
        bits = line.split("\t", 2)
        if len(bits) < 3:
            continue
        t = _local(bits[1])
        if t and start <= t < end and not (skip and bits[2].startswith(skip)):
            rows.append((bits[0], bits[2]))
    if not rows:
        return []
    rows.reverse()  # oldest first, like the other sections
    m = c["max_commits"]
    shown = [w["commit_line"].format(hash=_hash(h, p, w), subject=_cut(s, c["title_chars"])) for h, s in rows[:m]]
    more = [_c()["more"].format(n=len(rows) - m)] if len(rows) > m else []
    return [w["commits_count"].format(n=len(rows))] + shown + more


def _loop_project(p: dict) -> tuple[dict | None, dict]:
    """The live.board.loop project the roadmap project's loop key names (None: none), and loop.cfg()."""
    from . import loop
    lc = loop.cfg()
    key = p.get("loop")
    lp = next((q for q in lc.get("projects") or [] if isinstance(q, dict) and q.get("key") == key), None)
    return (lp if key else None), lc


def loop_log(lp: dict, lc: dict) -> Path:
    from . import loop
    return loop._dir(lp, lc) / lc["log_file"]


def _loop_lines(p: dict, start, end, c: dict, w: dict) -> tuple[list[str], bool]:
    """The week's lines of the project's loop log (sessions, results, limits, stops), and
    whether the loop wrote anything that week. The log is read from its end, loop_lines at most."""
    from . import loop, snapshot
    lp, lc = _loop_project(p)
    if not lp:
        return [], False
    log = loop_log(lp, lc)
    try:
        tail = snapshot.tail(log, c["loop_lines"])
    except OSError:
        return [w["loop_missing"].format(path=log)], False
    evs = loop.events(tail.lines, lc)
    wk = [ev for ev in evs if start <= ev["at"] < end]
    lines, lw = [], c["loop"]
    sessions = [ev for ev in wk if ev["event"] == lc["session_event"]]
    if sessions:
        lines.append(w["loop_sessions"].format(n=len(sessions), items=len({ev.get("item") or "" for ev in sessions})))
    for result, label in lw["results"].items():
        n = sum(ev["event"] == lw["end_event"] and (ev.get("result") or "") == result for ev in wk)
        if n:
            lines.append(w["loop_count"].format(label=label, n=n))
    for event, label in lw["events"].items():
        n = sum(ev["event"] == event for ev in wk)
        if n:
            lines.append(w["loop_count"].format(label=label, n=n))
    if not tail.complete and (not evs or evs[0]["at"] >= start):
        lines.append(w["loop_partial"].format(n=c["loop_lines"]))
    return lines, bool(wk)


def _runner_section() -> dict | None:
    return next((s for s in _c()["sections"] if s["kind"] == "runner"), None)


def _orchestra_lines(p: dict, start, end, c: dict, repo: Path, vault: Path) -> list[str]:
    """Orchestra's runs in the week whose task matches the project's orchestra_tasks (none set: none)."""
    s, pat = _runner_section(), p.get("orchestra_tasks")
    if not pat or not s:
        return []
    return _runner({**s, "task_pattern": pat}, start, end, repo, vault)


def _link(name: str, path: Path, w: dict) -> str:
    try:
        return w["link"].format(name=name, uri=path.as_uri())
    except ValueError:  # not an absolute path
        return w["code"].format(name=name)


def project_week(p: dict, start: dt.datetime, repo: Path, vault: Path) -> tuple[str, bool, bool]:
    """(markdown body, active, unavailable) of one project's week [start, start + 7 days). p: a
    live.board.roadmaps project, with digest.weekly.projects[its key] laid over it. unavailable:
    a source that may come back (git failing on the roadmap history, retry_history, or on the
    commits) was not read, so a week that looks idle is not known to be idle."""
    from . import board
    c = _wc()
    w = c["words"]
    end = start + dt.timedelta(days=7)
    p = {**p, **(c["projects"].get(p.get("key")) or {})}
    parts, changed, why = _roadmap_parts(p, start, end, c, w)
    unavailable = why in c["retry_history"]
    commits = _commit_lines(p, start, end, c, w)
    if commits is None:
        parts["unknown"].append(w["commits_failed"])
        unavailable = True
    parts["commits"] = commits or []
    parts["loop"], ran = _loop_lines(p, start, end, c, w)
    parts["orchestra"] = _orchestra_lines(p, start, end, c, repo, vault)
    active = changed or bool(commits) or ran or bool(parts["orchestra"])
    ev = [w["ev_roadmap"].format(link=_link(p["roadmap"], board._path(p["roadmap"]), w))]
    if p.get("repo"):
        rp = board._path(p["repo"])
        ev.append(w["ev_repo"].format(link=_link(rp.resolve().name or p["repo"], rp, w)))
    lp, lc = _loop_project(p)
    if lp:
        ev.append(w["ev_loop"].format(link=_link(lc["log_file"], loop_log(lp, lc), w)))
    s = _runner_section()
    if parts["orchestra"] and s:
        ev.append(w["ev_runner"].format(link=_link(s["log"], repo / s["log"], w)))
    parts["evidence"] = ev
    if not active:
        parts = {k: v for k, v in parts.items() if k in c["idle_sections"]}
        parts["idle"] = [w["idle"]]
    blocks = [w["marker"].format(key=p.get("key", ""), week=_week_id(start))]
    for name in c["order"]:
        lines = parts.get(name) or []
        if not lines:
            continue
        shown = lines[:c["section_max_lines"]]
        if len(lines) > len(shown):
            shown.append(_c()["more"].format(n=len(lines) - len(shown)))
        blocks.append(w["section_heading"].format(title=w["titles"][name]) + "\n\n" + "\n".join(shown))
    return "\n\n".join(blocks), active, unavailable


def _wstate_path(vault: Path) -> Path:
    return vault / _wc()["state_file"]


def _wstate(vault: Path) -> dict:
    """{"done": {project key: {week id: "written" | "idle"}}}; an unreadable file reads as empty
    (the marker in the chat notes since the week began still keeps a written entry from being
    written twice, on any day)."""
    try:
        data = json.loads(_wstate_path(vault).read_text(encoding="utf-8"))
        return data if isinstance(data.get("done"), dict) else {"done": {}}
    except (OSError, ValueError, AttributeError):
        return {"done": {}}


def _save_wstate(vault: Path, state: dict, now: dt.datetime) -> None:
    c = _wc()
    keep = (week_start(now, c) - dt.timedelta(days=7 * c["keep_weeks"])).date().isoformat()
    state["done"] = {k: {wk: v for wk, v in weeks.items() if wk >= keep}
                     for k, weeks in state["done"].items() if isinstance(weeks, dict)}
    p = _wstate_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def _lock(vault: Path) -> Path | None:
    """An exclusive lock file next to the state, or None: another run holds it. One older than
    lock_stale_s is a run that died holding it, and is taken over."""
    p = _wstate_path(vault).with_suffix(_wc()["lock_suffix"])
    p.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(max(1, int(_wc()["lock_attempts"]))):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - p.stat().st_mtime <= _wc()["lock_stale_s"]:
                    return None
                p.unlink()
            except OSError:
                return None
            continue
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return p
    return None


def _note_days(start: dt.datetime, now: dt.datetime, explicit: bool) -> list[str]:
    """The dates whose chat note may hold the entry for the week starting at start, newest first:
    every day from the week's first through today (a scheduled run writes it on any day while the
    week is due, and a --week run may have written it before that). explicit (a --week run, which
    reports the week written or not before): today's note only, so it is not written twice there."""
    today = now.date()
    first = today if explicit else min(start.date(), today)
    return [(today - dt.timedelta(days=k)).isoformat() for k in range((today - first).days + 1)]


def _in_note(vault: Path, days: list[str], marker: str, seen: dict) -> str | None:
    """The date of the chat note that already holds the entry (a run that wrote it but lost its
    state), or None. Only the chat notes of those days are read; seen caches their text per run."""
    for d in days:
        if d not in seen:
            try:
                # errors="replace": a stray byte in a day's note must not stop every digest that day
                seen[d] = chatlog.note_path(vault, d).read_text(encoding="utf-8", errors="replace")
            except OSError:
                seen[d] = ""
        if marker in seen[d]:
            return d
    return None


def weekly(dry: bool = False, repo: Path | None = None, vault: Path | None = None,
           now: dt.datetime | None = None, commit: bool = True, week: dt.date | None = None) -> str:
    """Write each due project/week entry once (digest.weekly). week: report the week that date
    falls in, written or not before, instead of the due ones. dry: say what would be written."""
    from . import board
    c = _wc()
    if not c or not c.get("on"):
        return (c or {}).get("words", {}).get("off", "weekly digests: off (digest.weekly)")
    w = c["words"]
    repo = Path(repo) if repo else repo_root()
    vault = Path(vault) if vault else handoff.VAULT
    now = now or dt.datetime.now().replace(microsecond=0)
    weeks = [week_start(dt.datetime.combine(week, dt.time(12)), c)] if week else due_weeks(now, c)
    projects = [p for p in board.roadmaps_cfg().get("projects") or [] if isinstance(p, dict) and p.get("roadmap")]
    held = None if dry else _lock(vault)
    if not dry and held is None:
        return w["busy"]
    msgs = [w["dry_header"]] if dry else []
    try:
        state, seen = _wstate(vault), {}
        for start in weeks:
            wid = _week_id(start)
            days = _note_days(start, now, bool(week))
            for p in projects:
                key = p.get("key") or p.get("name", "")
                said = dict(project=p.get("name", key), week=start.strftime(c["week_format"]), week_id=wid)
                if not week and wid in state["done"].get(key, {}):
                    continue
                try:
                    body, active, unavailable = project_week(p, start, repo, vault)
                except Exception as exc:  # noqa: BLE001 -- one project's failure is its own line; the next hour tries again
                    msgs.append(w["failed"].format(why=f"{type(exc).__name__}: {exc}", **said))
                    continue
                if dry:
                    msgs.append(w["heading_dry"].format(**said) + "\n\n" + body)
                    continue
                found = _in_note(vault, days, w["marker"].format(key=key, week=wid), seen)
                if found:
                    msgs.append(w["already"].format(date=found, **said))
                    what = "written"
                elif not active and unavailable:  # not known to be idle: nothing recorded, the next hour tries again
                    msgs.append(w["unavailable"].format(**said))
                    continue
                elif not active and not c["write_idle"]:
                    msgs.append(w["idle_skip"].format(**said))
                    what = "idle"
                else:
                    try:  # chatlog's never_write guard (ValueError) is the config's mistake: it is raised
                        out = chatlog.save("weekly", body, vault=vault, now=now, commit=commit, **said)
                    except OSError as exc:
                        msgs.append(w["failed"].format(why=f"{type(exc).__name__}: {exc}", **said))
                        continue
                    msgs.append(w["saved"].format(note=out["note"], **said)
                                + (w["not_committed"].format(error=out["error"]) if out["error"] else ""))
                    seen.pop(now.date().isoformat(), None)  # that note changed: read it again if asked
                    what = "written"
                state["done"].setdefault(key, {})[wid] = what
                _save_wstate(vault, state, now)
    finally:
        if held:
            try:
                held.unlink()
            except OSError:
                pass
    return (w["dry_join"] if dry else "\n").join(msgs) if msgs else w["none_due"].format(
        weeks=", ".join(s.strftime(c["week_format"]) for s in weeks))


# -- the autopilot's night, in the morning --------------------------------
def _task_file(review: Path, slug: str) -> tuple[Path | None, Path | None]:
    """(the task file, its report) wherever the runner moved it: queue, parked or an archive day folder."""
    for d in [review / "queue", review / "parked"] + sorted((review / "archive").glob("*"), reverse=True):
        p = d / f"{slug}.md"
        if p.is_file():
            r = d / f"{slug}.report.md"
            return p, r if r.is_file() else None
    return None, None


def morning_lines(entries: list, review: Path, m: dict) -> list[str]:
    """One line per task the planner wrote: title, source, where, why, and the result so far."""
    out = []
    for e in entries:
        slug = str(e.get("slug") or "")
        task, report = _task_file(review, slug) if slug else (None, None)
        title = slug
        if task is not None:
            title = next((l[2:].strip() for l in task.read_text(encoding="utf-8", errors="replace").splitlines()
                          if l.startswith("# ")), slug)
        r = m["results"]
        if report is not None:
            first = (report.read_text(encoding="utf-8", errors="replace").strip().splitlines() or [""])[0]
            result = r["report"].format(result=first.strip())
        elif e.get("spec") == "waiting":
            result = r["waiting"]
        elif task is not None and task.parent.name == "queue":
            result = r["queued"] if e.get("auto") else r["draft"]
        else:
            result = r["running"]
        line = m["line"].format(title=title, source=e.get("source", "?"), where=e.get("origin", "?"),
                                why=e.get("why", "?"), result=result)
        out.append(_cut(line, int(m["line_chars"])))
    return out[: int(m["max_lines"])]


def morning(dry: bool = False, repo: Path | None = None, vault: Path | None = None,
            now: dt.datetime | None = None, commit: bool = True) -> str:
    """After a night with idle refills, one short section in today's chat note (digest.morning):
    what Orchestra's autopilot picked, from where, why, and the result. Written once a day."""
    m = _c().get("morning") or {}
    w = m.get("words") or {}
    if not m.get("on"):
        return w.get("off", "autopilot overnight: off")
    repo = Path(repo) if repo else repo_root()
    vault = Path(vault) if vault else handoff.VAULT
    now = now or dt.datetime.now().replace(microsecond=0)
    end_h = int(m["night_end_hour"])
    if now.hour < end_h:
        return w["early"].format(hour=end_h)
    today = now.date().isoformat()
    marker = m["marker"].format(date=today)
    if not dry and _in_note(vault, [today], marker, {}):
        return w["already"].format(date=today)
    start = dt.datetime.combine(now.date() - dt.timedelta(days=1), dt.time(int(m["night_start_hour"])))
    end = dt.datetime.combine(now.date(), dt.time(end_h))
    review = repo / m["review"]
    try:
        ledger = json.loads((review / m["ledger"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ledger = {}
    entries = [e for e in (ledger.get("entries") or []) if isinstance(e, dict) and e.get("status") == "created"
               and start.isoformat() <= str(e.get("at", "")) < end.isoformat()]
    if not entries:
        return w["none"]
    body = marker + "\n\n" + "\n".join(morning_lines(entries, review, m))
    if dry:
        return w["dry_header"] + "\n\n" + body
    out = chatlog.save("autopilot_morning", body, vault=vault, now=now, commit=commit, n=len(entries))
    return w["saved"].format(note=out["note"]) + (w["not_committed"].format(error=out["error"]) if out["error"] else "")
