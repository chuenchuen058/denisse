"""The Projects card (hot.md) and the roadmaps card: each project's roadmap,
last commit and working-tree status: part of the board, kept out of atrium/board.py, which
re-exports every name here, so board.<name> works too.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.
_git_commit, _git_status, read_roadmap are called as B.<name> even in here, for the same reason.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import time
from pathlib import Path

from . import conf, snapshot


def _projects(x: dict) -> str:
    c = B._b()["projects"]
    lead = re.compile(c["lead_pattern"])
    skip = tuple(s.upper() for s in c["skip"])
    rows = []
    for t in B._hot_bullets(c["note"], c["section"]):
        if not t or t.upper().startswith(skip) or snapshot.done_line(t):  # struck through = finished
            continue
        m = lead.match(t)
        who, text = (m.group("who") or "", m.group("text")) if m else ("", t)
        try:
            day = B.dt.date.fromisoformat(m.group("date")) if m and m.group("date") else None
        except ValueError:
            day = None
        rows.append((day, who, text))
    if c.get("newest_first"):  # dated lines newest first, undated after them, each in the note's order
        rows.sort(key=lambda r: (r[0] is None, -r[0].toordinal() if r[0] else 0))
    items = [f'<li><b>{B.e(who)}</b><span>{B.e(B._cut(text, c["item_chars"]))}</span>'
             + (f'<span class="why">{B.e(day.strftime(c["date_format"]))}</span>' if day and c.get("date_format") else "")
             + '</li>' for day, who, text in rows[:c["max"]]]
    return f'<ul>{"".join(items)}</ul>' if items else B._none(x["words"])


def read_roadmap(g: dict) -> dict:
    """A project's ROADMAP.md checklist (`- [x]` done, `- [!]` blocked, `- [ ]` to do) as
    {items: [{title, status, text}], error, why}: error None, "missing" (no such file) or
    "unreadable" (it could not be opened or decoded; why says how, with no file text). The path goes
    through _path (~ and %VARS%, relative = this checkout); it is decoded as g's encoding / errors
    (roadmaps.parse: utf-8-sig drops the BOM Windows editors write, which kept a first-line item from
    matching), and CRLF / lone CR read as LF. Which item is being built
    is not read here: it is what a running loop's session says it is on (roadmap_activity)."""
    out = {"items": [], "error": None, "why": ""}
    rc = roadmaps_cfg()
    g, w = {**rc["parse"], **g}, rc["words"]  # a group without its own decoding keys reads as the card's
    enc = g["encoding"]
    try:
        raw = B._path(g["path"]).read_bytes()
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
    return B.read_roadmap(g)["items"]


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
    when = B._when(st["until"], now, lc["time_today"], lc["time_other"]) if st.get("until") else ""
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


# -- projects: one row per roadmap (config "roadmaps") -------------------------------
# the blocks laid key by key (conf.overlay); the working-tree summary's own blocks too
ROADMAPS_KEYS = ("words", "git", "parse", "work", "work.words", "work.class", "work.codes")


def roadmaps_cfg() -> dict:
    """ "live" -> "board" -> "roadmaps": config.json's keys laid over atrium/config_defaults.json
    (ROADMAPS_KEYS key by key), so a config copy older than the card still serves."""
    return conf.layered(("live", "board", "roadmaps"), ("live", "board", "roadmaps"), ROADMAPS_KEYS)


def project_files() -> list[Path]:
    """What live.fingerprint() watches for the Projects card: each roadmap, and each repo's head
    file (it changes with every commit). Stat only, by the caller."""
    c = roadmaps_cfg()
    out = []
    wk = c.get("work") or {}
    for p in c.get("projects") or []:
        if not isinstance(p, dict):  # a broken entry is its own row's line (_roadmaps), not the end of the watch
            continue
        if p.get("roadmap"):
            out.append(B._path(p["roadmap"]))
        if p.get("repo"):
            out.append(B._path(p["repo"]) / c["git"]["head_file"])
            if wk.get("on"):  # staging or a commit moves the index: the work line redraws at once
                out += [B._path(p["repo"]) / f for f in wk.get("watch") or []]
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
        when = B.dt.datetime.fromtimestamp(int(stamp))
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
    for k in [k for k in B._cache if k.startswith(mine) and k != key]:
        B._cache.pop(k, None)  # the head moved: the older answer is never asked for again
    return B._cached(key, g["cache_s"], lambda: B._git_commit(repo, g))


# -- work awaiting review: the repo's working tree (ROADMAP 'Show work awaiting review') --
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
        return {"error": True, "why": wk["words"]["why_git"].format(rc=r.returncode, said=B._cut(line, wk["said_chars"]))}
    return parse_status(r.stdout)


_work_due: dict[str, float] = {}  # work_status key -> the monotonic time its deferred read is owed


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
    hit = B._cache.get(key)
    age = time.monotonic() - hit[0] if hit else None
    if hit and age < wk["min_s"] and hit[1][0] != marks:
        # moved too soon after the last read: the old answer now, and a read owed at hit + min_s.
        # The Hub has already taken the new fingerprint, so without this nothing asks again until
        # its refresh_s; work_due() tells it when.
        _work_due[key] = hit[0] + wk["min_s"]
        return hit[1][1]
    if hit and (age < wk["min_s"] or (hit[1][0] == marks and age < wk["cache_s"])):
        return hit[1][1]
    value = B._git_status(repo, list(paths or []), g, wk)
    B._cache[key] = (time.monotonic(), (marks, value))
    _work_due.pop(key, None)
    return value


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
    st = work_status(B._path(p["repo"]), paths)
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
    body = ("".join(f'<div class="lg"><span class="t">{B.e(state(f))}</span>'
                    f'<span class="x">{B.e(B._cut(f["path"], wk["path_chars"]))}</span></div>' for f in listed)
            + (f'<div class="none">{B.e(c["words"]["more"].format(n=len(files) - len(listed)))}</div>'
               if len(files) > len(listed) else ""))
    head = w["list_head"].format(n=len(files))
    if "changes" in (B.folds("lists") or []):
        return line, B.fold(f'roadmap:{p.get("key") or p["name"]}:changes', head, body)
    return line, f'<div class="mh">{B.e(head)}</div>' + body


def _project_line(key: str, text: str, why: str = "", cls: str = "") -> str:
    return (f'<div class="pl"><span class="k">{B.e(key)}</span><span class="x">{B.e(text)}</span>'
            + (f'<span class="why {B.e(cls)}">{B.e(why)}</span>' if why else "") + '</div>')


def project_row(p: dict, c: dict, x: dict) -> str:
    """One project: its name, a bar (done of total), what is being built now, the last commit; and,
    hidden until the row is clicked (app.js, by data-open), its up next / blocked / done lists."""
    w = c["words"]
    read = B.read_roadmap({**c["parse"], **p, "path": p["roadmap"]})
    items = read["items"]
    style = f' style="--c:{B.e(B._colour(p.get("colour") or c["colour"], x))}"'
    name = f'<b class="pn">{B.e(p["name"])}</b>'
    commit = ""
    if p.get("repo"):
        got = last_commit(B._path(p["repo"]))
        commit = (_project_line(w["commit"], B._cut(got["subject"], c["commit_chars"]),
                                B._when(got["when"], x["now"], c["time_today"], c["time_other"])) if got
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
        opens = f' data-open="{B.e("roadmap:" + str(p.get("key") or p["name"]))}"' if changes else ""
        return (f'<div class="proj"{opens}{style}><div class="ph">{name}</div>'
                f'<div class="none cant">{B.e(roadmap_problem(read, p["roadmap"]))}</div>{commit}'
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
                            B._cut(items[shown]["title"], c["item_chars"]), flag, "bad")
    else:
        now = _project_line(w["all_done"] if done == total else w["none_open"], "", flag, "bad")
    if act["mode"] in ("idle", "unknown"):  # the loop's state, and why no item is claimed
        now += _project_line(w["loop"], act["label"], act["why"], (c.get("activity_class") or {}).get(act["mode"], ""))
    blocks = []
    folded = B.folds("lists") or []  # the lists (by status) that fold away in the compact view
    for l in c["lists"]:
        rows = [r for i, r in enumerate(items) if r["status"] == l["status"] and i != shown]
        if not rows:
            continue
        if l.get("newest_first"):
            rows.reverse()
        listed = rows[:l["max"]]  # not `shown`: that still holds the row's item for a later list
        more = len(rows) - len(listed)
        head = w["list_head"].format(label=l["label"], n=len(rows))
        body = ("".join(f'<div class="lg"><span class="x">{B.e(B._cut(r["title"], c["item_chars"]))}</span></div>'
                        for r in listed)
                + (f'<div class="none">{B.e(w["more"].format(n=more))}</div>' if more > 0 else ""))
        if l["status"] in folded:
            blocks.append(B.fold(f'roadmap:{p.get("key") or p["name"]}:{l["status"]}', head, body))
        else:
            blocks.append(f'<div class="mh">{B.e(head)}</div>' + body)
    if changes:  # the working tree's changed files, after the roadmap's lists
        blocks.append(changes)
    opens = f' data-open="{B.e("roadmap:" + str(p.get("key") or p["name"]))}"' if blocks else ""
    return (f'<div class="proj"{opens}{style}><div class="ph">{name}'
            f'<div class="bar"><i style="width:{pct}%"></i></div>'
            f'<span class="cd">{B.e(w["progress"].format(done=done, total=total, pct=pct))}</span></div>'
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
            rows.append(f'<div class="proj"><div class="ph"><b class="pn">{B.e(name)}</b></div>'
                        f'<div class="none cant">{B.e(why)}</div></div>')
    return "".join(rows) or f'<div class="none">{B.e(c["words"]["none"])}</div>'


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
