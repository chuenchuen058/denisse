"""Tokens spent, per day and per agent, from every source on this laptop, kept in a running ledger.

    python -m atrium.usage_ledger          # bring the ledger up to date and print its totals

Sources (atrium/config.json "live" -> "board" -> "tokens" -> "sources", each with its notes):
- "orchestra": the runner's own record of each finished run (state.json history -> tokens).
- "claude_code": Claude Code's session logs (one JSON object per line; assistant lines carry a
  message id and a usage object). Each message counts once: the same id is written once per
  content block, and resumed sessions copy old messages into a new file, so ids seen are kept.
- "codex": Codex's session logs; each token_count event carries the session's running total, so
  a file adds the difference from the last total read in it. Codex compresses its older logs to
  .jsonl.zst (all of October 2026: 224M tokens the card had missed); a source's "compressed"
  suffixes (CODECS) are read too, streaming, under the plain log's key so a log compressed after
  it was read is not counted again. Without the module (zstandard) the card says how many weren't read.
  The same events carry the allowance Codex reports (rate_limits: % used of the 5-hour and weekly
  windows, their resets); a source's "quota" block keeps those samples in the ledger's "quota" and
  forecast() turns one window into what the Limits card shows (% left, reset, when it runs out).

Orchestra's own Claude runs are in state.json AND in Claude Code's logs. With prefer_logs on the
claude_code source (15 Nov 2026: state.json recorded 0.61B where the worktree logs held ~0.9B) the
logs win: every project is read, worktrees included, the session ids found are kept in the ledger,
and state.json counts only the runs whose session no log holds (no session id, or its log is
gone). Without it the old way: the worktree projects (skip_dirs) and any line whose session id a
finished Orchestra run recorded are skipped, and state.json counts every run.

The ledger (.review/<ledger>, git-ignored) holds day x agent totals and how far each log file has
been read (size and byte offset), so each refresh reads only what was appended, and totals
survive Claude Code pruning its old logs. Orchestra's days are rewritten from state.json on each
refresh; a day state.json no longer has is kept from the ledger. The live page never writes to
.review, so it reads the ledger and carries on from it in memory; the ledger is written by
`python -m atrium.usage_ledger` and `python -m atrium snapshot` (the hub refresh).
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import json
import os
import threading
import time
from pathlib import Path

from . import conf, snapshot


def _cfg() -> dict:
    return conf.section("live")["board"]["tokens"]


def _expand(p: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(p)))


def _get(obj, dotted: str):
    for part in dotted.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _usage(usage, keys: dict, minus: dict | None = None) -> dict:
    """{in, out, cache_read, cache_write} as ints from a log's usage object (missing = 0)."""
    if not isinstance(usage, dict):
        return {}
    out = {k: usage.get(f) if isinstance(usage.get(f), int) else 0 for k, f in keys.items()}
    for k, less in (minus or {}).items():
        out[k] = max(0, out.get(k, 0) - sum(out.get(m, 0) for m in less))
    return out


def _add(days: dict, day: str, agent: str, t: dict) -> None:
    row = days.setdefault(day, {}).setdefault(agent, {})
    for k, n in t.items():
        row[k] = row.get(k, 0) + int(n or 0)


def _day(stamp) -> str | None:
    when = snapshot._local_dt(stamp) if stamp else None
    return when.date().isoformat() if when else None


def ledger_path(c: dict | None = None) -> Path:
    return snapshot.REVIEW / (c or _cfg())["ledger"]


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    for k in ("logs", "orchestra", "files", "seen", "sessions", "unread", "quota"):
        data[k] = data.get(k) if isinstance(data.get(k), dict) else {}
    return data


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _orchestra(state: dict, src: dict, all_keys: list, logged=None) -> tuple[dict, set]:
    """Day x agent totals of the runs state.json records, and the session ids of those runs.
    A run whose session id is in logged is left out (its log already counted it); every day
    with a run gets an entry, empty when all its runs were logged, so an older total is replaced."""
    days, sessions = {}, set()
    for ts in (state.get("tasks") or {}).values():
        for h in (ts or {}).get("history", []) or []:
            if not isinstance(h, dict):
                continue
            sid = h.get(src["session_field"]) if isinstance(h.get(src["session_field"]), str) else None
            if sid:
                sessions.add(sid)
            day, t = _day(h.get(src["time_field"])), h.get(src["tokens_field"])
            if day:
                days.setdefault(day, {})
            if sid and logged and sid in logged:
                continue
            if day and isinstance(t, dict):
                _add(days, day, h.get(src["agent_field"]) or src["agent_unknown"],
                     {k: int(t.get(k) or 0) for k in all_keys})
    return days, sessions


def _open_zst(p: Path):
    import zstandard  # optional (requirements.txt); ImportError = the file is reported unread
    return zstandard.ZstdDecompressor().stream_reader(open(p, "rb"), read_across_frames=True, closefd=True)


def _open_gz(p: Path):
    import gzip
    return gzip.open(p, "rb")


# compressed suffix a source may list under "compressed" -> (module it needs, opener of a
# decompressing binary stream). Codex compresses its older rollouts to .jsonl.zst (Oct 2026).
CODECS = {".zst": ("zstandard", _open_zst), ".gz": ("gzip", _open_gz)}


def _files(src: dict):
    """(path, ledger key, compressed suffix or "") for every log of src. A compressed copy has
    the key of the plain log it was made from (the path minus the suffix), so a log that turns
    from .jsonl into .jsonl.zst carries on from where the plain one was read, not counted twice."""
    root = _expand(src["root"])
    if not root.is_dir():
        return
    skip = [] if src.get("prefer_logs") else src.get("skip_dirs") or []
    found = [(p, "") for p in root.glob(src["glob"])]
    for suffix in src.get("compressed") or []:
        if suffix in CODECS:
            found += [(p, suffix) for p in root.glob(src["glob"] + suffix)]
    for p, suffix in sorted(found, key=lambda f: str(f[0])):
        rel = p.relative_to(root).parts[:-1]
        if any(fnmatch.fnmatch(d, pat) for d in rel for pat in skip):
            continue
        if p.is_file():
            yield p, (str(p)[:-len(suffix)] if suffix else str(p)), suffix


def _logs(src: dict, data: dict):
    """(raw line iterator, ledger mark) per log of src, plain or compressed. A compressed log
    whose module is missing is not read; how many were left is kept in data["unread"]."""
    unread, module = 0, ""
    for p, key, suffix in _files(src):
        mark = data["files"].setdefault(key, {})
        if not suffix:
            yield _new_lines(p, mark), mark
            continue
        try:
            csize = p.stat().st_size
        except OSError:
            continue
        if mark.get("csize") == csize:  # read to the end already; a compressed log does not grow
            continue
        name, opener = CODECS[suffix]
        try:
            stream = opener(p)
        except ImportError:
            unread, module = unread + 1, name
            continue
        except OSError:
            continue
        yield _stream_lines(stream, mark, csize, int(src["read_chunk_bytes"])), mark
    if unread:
        data["unread"][src["agent"]] = src["unread"].format(n=unread, module=module)


def _stream_lines(stream, mark: dict, csize: int, chunk_n: int):
    """The complete lines of a decompressing stream past the offset in mark (updated in place:
    offset and size in decompressed bytes, csize = the compressed file's size once read)."""
    offset, pos, buf = int(mark.get("offset") or 0), 0, b""
    try:
        with stream:
            while True:
                chunk = stream.read(chunk_n)
                if not chunk:
                    break
                start = pos
                pos += len(chunk)
                if pos <= offset:
                    continue
                buf += chunk[max(0, offset - start):]
                end = buf.rfind(b"\n")
                if end >= 0:
                    lines, buf = buf[:end].split(b"\n"), buf[end + 1:]
                    yield from lines
    except Exception:  # noqa: BLE001 -- a corrupt or half-written archive: try again next scan
        return
    if pos < offset:  # shorter than what was read of it before: read it all again (totals guard)
        mark["offset"] = 0
        return
    if buf:  # a compressed log is finished, so a last line with no newline is complete
        yield buf
    mark["offset"], mark["size"], mark["csize"] = pos, pos, csize


def _new_lines(p: Path, mark: dict):
    """The complete lines appended to p since the offset in mark (updated in place)."""
    try:
        size = p.stat().st_size
    except OSError:
        return
    offset = int(mark.get("offset") or 0)
    if size < offset:  # rewritten or truncated: read it again (ids and last totals still guard)
        offset = 0
    if size == offset:
        mark["size"] = size
        return
    try:
        with open(p, "rb") as f:
            f.seek(offset)
            chunk = f.read(size - offset)
    except OSError:
        return
    end = chunk.rfind(b"\n")
    if end < 0:
        return
    mark["offset"], mark["size"] = offset + end + 1, size
    yield from chunk[:end].split(b"\n")


def _read_claude_code(src: dict, data: dict, all_from: str, orch_sessions: set) -> None:
    marker = src["marker"].encode()
    f = src["fields"]
    for lines, mark in _logs(src, data):
        for raw in lines:
            if marker not in raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            mid, usage = _get(obj, f["id"]), _get(obj, f["usage"])
            if not isinstance(mid, str) or not isinstance(usage, dict):
                continue
            sid = _get(obj, f["session"])
            if (not src.get("prefer_logs") and sid in orch_sessions) or mid in data["seen"]:
                continue
            day = _day(_get(obj, f["time"]))
            if not day or day < all_from:
                continue
            data["seen"][mid] = day
            if src.get("prefer_logs") and isinstance(sid, str):
                data["sessions"].setdefault(sid, day)
            _add(data["logs"], day, src["agent"], _usage(usage, src["keys"], src.get("minus")))


def _read_codex(src: dict, data: dict, all_from: str, orch_sessions: set) -> None:
    marker = src["marker"].encode()
    f = src["fields"]
    for lines, mark in _logs(src, data):
        for raw in lines:
            if marker not in raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if _get(obj, f["type"]) != src["type_is"]:
                continue
            _quota_sample(obj, src, data)  # before the usage check: an event may carry only the quota
            total = _usage(_get(obj, f["usage"]), src["keys"], src.get("minus"))
            if not total:
                continue
            last = mark.get("last") or {}
            delta = {k: max(0, n - int(last.get(k) or 0)) for k, n in total.items()}
            mark["last"] = total
            day = _day(_get(obj, f["time"]))
            if not day or day < all_from or not any(delta.values()):
                continue
            _add(data["logs"], day, src["agent"], delta)


READERS = {"claude_code": _read_claude_code, "codex": _read_codex}


# -- provider-reported allowance (Codex review, 23 Nov 2026) -------------------------------
# A source with a "quota" block (Codex: payload.rate_limits on each token_count event) leaves
# its samples in the ledger's "quota": "<agent>/<limit id>/<window>" -> {agent, limit, window,
# at (newest observation, epoch s), samples [[epoch s, used %, window minutes, reset epoch s]]}.
# Every Codex session reports the same allowance, so they all land in one entry per window.

def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _quota_sample(obj, src: dict, data: dict) -> None:
    q = src.get("quota")
    if not isinstance(q, dict):
        return
    rl = _get(obj, q["path"])
    when = snapshot._local_dt(_get(obj, src["fields"]["time"]))
    if not isinstance(rl, dict) or not when:
        return
    try:
        t = round(when.timestamp(), 3)
    except (OverflowError, OSError, ValueError):
        return
    limit = rl.get(q["id"]) if isinstance(rl.get(q["id"]), str) and rl.get(q["id"]) else q["id_default"]
    for name in q["windows"]:
        w = rl.get(name)
        if not isinstance(w, dict):
            continue
        used, mins, reset = w.get(q["used"]), w.get(q["minutes"]), w.get(q["resets"])
        if not (_num(used) and _num(mins) and _num(reset)) or mins <= 0:
            continue
        key = f"{src['agent']}/{limit}/{name}"
        entry = data["quota"].setdefault(key, {"agent": src["agent"], "limit": limit, "window": name})
        entry.setdefault("samples", []).append([t, float(used), int(mins), int(reset)])


def _tidy_quota(data: dict, c: dict, now: dt.datetime) -> None:
    """Each entry's samples in time order, a reset written a few seconds apart (Codex: 1795501179
    vs ...181 for one window) snapped to the earlier one, a run of one level kept as its first
    and its last sighting (the rate needs when a level was reached, and a plateau needs how long
    it held: dropping every repeat left a flat hour invisible behind the climb before it, Codex
    review 3, 25 Nov 2026), the very same observation from two sessions kept once, nothing
    older than keep_h but the newest, at most keep samples; an entry not seen for keep_h is
    dropped. Malformed entries (an older or hand-edited ledger) are dropped."""
    quotas = {s["agent"]: s["quota"] for s in c["sources"] if isinstance(s.get("quota"), dict)}
    try:
        now_s = now.timestamp()
    except (OverflowError, OSError, ValueError):
        return
    out = {}
    for key, entry in data["quota"].items():
        q = quotas.get(entry.get("agent")) if isinstance(entry, dict) else None
        raw = entry.get("samples") if q else None
        if not isinstance(raw, list):
            continue
        rows = sorted((r for r in raw if isinstance(r, list) and len(r) == 4 and all(_num(v) for v in r)),
                      key=lambda r: r[0])
        if not rows:
            continue
        at = max([rows[-1][0]] + ([entry["at"]] if _num(entry.get("at")) else []))
        if now_s - at > q["keep_h"] * 3600:
            continue
        kept: list = []
        for t, used, mins, reset in rows:
            prev = kept[-1] if kept else None
            if prev and prev[2] == mins and abs(reset - prev[3]) <= q["reset_jitter_s"]:
                reset = prev[3]
                if used == prev[1]:
                    if t == prev[0]:
                        continue  # another session's copy of the same observation
                    before = kept[-2] if len(kept) > 1 else None
                    if before and before[1:] == prev[1:]:
                        prev[0] = t  # prev is this run's last sighting: the run now ends here
                        continue
            kept.append([t, used, int(mins), int(reset)])
        old = now_s - q["keep_h"] * 3600
        kept = [r for r in kept[:-1] if r[0] >= old] + kept[-1:]
        out[key] = dict(entry, at=at, samples=kept[-int(q["keep"]):])
    data["quota"] = out


def _when_s(s: float) -> dt.datetime | None:
    try:
        return dt.datetime.fromtimestamp(s)
    except (OverflowError, OSError, ValueError):
        return None


def forecast(entry: dict, now: dt.datetime, a: dict) -> dict | None:
    """One allowance window from its ledger entry: {window, minutes, used, left (% left), reset,
    at (newest sighting), state, out_at}. state: reset (the reset has passed since it was last
    seen: a fresh window, not observed yet), stale (last seen more than a["stale_min"] ago: no
    forecast), out (used up), few (fewer than a["min_samples"] samples of this window within
    a["fit_h"] hours, or spanning under a["min_span_min"] minutes), steady (use not rising),
    lasts (at this rate it lasts to the reset) or runs_out (out_at = when it would run out,
    a least-squares line through the window's samples). None: nothing usable."""
    rows = entry.get("samples") if isinstance(entry, dict) else None
    if not rows:
        return None
    t, used, mins, reset_s = rows[-1]
    reset, at = _when_s(reset_s), _when_s(entry.get("at") if _num(entry.get("at")) else t)
    if reset is None or at is None:
        return None
    out = {"window": entry.get("window", ""), "minutes": mins, "used": used,
           "left": max(0.0, min(100.0, 100.0 - used)), "reset": reset, "at": at, "out_at": None}
    if reset <= now:
        return dict(out, state="reset", left=100.0)
    if (now - at).total_seconds() > a["stale_min"] * 60:
        return dict(out, state="stale")
    if used >= 100:
        return dict(out, state="out")
    since = at.timestamp() - a["fit_h"] * 3600
    same = [r for r in rows if r[2] == mins and r[3] == reset_s and r[0] >= since]
    at_s = entry.get("at") if _num(entry.get("at")) else t
    if same and same[-1] is rows[-1] and at_s > t:
        # seen since at the same level (a ledger saved before plateaus were kept): the flat
        # stretch to "at" is evidence too
        same.append([at_s, used, mins, reset_s])
    if len(same) < a["min_samples"] or same[-1][0] - same[0][0] < a["min_span_min"] * 60:
        return dict(out, state="few")
    n = len(same)
    mt, mu = sum(r[0] for r in same) / n, sum(r[1] for r in same) / n
    var = sum((r[0] - mt) ** 2 for r in same)
    slope = sum((r[0] - mt) * (r[1] - mu) for r in same) / var if var else 0.0  # % per second
    if slope <= 0:
        return dict(out, state="steady")
    out_at = at + dt.timedelta(seconds=(100.0 - used) / slope)
    return dict(out, state="lasts" if out_at >= reset else "runs_out", out_at=out_at)


# ledger path -> (when its logs were last read, the ledger file's mtime then, the ledger in memory)
_mem: dict[str, tuple[float, float | None, dict]] = {}
_lock = threading.RLock()
# The live server (live.serve) turns this on: a due log scan then runs in a thread on a copy of
# the ledger and update() answers from what is already in memory, so the page's first build is
# not held up by a catch-up through every session log since the ledger was last saved (5-26 s,
# 15 Nov 2026). generation() moves when such a scan lands, so the page rebuilds with it.
_bg = {"on": False, "thread": None, "gen": 0}


def background(on: bool = True) -> None:
    _bg["on"] = bool(on)


def generation() -> int:
    return _bg["gen"]


def _scan(c: dict, data: dict, all_from: str, sessions: set, now: dt.datetime) -> None:
    data["unread"] = {}  # agent -> note on compressed logs left unread this scan (no module)
    for src in c["sources"]:
        if src["kind"] in READERS:
            READERS[src["kind"]](src, data, all_from, sessions)
    keep_from = (now.date() - dt.timedelta(days=c["seen_keep_days"])).isoformat()
    data["seen"] = {k: d for k, d in data["seen"].items() if d >= keep_from}
    _tidy_quota(data, c, now)


def _scan_later(key: str, c: dict, all_from: str, sessions: set, now: dt.datetime) -> None:
    """Scan on a copy in a daemon thread and swap it in; one at a time. A scan that fails
    leaves the ledger as it was (and is tried again after scan_s)."""
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return

    def run():
        try:
            with _lock:
                _, seen_mtime, data = _mem[key]
                work = json.loads(json.dumps(data))
            _scan(c, work, all_from, sessions, now)
            with _lock:
                _, cur_mtime, cur = _mem.get(key, (None, seen_mtime, data))
                work["orchestra"] = cur["orchestra"]  # update() keeps this part current
                _mem[key] = (time.monotonic(), cur_mtime, work)
                _bg["gen"] += 1
        except Exception:  # noqa: BLE001 -- the tokens card keeps what it had
            with _lock:
                last, m, d = _mem[key]
                _mem[key] = (time.monotonic(), m, d)

    _bg["thread"] = threading.Thread(target=run, name="atrium-token-scan", daemon=True)
    _bg["thread"].start()


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def update(state: dict, now: dt.datetime, save: bool = False) -> dict:
    """Bring the ledger up to date and return {"days": {day: {agent: {key: n}}}} (logs plus
    Orchestra), "notes": what could not be read (compressed logs whose module is missing) and
    "quota": the provider-reported allowance samples (see _tidy_quota; forecast() reads one).
    Orchestra's runs are read every call; the logs at most every scan_s, from where the last
    read stopped. save=False (the live page, which never writes to .review) keeps the
    progress in memory only; save=True writes the ledger. Never raises on a bad log: a line that
    does not parse is skipped. With background() on and save=False, a due scan runs in a
    thread (_scan_later) and this call answers from memory."""
    with _lock:
        return _update(state, now, save)


def _update(state: dict, now: dt.datetime, save: bool) -> dict:
    c = _cfg()
    all_from = c.get("all_from") or ""
    path = ledger_path(c)
    last, seen_mtime, data = _mem.get(str(path), (None, None, None))
    scan = last is None or time.monotonic() - last >= c["scan_s"]
    disk_mtime = _mtime(path)
    if data is None or (scan and disk_mtime != seen_mtime):  # another process saved it since
        data = _load(path)
        seen_mtime = disk_mtime
    orch = next((s for s in c["sources"] if s["kind"] == "orchestra"), None)
    sessions = _orchestra(state or {}, orch, c["all_keys"])[1] if orch else set()
    later = scan and _bg["on"] and not save
    if scan and not later:
        _scan(c, data, all_from, sessions, now)
        last = time.monotonic()
    # session ids a log held are kept for good (not pruned like "seen"): a run whose log is
    # gone must not come back from state.json on top of the day total its log already gave
    logged = data["sessions"] if any(s.get("prefer_logs") for s in c["sources"]) else None
    orch_days = _orchestra(state or {}, orch, c["all_keys"], logged)[0] if orch else {}
    changed = any(data["orchestra"].get(d) != v for d, v in orch_days.items())
    data["orchestra"].update(orch_days)
    if save and (scan or changed):
        try:
            _save(path, data)
            seen_mtime = _mtime(path)
        except OSError:
            pass
    _mem[str(path)] = (last, seen_mtime, data)
    if later:
        _scan_later(str(path), c, all_from, sessions, now)
    days: dict = {}
    for part in (data["logs"], data["orchestra"]):
        for day, agents in part.items():
            for agent, t in agents.items():
                _add(days, day, agent, t)
    return {"days": days, "notes": [n for n in data["unread"].values() if isinstance(n, str)],
            # a copy: the Limits card reads it after the lock is let go
            "quota": json.loads(json.dumps(data["quota"]))}


def save() -> dict:
    """Read what is new in the logs and write the ledger; the day table. (python -m atrium.usage_ledger,
    and python -m atrium snapshot, which already writes the hub tables into .review.)"""
    return update(snapshot._state(), dt.datetime.now(), save=True)["days"]


def main() -> int:
    days = save()
    keys = _cfg()["all_keys"]
    for day in sorted(days):
        print(day, "  ".join(f"{a} {sum(t.get(k, 0) for k in keys):,}" for a, t in sorted(days[day].items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
