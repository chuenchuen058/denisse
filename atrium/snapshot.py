"""Write the hub's snapshot: small JSON tables the Atrium Hub page shows.

    .venv\\Scripts\\python.exe -m atrium snapshot [--out DIR]
Reads only local state (Orchestra's .review, the vault, a few CLI login files) and
writes eleven tables (agents, tasks, waiting, log, learner, spend, running, usage,
outputs, activity, study; default folder <repo>/.review/hub). Nothing personal beyond what
the vault already holds. Every limit, path, label and sentence lives in
atrium/config.json ("snapshot"), read at call time.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from typing import NamedTuple

from . import conf, handoff
from .context import _read, _section, _bullets

REPO = Path(__file__).resolve().parent.parent
REVIEW = REPO / conf.section("snapshot")["paths"]["review"]
HOME = Path.home()


def _c() -> dict:
    return conf.section("snapshot")


# -- reads, cached on what the file is ----------------------------------------------
# The live page rebuilds every few seconds while anything changes, and uncached a rebuild reads
# every task file (~600) twice and parses the 1.4 MB state.json four times (15 Nov 2026). A file's text
# is kept against its (mtime, size); a JSON file's parse against its bytes, so a rewrite inside
# one clock tick is still seen. Callers treat what these return as read-only.
_texts: dict[str, tuple[tuple, str]] = {}
_jsons: dict[str, tuple[bytes, object]] = {}


def _key(p: Path) -> tuple:
    s = p.stat()
    return s.st_mtime_ns, s.st_size


def read_text(p: Path) -> str:
    """p's text (utf-8, undecodable bytes replaced), re-read only when its mtime or size moved.
    OSError as Path.read_text."""
    key = _key(p)
    hit = _texts.get(str(p))
    if hit and hit[0] == key:
        return hit[1]
    text = p.read_text(encoding="utf-8", errors="replace")
    _texts[str(p)] = (key, text)
    return text


def read_json(p: Path) -> tuple[object, str]:
    """(parsed, "") or (None, why): why is "missing", "unreadable", "bad_json" (the words for
    each: live board sources.why). Parsed again only when the bytes changed."""
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unreadable"
    hit = _jsons.get(str(p))
    if hit and hit[0] == raw:
        return hit[1], ""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return None, "bad_json"
    _jsons[str(p)] = (raw, data)
    return data, ""


def read_state() -> tuple[dict, str]:
    """The runner's state.json and what is wrong with it ("" when nothing: the why words of
    read_json, or "not_object"). Unreadable reads as an empty state."""
    data, why = read_json(REVIEW / "state.json")
    if not why and not isinstance(data, dict):
        why = "not_object"
    return (data if not why else {"tasks": {}, "days": {}}), why


# -- the ends of growing logs ---------------------------------------------------------
# A whole-file read would make every append cost the next build, held under live.Hub.get's lock,
# a read of all of it (runner.log was 0.8 MB on 20 Nov 2026). So only the end is read, backwards in
# chunk_bytes steps, never more than max_bytes, and only the lines asked for are kept, for at
# most cache_files files (config snapshot.tail, defaults atrium/config_defaults.json).
_BREAK = re.compile(rb"\r\n|\r|\n")


class Tail(NamedTuple):
    lines: list[str]  # the last lines found, oldest first; never a line whose start was not read
    complete: bool    # all n lines were found, or the whole file was read
    read: int         # bytes read for this answer (0: kept from an earlier read)
    window: int       # bytes of the file's end the answer covers


def tail_cfg() -> dict:
    """config.json snapshot.tail over config_defaults.json snapshot.tail, so an older config copy
    still bounds its reads."""
    return conf.layered(("snapshot", "tail"), ("snapshot", "tail"), ())


_tail_cache: "OrderedDict[tuple, tuple[tuple, Tail]]" = OrderedDict()
_tails: "OrderedDict[tuple, tuple[tuple, str]]" = OrderedDict()


def _ident(s: os.stat_result) -> tuple:
    """What a file is, as far as its end goes: a rotated log (a new file at the path: another
    inode), a truncated one (smaller) and an appended one (larger, newer) each read again."""
    return s.st_ino, s.st_dev, s.st_mtime_ns, s.st_size


def _keep(cache: OrderedDict, key, value, most: int) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > max(0, most):
        cache.popitem(last=False)


class _Moved(Exception):
    """The file got shorter while its end was being read (truncated, or rotated in place)."""

    def __init__(self, got: int):
        super().__init__(got)
        self.got = got


def _read_end(f, size: int, n: int, chunk: int, cap: int) -> tuple[bytes, int, int, int]:
    """(whole lines, where the window starts, bytes read, window bytes) from the end of f's
    first size bytes: backwards in chunk steps until n whole lines are in, the start is reached
    or cap bytes are held. A window that starts inside a line loses that line's end (the byte
    before the window says whether it does)."""
    pos, buf, got = size, b"", 0
    while pos > 0 and len(buf) < cap:
        step = min(chunk, pos, cap - len(buf))
        f.seek(pos - step)
        part = f.read(step)
        got += len(part)
        if len(part) != step:
            raise _Moved(got)
        pos, buf = pos - step, part + buf
        # n whole lines need n breaks before the last line's end (a final break ends that line)
        if len(_BREAK.findall(buf)) - buf.endswith((b"\n", b"\r")) >= n:
            break
    window = len(buf)
    if pos > 0:
        f.seek(pos - 1)
        before = f.read(1)
        got += len(before)
        if len(before) != 1:
            raise _Moved(got)
        if not (before == b"\n" or (before == b"\r" and not buf.startswith(b"\n"))):
            m = _BREAK.search(buf)  # the end of a line that starts before the window
            buf = buf[m.end():] if m else b""
    return buf, pos, got, window


def tail(p: Path, n: int) -> Tail:
    """The last n lines of p (a growing log), read from its end only (config snapshot.tail):
    complete False when max_bytes held fewer than n whole lines and the file goes on before
    them, so a caller can say so instead of passing the rest off as all of it. A line cut by
    the window's start is left out, never shown as whole; decoding starts after a line break,
    so a UTF-8 character is never split. Kept against the file's identity, mtime and size.
    OSError as open()."""
    if n <= 0:
        return Tail([], True, 0, 0)
    c = tail_cfg()
    chunk, cap = max(1, int(c["chunk_bytes"])), max(1, int(c["max_bytes"]))
    at = (str(p), n)
    read = 0
    for _ in range(max(0, int(c["retries"])) + 1):
        with open(p, "rb") as f:
            key = _ident(os.fstat(f.fileno()))  # the size read up to: a later append waits for the next look
            hit = _tail_cache.get(at)
            if hit and hit[0] == key:
                _tail_cache.move_to_end(at)
                return hit[1]._replace(read=0)
            try:
                buf, pos, got, window = _read_end(f, key[3], n, chunk, cap)
            except _Moved as moved:
                read += moved.got
                continue
        read += got
        break
    else:  # it kept getting shorter under every read: nothing passed off as its end
        return Tail([], False, read, 0)
    lines = buf.decode(c["encoding"], errors=c["errors"]).splitlines()
    out = Tail(lines[-n:], pos == 0 or len(lines) >= n, read, window)
    _keep(_tail_cache, at, (key, out._replace(read=0)), int(c["cache_files"]))
    return out


def tail_lines(p: Path, n: int) -> list[str]:
    """The last n lines of p (a growing log), [] when it can't be read. tail() for whether
    they are all n."""
    try:
        return tail(p, n).lines
    except OSError:
        return []


def tail_chars(p: Path, n: int) -> str:
    """The last n characters of p (up to 4 bytes each read from the end, not the whole log),
    kept against its identity, mtime and size, for at most snapshot.tail cache_files files.
    OSError as open()."""
    c = tail_cfg()
    at = (str(p), n)
    with open(p, "rb") as f:
        key = _ident(os.fstat(f.fileno()))
        hit = _tails.get(at)
        if hit and hit[0] == key:
            _tails.move_to_end(at)
            return hit[1]
        f.seek(max(0, key[3] - 4 * n))
        text = f.read(4 * n).decode(c["encoding"], errors="replace")[-n:]
    _keep(_tails, at, (key, text), int(c["cache_files"]))
    return text


def _title(p: Path, default: str) -> str:
    """A task file's "# " heading (the task file format), else default."""
    return next((l[2:].strip() for l in read_text(p).splitlines() if l.startswith("# ")), default)


def _denisse_models() -> str:
    """The chat and Whisper models Denisse is configured to use (config.json, with the
    DENISSE_MODEL / DENISSE_WHISPER_MODEL overrides), never a guessed name."""
    c = _c()
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    try:
        import model_config
        return c["models"].format(chat=model_config.model('chat'), whisper=model_config.model('whisper'))
    except (ImportError, OSError, ValueError, KeyError) as exc:
        return c["models_unreadable"].format(error=type(exc).__name__)


def _task_rows() -> list[dict]:
    c = _c()
    n, dflt = c["title_chars"], c["task_defaults"]
    state = _state()
    rows = []
    # The lane the runner picked at dispatch (orchestra lane_pick.py writes these header names,
    # orchestra config lane_pick_headers) is the lane shown; the header's own Lane: is lane_asked.
    heads = _config().get("lane_pick_headers") or {}

    def header(text: str, name) -> str:
        m = re.search(rf"^{re.escape(name)}:\s*(.*?)\s*$", text, re.M | re.I) if name else None
        return m.group(1) if m else ""

    def add(p: Path, where: str):
        text = read_text(p)
        title = _title(p, p.stem)
        f = dict(re.findall(r"^(Queue|Kind|Lane|Priority):\s*(\S+)", text, re.M))
        ts = (state.get("tasks") or {}).get(p.stem) or {}
        status = where if where != "queue" else ("draft" if f.get("Queue", "").lower() != "auto" else "queued")
        asked = f.get("Lane", dflt["lane"])
        picked = header(text, heads.get("picked"))
        rows.append({"task": title[:n], "status": status, "priority": f.get("Priority", dflt["priority"]),
                     "lane": picked or asked, "lane_asked": asked, "pick_why": header(text, heads.get("why")),
                     "attempts": ts.get("attempts", 0),
                     # the repo it works in (orchestra config repo_header; "" = this repo)
                     "repo": header(text, _config().get("repo_header")),
                     "last_result": ts.get("last_result") or "", "id": p.stem})

    for p in sorted((REVIEW / "queue").glob("*.md")):
        if is_task_file(p):
            add(p, "queue")
    for p in sorted((REVIEW / "parked").glob("*.md")):
        if is_task_file(p):
            add(p, "parked")
    days = sorted((REVIEW / "archive").glob("*"))[-c["archive_days"]:] if (REVIEW / "archive").is_dir() else []
    for d in days:
        for p in sorted(d.glob("*.md")):
            if is_task_file(p):
                add(p, "done")
    return rows


def is_task_file(p: Path) -> bool:
    """A task file, not one of its side files (<slug>.report.md, <slug>.review.md, ...: config
    snapshot task_side_suffixes), which share its folder and its .md ending."""
    return not p.name.endswith(tuple(_c()["task_side_suffixes"]))


def done_line(text: str) -> bool:
    """A bullet that is done: struck through (it opens with one of waiting.struck_open) or
    matching one of waiting.done_markers (case-insensitive; one that does not compile is ignored)."""
    w = _c()["waiting"]
    t = re.sub(r"^\s*[-*]\s*", "", text).strip()
    if any(t.startswith(s) for s in w["struck_open"]):
        return True
    for pat in w["done_markers"]:
        try:
            if re.search(pat, t, re.I):
                return True
        except re.error:
            continue
    return False


def _probe(spec: dict, timeout: float, unknown: str) -> str:
    """Run spec["command"]: spec["yes"] if it worked (and its output names spec["image"],
    when one is given), else spec["no"]; `unknown` if it couldn't run at all."""
    try:
        q = subprocess.run(spec["command"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        ok = spec["image"] in q.stdout if spec.get("image") else q.returncode == 0
        return spec["yes"] if ok else spec["no"]
    except (OSError, subprocess.SubprocessError):
        return unknown


def _agents() -> list[dict]:
    c = _c()
    live = {"schedule": _probe(c["schedule"], c["probe_timeout_s"], c["unknown"]),
            "tray": _probe(c["tray"], c["probe_timeout_s"], c["unknown"])}
    rows = []
    for a in c["agents"]:
        status = a["status"].format(**live)
        if a.get("login_file") and not (HOME / a["login_file"]).exists():
            status = a["missing"]
        role = a["role"].format(models=_denisse_models()) if "{models}" in a["role"] else a["role"]
        rows.append({"agent": a["agent"], "status": status, "role": role})
    return rows


def waiting_items(tasks: list[dict]) -> list[dict]:
    """What waits on Chuen, each tagged with its kind ("note" = the vault's list, "draft",
    "parked"): the hub's waiting table without the tag, and the live page's Needs you."""
    w = _c()["waiting"]
    skip = {s.upper() for s in w["skip"]}
    rows = []
    for l in _bullets(_section(_read(w["from"]), w["section"])).splitlines():
        t = re.sub(r"^\s*[-*]\s*", "", l).strip()
        if t and t.upper() not in skip and not done_line(t):
            row = {"item": t[:w["item_chars"]], "from": w["from"], "kind": "note"}
            m = re.match(w["limit_line"], t, re.I)
            if m:  # aftercare's "Lane codex limited until 2026-11-11 12:08": gone once it lifts
                until = _local_dt(m.group(1))
                if until and until <= dt.datetime.now():
                    continue
                if until:
                    row["until"] = _iso_local(until)
            rows.append(row)
    for t in tasks:
        if t["status"] == "draft":
            rows.append({"item": w["draft"].format(task=t["task"]), "from": w["orchestra"], "kind": "draft"})
        if t["status"] == "parked":
            reason, problem = parked_reason(t, w)
            row = {"item": w["parked"].format(task=t.get("task", ""), reason=reason[:w["reason_chars"]]),
                   "from": w["orchestra"], "kind": "parked", "task": t.get("task", ""), "reason": reason}
            if problem:
                row["reason_problem"] = problem
            rows.append(row)
    return rows


def parked_reason(t: dict, w: dict) -> tuple[str, str]:
    """(reason, problem) for one parked task, from its why file's first line with text (the
    stamp before it cut off). No file = parked_default and no problem. A file that is empty,
    not text in reason_encoding, unreadable or gone between the look and the read gives that
    case's words in reason_unavailable and its key as the problem: one bad file costs only
    its own reason, never the list."""
    gone = w["reason_unavailable"]
    try:
        why = REVIEW / w["why_file"].format(id=t["id"])
        if not why.exists():
            return w["parked_default"], ""
        text = why.read_bytes().decode(w["reason_encoding"], w["reason_errors"])
    except FileNotFoundError:
        return gone["gone"], "gone"
    except UnicodeDecodeError:
        return gone["undecodable"].format(encoding=w["reason_encoding"]), "undecodable"
    except Exception as exc:  # noqa: BLE001 -- a folder where the file was, no access, a bad id
        return gone["unreadable"].format(why=type(exc).__name__), "unreadable"
    for line in re.sub(w["reason_stamp"], "", text, count=1).splitlines():
        if line.strip():
            return line.strip(), ""
    return gone["empty"], "empty"


def _waiting(tasks: list[dict]) -> list[dict]:
    rows = [{"item": r["item"], "from": r["from"], "until": r.get("until", "")} for r in waiting_items(tasks)]
    for i, r in enumerate(rows):
        r["n"] = i + 1
    return rows


def _log() -> list[dict]:
    n = _c()["log_chars"]
    try:
        text = handoff.path().read_text(encoding="utf-8")
    except OSError:
        text = ""
    rows = []
    for l in text.splitlines():  # the handoff line format, "- HH:MM [agent] text"
        m = re.match(r"^\s*-\s*(\d{1,2}:\d{2})\s*\[([^\]]+)\]\s*(.*)$", l)
        if m:
            rows.append({"time": m.group(1), "agent": m.group(2), "what": m.group(3)[:n]})
    for i, r in enumerate(rows):
        r["n"] = i + 1
    return rows


def _learner() -> list[dict]:
    try:
        from learner import core
        data = core.load()
    except Exception:
        return []
    known = {b["area"] for b in data["beliefs"] if b["status"] == "current"}
    open_q = [q for q in data["questions"] if q["status"] == "open"]
    open_q.sort(key=lambda q: (q["area"] in known, q["asked_count"], q["id"]))
    return [{"id": q["id"], "area": q["area"], "question": q["text"]} for q in open_q[:_c()["learner_questions"]]]


def _spend() -> list[dict]:
    st, why = read_state()
    cfg, cfg_why = read_json(REPO / _c()["paths"]["orchestra_config"])
    if why or cfg_why or not isinstance(cfg, dict):
        return []
    u = st.get("days", {}).get(dt.date.today().isoformat(), {})
    cap = cfg.get("daily_spend_cap_usd", 0)
    try:  # a live campaign's override wins, as in the runner (3 Nov: the hub showed $43 of $5)
        c = json.loads((REVIEW / "campaign.json").read_text(encoding="utf-8"))
        stop = c.get("stop_at")
        if c.get("enabled") and (not stop or dt.datetime.fromisoformat(stop.replace("Z", "+00:00"))
                                 > dt.datetime.now(dt.timezone.utc)):
            cap = (c.get("overrides") or {}).get("daily_spend_cap_usd", cap)
    except (OSError, ValueError, TypeError):
        pass
    return [{"day": dt.date.today().isoformat(), "cost_usd": round(u.get("cost_usd", 0), 2),
             "cap_usd": cap, "work_min": round(u.get("work_s", 0) / 60),
             "maint_min": round(u.get("maint_s", 0) / 60)}]


def _local_dt(text: str) -> dt.datetime | None:
    """A runner time ("2026-11-11T12:08:00", "2026-11-11 12:08", with or without an offset) as
    naive local time, the runner's own clock; None if it isn't one. Every comparison with the
    naive datetime.now() goes through this: an offset-bearing time compared as it is raises
    TypeError (23 Nov 2026: one zoned limited_until could fail the whole /data). A time that
    cannot be moved to local time (out of range near year 1 or 9999) is not one either."""
    try:
        when = dt.datetime.fromisoformat(str(text).strip())
        return when.astimezone().replace(tzinfo=None) if when.tzinfo else when
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _iso_local(when: dt.datetime) -> str:
    """Naive local time as ISO with this laptop's UTC offset, so the hub page (any viewer's
    clock and zone) can tell when it has passed."""
    return when.astimezone().isoformat(timespec="minutes")


def lane_limits(st: dict, now: dt.datetime | None = None) -> dict[str, dt.datetime]:
    """lane -> when it may run again, from the runner's own record (state.json lanes.<lane>.
    limited_until, written by orchestra runner._limited and read by its lane_limited). Only
    limits still in force; this record carries a reset past midnight, unlike runner.log."""
    now = now or dt.datetime.now()
    out = {}
    for lane, v in (st.get("lanes") or {}).items():
        until = _local_dt(v.get("limited_until") or "") if isinstance(v, dict) else None
        if until and until > now:
            out[lane] = until
    return out


def reset_after(text: str, after: dt.datetime) -> dt.datetime | None:
    """The reset a provider's limit message gives ("try again at 8:55 PM"), as the first time at
    that clock time after `after` (when its log was written: 1:00 AM written at 23:00 is tomorrow).
    Formats: config snapshot.limit_reset.formats (over config_defaults.json). None: not one."""
    c = conf.layered(("snapshot", "limit_reset"), ("snapshot", "limit_reset"), ())
    for fmt in c.get("formats") or []:
        try:
            t = dt.datetime.strptime(" ".join(str(text).split()), fmt).time()
        except ValueError:
            continue
        when = dt.datetime.combine(after.date(), t)
        return when if when >= after else when + dt.timedelta(days=1)
    return None


def _credits() -> list[dict]:
    try:
        from orchestra.credits import load_config, ledger_path, read_ledger, totals_by_slug
        cfg = load_config()
        ledger = read_ledger(ledger_path(cfg))
        rows = []
        for row in totals_by_slug(ledger):
            rows.append({"slug": row["slug"], "runs": row["runs"], "cost_usd": row["cost_usd"],
                         "duration_s": row["duration_s"], "tokens": row["tokens"]})
        return rows
    except Exception:  # pragma: no cover - hub must never fail because of missing credits logs
        return []


def _state() -> dict:
    return read_state()[0]


def _config() -> dict:
    data, _ = read_json(REPO / _c()["paths"]["orchestra_config"])
    return data if isinstance(data, dict) else {}


def _slots() -> dict:
    """Lane slots in force now, as the runner sees them: orchestra/campaign.apply puts a campaign's or
    a standing rule's overrides (nightly, daytime) on top of config.json. Before 23 Dec 2026 this read
    campaign.json alone, so once a campaign ended the hub showed 1 Claude slot while the standing
    rule ran 4-6, and the "n of m" badge and the Slot tags vanished. Falls back to the old reading
    if orchestra can't be imported."""
    real = Path(REVIEW).resolve() == (Path(__file__).resolve().parent.parent / ".review").resolve()
    if not real:  # a test's temp .review: its own campaign.json or config, never tonight's window
        return _slots_fallback()
    try:
        import importlib
        import sys
        orch = str(REPO / "orchestra")
        if orch not in sys.path:
            sys.path.insert(0, orch)
        campaign = importlib.import_module("campaign")
        eff = campaign.apply(_config(), REVIEW, campaign.utcnow(), lambda *_: None)
        if isinstance(eff, dict) and eff.get("lane_slots"):
            return dict(eff["lane_slots"])
    except Exception:
        pass
    return _slots_fallback()

def _slots_fallback() -> dict:
    """An enabled, unexpired campaign's override, else config.json."""
    slots = _config().get("lane_slots") or dict(_c()["default_slots"])
    try:
        c = json.loads((REVIEW / "campaign.json").read_text(encoding="utf-8"))
        stop = c.get("stop_at")
        live = c.get("enabled") and (not stop or dt.datetime.fromisoformat(stop.replace("Z", "+00:00"))
                                     > dt.datetime.now(dt.timezone.utc))
        if live and (c.get("overrides") or {}).get("lane_slots"):
            slots = c["overrides"]["lane_slots"]
    except (OSError, ValueError, TypeError):
        pass
    return slots


def _running() -> list[dict]:
    """Tasks the runner's slots hold right now (from .review/runner.*.lock)."""
    n = _c()["title_chars"]
    rows, now = [], dt.datetime.now()
    for lf in sorted(REVIEW.glob("runner.*.lock")):
        try:
            j = json.loads(lf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not j.get("task"):
            continue
        parts = lf.stem.split(".")  # runner.claude.2
        lane = parts[1] if len(parts) > 1 else "?"
        slot = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        since = _local_dt(j.get("since") or "")  # naive local, as now is: a zoned since would raise TypeError
        mins = round((now - since).total_seconds() / 60) if since else 0
        title = j["task"]
        q = REVIEW / "queue" / f"{j['task']}.md"
        if q.exists():
            title = _title(q, title)
        rows.append({"id": j["task"], "task": title[:n], "lane": lane, "slot": slot,
                     "since": str(j.get("since") or "")[11:16], "minutes": mins,
                     # another repo's task (orchestra config repos): its repo and worktree, from the lock
                     **({"repo": j["repo"], "worktree": str(j.get("worktree") or "")} if j.get("repo") else {})})
    # One row per configured slot, idle ones included: the hub can't read an empty file
    # (3 Nov 2026: "Tasks running now" showed "failed" whenever nothing ran).
    taken = {(r["lane"], r["slot"]) for r in rows}
    for lane, k in _slots().items():
        for slot in range(1, int(k) + 1):
            if (lane, slot) not in taken:
                rows.append({"id": f"idle:{lane}:{slot}", "task": "", "lane": lane, "slot": slot,
                             "since": "", "minutes": 0})
    rows.sort(key=lambda r: (r["task"] == "", r["lane"], r["slot"]))
    return rows


def _cost_num(spent: str) -> float:
    m = re.search(r"\$([0-9.]+)", spent or "")
    return float(m.group(1)) if m else 0.0


def _exam_pass_rates() -> dict[str, float]:
    """lane -> pass rate over the results kept in .review/exams/scores.json (orchestra/exams),
    all categories together; local:<model> rows count for "local". Absent = no exam result."""
    try:
        agents = json.loads((REVIEW / "exams" / "scores.json").read_text(encoding="utf-8")).get("agents", {})
    except (OSError, ValueError, AttributeError):
        return {}
    tally: dict[str, list[int]] = {}
    for name, cats in (agents or {}).items():
        lane = name.split(":", 1)[0]
        t = tally.setdefault(lane, [0, 0])
        for rows in (cats or {}).values():
            for r in rows or []:
                t[0] += bool(r.get("ok"))
                t[1] += 1
    return {lane: round(p / n, 3) for lane, (p, n) in tally.items() if n}


def _allowance() -> dict:
    """lane -> Orchestra's allowance plan for it (orchestra/allowance.py): estimated % left in
    its tightest window, next reset, and whether it is held, conserved, spent down or spread.
    Reads orchestra's config and .review/<allowance_file>; anything unreadable: no rows."""
    try:
        orch = REPO / "orchestra"
        if str(orch) not in sys.path:
            sys.path.insert(0, str(orch))
        import allowance
        cfg = {}
        for name in ("config_defaults.json", "config.json"):
            try:
                cfg.update({k: v for k, v in json.loads((orch / name).read_text(encoding="utf-8")).items()
                            if not k.startswith("_")})
            except (OSError, ValueError):
                pass
        now = dt.datetime.now().replace(microsecond=0)
        limited = {}
        for lane, v in (_state().get("lanes") or {}).items():
            # naive local, as now is: a zoned or malformed time costs this lane only, not every plan
            until = _local_dt((v or {}).get("limited_until") or "") if isinstance(v, dict) or not v else None
            if until and until > now:
                limited[lane] = until
        data = allowance.load(REVIEW / str(cfg.get("allowance_file", "allowance.json")))
        return {r["lane"]: r for r in allowance.rows(cfg, data, list(cfg.get("allowance") or {}), now, limited)}
    except Exception:  # noqa: BLE001 -- the hub never fails because of the allowance file
        return {}


_NO_RUNS = {"runs": 0, "pass": 0, "minutes": 0.0, "cost": 0.0, "last": ""}


def _runs_today(st: dict, today: str) -> dict[str, dict]:
    """lane -> what its tasks did today, from the state's task histories."""
    per: dict[str, dict] = {}
    for ts in st.get("tasks", {}).values():
        for h in ts.get("history", []):
            if not str(h.get("end", "")).startswith(today):
                continue
            p = per.setdefault(h.get("lane", "?"), dict(_NO_RUNS))
            p["runs"] += 1
            p["pass"] += h.get("result") == "PASS"
            p["minutes"] += h.get("seconds", 0) / 60
            p["cost"] += _cost_num(h.get("spent", ""))
            p["last"] = max(p["last"], str(h.get("end", ""))[11:16])
    return per


def _log_limits(st: dict, c: dict, now: dt.datetime, limits: dict, said: dict) -> None:
    """The last limit message seen in each lane's most recent logs, into limits (lane -> words)
    and said (lane -> the reset its message gives, still ahead)."""
    words = c["usage_status"]
    limit_re = re.compile(c["limit_pattern"], re.I)
    for log in sorted((REVIEW / "reports").glob("*.lane.log"), key=lambda p: p.stat().st_mtime)[-c["lane_logs"]:]:
        try:
            tail = tail_chars(log, c["lane_log_chars"])
        except OSError:
            continue
        slug = log.name[: -len(".lane.log")]
        last = (st.get("tasks", {}).get(slug, {}).get("history") or [{}])[-1]
        # only a run that died without a report (or the runner marked LIMITED) counts, and only
        # the end of its log: task text that merely talks about limits must not trip this
        if last.get("result") not in c["limit_results"]:
            continue
        # the match that gives the reset, if any: in "hit your usage limit ... try again at 8:55 PM"
        # the first match ("usage limit") carries no time
        found = list(limit_re.finditer(tail[-c["lane_log_tail_chars"]:]))
        m = next((f for f in reversed(found) if f.group(2)), found[-1] if found else None)
        written = log.stat().st_mtime
        if m and (now.timestamp() - written) < c["limit_fresh_hours"] * 3600:
            lane = last.get("lane")
            if not lane:
                continue
            reset = reset_after(m.group(2), dt.datetime.fromtimestamp(written)) if m.group(2) else None
            if reset and reset <= now:  # "try again at 8:55 PM" and it is later than that: lifted
                limits.pop(lane, None)
                said.pop(lane, None)
                continue
            if reset:
                said[lane] = reset
            else:
                said.pop(lane, None)
            limits[lane] = words["until"].format(time=m.group(2).strip()) if m.group(2) else m.group(1)


def _runner_limits(c: dict, today: str, now: dt.datetime, limits: dict, said: dict) -> None:
    """The runner's own record (orchestra: "LIMITED <slug> lane=<lane> until <time>"), today's."""
    words = c["usage_status"]
    try:
        for l in tail_lines(REVIEW / "runner.log", c["runner_log_lines"]):
            m = re.match(r"^(\S+) LIMITED \S+ lane=(\w+) until (\S+ )?(\d{1,2}:\d{2})", l)
            if m and m.group(1)[:10] == today:
                day = (m.group(3) or today).strip()
                try:
                    when = dt.datetime.fromisoformat(f"{day} {m.group(4)}")
                except ValueError:
                    when = None
                if when and when <= now:
                    limits.pop(m.group(2), None)  # that limit has already lifted
                    said.pop(m.group(2), None)
                    continue
                if when:
                    said[m.group(2)] = when
                limits[m.group(2)] = words["until"].format(time=m.group(4))
    except OSError:
        pass


def _lane_limits(st: dict, c: dict, now: dt.datetime, today: str) -> tuple[dict, dict, dict]:
    """(limits, said, resets): lane -> limit words, lane -> the reset a log or runner line gave,
    lane -> the reset in the runner's state. Logs first, then runner.log, then the state."""
    limits, said = {}, {}
    _log_limits(st, c, now, limits, said)
    _runner_limits(c, today, now, limits, said)
    # the runner's own record wins: it is what dispatch obeys (11 Nov 2026: a Codex limit hit
    # on 10 Nov until 12:08 on the 11th showed "available", as runner.log was read for today only)
    resets = lane_limits(st)
    for lane, until in resets.items():
        fmt = c["until_format"] if until.date() == dt.date.today() else c["until_day_format"]
        limits[lane] = c["usage_status"]["until"].format(time=until.strftime(fmt))
    return limits, said, resets


def _busy_lanes(running: list[dict]) -> dict[str, int]:
    busy: dict[str, int] = {}
    for r in running:
        if r["task"]:  # idle slot rows don't count
            busy[r["lane"]] = busy.get(r["lane"], 0) + 1
    return busy


def _ollama_status(o: dict) -> str:
    """What the local model server says it has loaded: words from config, down if unreachable."""
    try:
        import urllib.request
        with urllib.request.urlopen(o["url"], timeout=o["timeout_s"]) as resp:
            loaded = [m.get("name") for m in json.loads(resp.read()).get("models", [])]
        return o["loaded"].format(models=", ".join(loaded)) if loaded else o["empty"]
    except Exception:
        return o["down"]


def _lane_status(u: dict, c: dict, local: str, limits: dict, busy: dict, n_slots: int) -> str:
    words = c["usage_status"]
    lane = u["lane"]
    if u.get("source") == "ollama":
        return local
    if u.get("status"):
        return u["status"]
    if lane in limits:
        return words["limited"].format(limit=limits[lane])
    if busy.get(lane):
        return words["working"].format(busy=busy[lane], slots=n_slots)
    return words["available"]


def _usage(running: list[dict]) -> list[dict]:
    """One row per model: can it take work now, and what it did today, plus Orchestra's
    allowance plan for the lane (allowance_*: estimated % left, next reset, held / conserve /
    spend / spread; None where it has no model or reading)."""
    c = _c()
    st = _state()
    today = dt.date.today().isoformat()
    slots = _slots()
    per = _runs_today(st, today)
    limits, said, resets = _lane_limits(st, c, dt.datetime.now(), today)
    busy = _busy_lanes(running)
    local = _ollama_status(c["ollama"])
    exam_rates = _exam_pass_rates()
    plan = _allowance()
    bad = tuple(c["bad_status_prefixes"])
    rows = []
    for u in c["usage"]:
        lane = u["lane"]
        p = per.get(lane, _NO_RUNS)
        n_slots = int(slots.get(lane, 0)) if u.get("slots") else 0
        status = _lane_status(u, c, local, limits, busy, n_slots)
        pl = plan.get(lane) or {}
        rows.append({"model": u["label"], "lane": lane, "status": status, "plan": u["plan"],
                     "busy": busy.get(lane, 0), "slots": n_slots, "runs_today": p["runs"],
                     "passed_today": p["pass"], "minutes_today": round(p["minutes"]),
                     "est_cost_today": round(p["cost"], 2), "last_run": p["last"],
                     "exam_pass_rate": exam_rates.get(lane),
                     # the runner's record, else the reset the limit message gave (live: the lane's until)
                     "limited_until": (_iso_local(resets[lane]) if lane in resets
                                       else _iso_local(said[lane]) if lane in said and lane in limits
                                       else "") if not u.get("status") else "",
                     "allowance_left_pct": pl.get("left_pct"),
                     "allowance_window": pl.get("window"),
                     "allowance_resets": pl.get("resets"),
                     "allowance_plan": pl.get("mode"),
                     "allowance_why": pl.get("why"),
                     "state": ("bad" if status.startswith(bad)
                               else "busy" if busy.get(lane) else "ok")})
    return rows


def _outputs() -> list[dict]:
    """Finished tasks of the last outputs_days days, newest first, with one line of what changed."""
    c = _c()
    st = _state()
    rows = []
    cutoff = (dt.date.today() - dt.timedelta(days=c["outputs_days"] - 1)).isoformat()
    skip = (None, *c["skip_results"])
    for slug, ts in st.get("tasks", {}).items():
        for h in ts.get("history", []):
            end = str(h.get("end", ""))
            if end[:10] < cutoff or h.get("result") in skip:
                continue
            report = None
            for cand in [*(REVIEW / "archive").glob(f"*/{slug}.report.md"), REVIEW / "parked" / f"{slug}.report.md",
                         REVIEW / "reports" / f"{slug}.attempt-parked.md"]:
                if cand.exists():
                    report = cand
                    break
            done, title = "", slug
            if report:  # the Orchestra report format: a "DONE:" block of "- " lines
                text = report.read_text(encoding="utf-8", errors="replace")
                m = re.search(r"^DONE:\s*\n((?:\s*-.*\n?)+)", text, re.M)
                if m:
                    done = re.sub(r"^\s*-\s*", "", m.group(1).strip().splitlines()[0])[:c["summary_chars"]]
            for cand in [*(REVIEW / "archive").glob(f"*/{slug}.md"), REVIEW / "queue" / f"{slug}.md",
                         REVIEW / "parked" / f"{slug}.md"]:
                if cand.exists():
                    title = _title(cand, slug)
                    break
            push = ts.get("push", "") if h.get("result") == "PASS" else ""
            rows.append({"id": f"{slug}@{end}", "when": end[5:16].replace("T", " "), "end": end,
                         "task": title[:c["title_chars"]], "result": h.get("result"), "lane": h.get("lane", "?"),
                         "minutes": round(h.get("seconds", 0) / 60), "pushed": "yes" if push.startswith("pushed") else "no",
                         "summary": done})
    rows.sort(key=lambda r: r["end"], reverse=True)
    return rows[:c["outputs_max"]]


def _activity() -> list[dict]:
    """Minutes of agent work per day and lane, last activity_days days (for the bar chart)."""
    c = _c()
    lanes = c["activity_lanes"]
    st = _state()
    days = [(dt.date.today() - dt.timedelta(days=i)).isoformat() for i in range(c["activity_days"] - 1, -1, -1)]
    acc = {(d, l): 0.0 for d in days for l in lanes}
    for ts in st.get("tasks", {}).values():
        for h in ts.get("history", []):
            key = (str(h.get("end", ""))[:10], h.get("lane"))
            if key in acc:
                acc[key] += h.get("seconds", 0) / 60
    return [{"day": d, "lane": l, "minutes": round(acc[(d, l)])} for d in days for l in lanes]


def _study() -> list[dict]:
    """One row per module from the study tutor's last `python -m tutor progress`
    (tutor/progress.py): lectures read vs on KEATS, mastery, weak topics, the next
    deadline and what to study next. Nothing run yet, or unreadable: no rows."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    try:
        from tutor import progress
        return progress.hub_rows()
    except Exception:  # noqa: BLE001 -- the hub never fails because of the tutor
        return []


TABLES = ("agents", "tasks", "waiting", "log", "learner", "spend", "running", "usage",
          "outputs", "activity", "study")


def tables(names=TABLES, failed: dict | None = None) -> dict:
    """The hub's tables by name, built from local state; reads only, writes nothing
    (`write` saves them for the claude.ai hub, atrium/live.py serves them). With a `failed`
    dict (the live page) a table whose build raises is empty and failed[name] says why,
    so one bad file costs its own card, not the page."""
    memo: dict = {}

    def tasks():
        if "tasks" not in memo:
            memo["tasks"] = _task_rows()
        return memo["tasks"]

    def running():
        if "running" not in memo:
            memo["running"] = _running()
        return memo["running"]

    build = {"agents": _agents, "tasks": tasks, "waiting": lambda: _waiting(tasks()), "log": _log,
             "learner": _learner, "spend": _spend, "running": running, "usage": lambda: _usage(running()),
             "outputs": _outputs, "activity": _activity, "study": _study}
    if failed is None:
        return {n: build[n]() for n in names}
    out = {}
    for n in names:
        try:
            out[n] = build[n]()
        except Exception as exc:  # noqa: BLE001 -- shown on the cards that use it (live board sources)
            out[n], failed[n] = [], type(exc).__name__
    return out


def write(out: Path | None = None) -> Path:
    out = out or REVIEW / _c()["paths"]["hub"]
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in tables().items():
        (out / f"{name}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


def write_tables(out: Path | None = None, failed: dict | None = None) -> Path:
    """What `write` does, but a table that cannot be built keeps its last file (named in failed)
    instead of ending the run: the hub's Refresh button (atrium/refresh.py)."""
    out = out or REVIEW / _c()["paths"]["hub"]
    out.mkdir(parents=True, exist_ok=True)
    failed = {} if failed is None else failed
    for name, rows in tables(failed=failed).items():
        if name not in failed:
            (out / f"{name}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    return out
