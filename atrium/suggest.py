"""The live page's Do next card: the 3 things Chuen should do now.

    python -m atrium suggest --dry-run     print today's 3 suggestions, write nothing

1. gather(): facts from what is already on this laptop -- hot.md's waiting list, today's
   handoff and day note, Don's progress notes and mock-prep plans, the project plan files the
   config lists, and Orchestra's needs-you items. Each fact has a stable id (its file and, for
   a line, the line), the deadline found in it and whether he is behind on it.
2. rank(): the local model (local_llm: GPU lease, one num_ctx, a timeout) picks from the facts as
   strict JSON, validated here; Ollama down, the lease held, or a bad reply = rules(): soonest
   deadline, then behind, then oldest waiting, under the "rules, model busy" label.
3. pick(): his rules on every suggestion, the model's or the rules': day off (no study, only
   urgent items), study first inside his study slots, no investment advice, nothing sent as him;
   done and snoozed facts are left out.

The live page never waits on the model: current() returns the rules at once and starts one
background ranking, kept for suggest_refresh_minutes or until a fact changes. Building the
card writes nothing; only the Done / Snooze buttons do (state_file, and Done strikes the
hot.md line when the item came from hot.md and the line still matches exactly).
Every word, path, pattern, limit and rule: atrium/config.json "suggest" (defaults:
atrium/config_defaults.json).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import glob as _glob
import hashlib
import html
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

from . import conf, context, snapshot

_lock = threading.Lock()
_mem: dict = {}       # fp -> {"at", "mode", "ranked", "tried"}: the model's last answer per fact set
_running: set = set()  # fps a background ranking is working on
_last: dict = {}      # the facts behind the card last built: id -> fact (for the buttons)


# -- config -----------------------------------------------------------------------
def _c() -> dict:
    """config.json "suggest" over the defaults file's, dict by dict (conf.layered)."""
    return conf.layered(("suggest",), ("suggest",))


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


# -- facts --------------------------------------------------------------------------
def _root(name: str) -> Path:
    return {"vault": context.VAULT, "repo": snapshot.REPO, "home": Path.home()}[name]


def _fid(*parts) -> str:
    return hashlib.sha1("\n".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:12]


def _body(text: str) -> str:
    """The note without its frontmatter."""
    m = re.match(r"^---\s*\n.*?\n---\s*(?:\n|$)", text, flags=re.S)
    return text[m.end():] if m else text


def _dates(text: str, today: dt.date, c: dict) -> list[dt.date]:
    d = c["dates"]
    months = [m.lower() for m in d["months"]]
    out = []
    for pat in d["patterns"]:
        for m in re.finditer(pat, text):
            g = m.groupdict()
            try:
                day = int(g["d"])
                if g.get("mon") is not None:
                    mon = g["mon"].lower()[:3]
                    if mon not in months:
                        continue
                    month = months.index(mon) + 1
                else:
                    month = int(g["m"])
                if g.get("y"):
                    out.append(dt.date(int(g["y"]), month, day))
                    continue
                when = dt.date(today.year, month, day)
                if (today - when).days > d["past_grace_days"]:
                    when = dt.date(today.year + 1, month, day)
                out.append(when)
            except (ValueError, KeyError, TypeError):
                continue
    return out


def _deadline(text: str, today: dt.date, c: dict) -> dt.date | None:
    ahead = [d for d in _dates(text, today, c) if d >= today]
    return min(ahead) if ahead else None


def _due_points(line: str, now: dt.datetime, c: dict) -> list[dt.datetime]:
    """The moments a line says something is due: each date of dates.patterns with a word of
    overdue.due_words just before it (within overdue.window characters), at the time written
    right after it (overdue.time) or else at overdue.day_end. A date with no due word before it
    (a log entry, a lecture) is no deadline."""
    o = c.get("overdue") or {}
    if not o.get("due_words"):
        return []
    out = []
    for pat in c["dates"]["patterns"]:
        for m in re.finditer(pat, line):
            if not re.search(o["due_words"], line[max(0, m.start() - int(o.get("window", 0))):m.start()]):
                continue
            got = _dates(m.group(0), now.date(), c)
            if not got:
                continue
            t = re.match(o["time"], line[m.end():]) if o.get("time") else None
            at = dt.time(int(t.group("h")), int(t.group("mi"))) if t else _hm(o.get("day_end", "23:59"))
            out.append(dt.datetime.combine(got[0], at))
    return out


def _overdue(text: str, now: dt.datetime, c: dict) -> dt.datetime | None:
    """When the text's last deadline was, if every deadline it gives is already past; else None."""
    points = [p for l in text.splitlines() for p in _due_points(l, now, c)]
    return max(points) if points and all(p < now for p in points) else None


def _subjects(text: str, c: dict) -> set[str]:
    """The numbered things a text names ('coursework 1', 'CW1', 'coursework1.pdf' are one:
    finished.subject, with finished.aliases), as keys."""
    f = c.get("finished") or {}
    if not f.get("subject"):
        return set()
    alias = {k.lower(): v.lower() for k, v in (f.get("aliases") or {}).items()}
    out = set()
    for m in re.finditer(f["subject"], text):
        name = re.sub(r"\s+", " ", m.group("name").lower())
        out.add(alias.get(name, name) + "#" + str(int(m.group("n"))))
    return out


def _finished(line: str, c: dict) -> bool:
    """Whether a line says its thing is done: submitted, handed in, ticked (finished.line)."""
    return any(re.search(p, line) for p in (c.get("finished") or {}).get("line") or [])


def _behind(text: str, c: dict) -> bool:
    return any(re.search(p, text) for p in c["behind_patterns"])


def _strip_between(text: str, pair) -> str:
    if not pair:
        return text
    return re.sub(re.escape(pair[0]) + r".*?" + re.escape(pair[1]), "", text, flags=re.S)


def _lines(text: str) -> list[str]:
    return [l for l in context._bullets(text).splitlines() if l.strip()]


def _sections(text: str) -> list[tuple[str, str]]:
    return [(m.group(1).strip(), m.group(2)) for m in
            re.finditer(r"^##+ (.+?)\s*\n(.*?)(?=^##+ |\Z)", text, flags=re.M | re.S)]


def _cut(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _files(src: dict, today: str) -> list[tuple[Path, str]]:
    """(path, rel) of every file the source's glob matches, sorted."""
    root = _root(src.get("root", "vault"))
    pat = src["glob"].format(today=today)
    out = []
    for p in sorted(_glob.glob(str(root / pat), recursive=True)):
        path = Path(p)
        if path.is_file():
            out.append((path, path.relative_to(root).as_posix()))
    return out


def _fact(c, src, path, rel, title, text, today, *, order, line="", deadline=None, overdue=None) -> dict:
    text = _cut(text, c["fact_chars"])
    return {"id": _fid(src["id"], rel, line or title), "source": src["id"],
            "label": src.get("label", src["id"]).format(stem=path.stem if path else "", today=today.isoformat()),
            "root": src.get("root", "vault"), "rel": rel, "kind": src.get("kind", c["kinds"][0]),
            "title": title, "text": text, "line": line if src.get("strike") else "",
            "deadline": None if overdue else (deadline or _deadline(text, today, c)), "behind": _behind(text, c),
            "rank": src.get("rank", True) and not overdue, "order": order, "overdue": overdue}


def gather(now: dt.datetime, needs: list[dict] | None = None) -> list[dict]:
    """Every fact the sources and Orchestra give, in source order (= oldest first within one).
    What is finished is left out (Chuen, 25 Nov 2026: coursework already handed in was still
    suggested): a line that says so (finished.line), and every line, anywhere, naming the same
    numbered thing (finished.subject). A one-line fact whose deadlines are all past is overdue:
    kept, marked, never among the 3 (the card's 'still relevant?' line) until overdue.keep_days
    after it, then left out; inside a note such a line is left out of the note's text."""
    c = _c()
    done: set = set()
    facts = _gather(now, needs, c, done)
    keep_days = (c.get("overdue") or {}).get("keep_days")
    out = []
    for f in facts:
        lines, fixed = f.pop("_lines", None), f.pop("_fixed", None)
        if lines is not None:  # a note: its open lines, without those naming a finished thing
            text = "\n".join(l for l in lines if not (_subjects(l, c) & done)).strip()
            if not text:
                continue
            f = dict(f, text=_cut(text, c["fact_chars"]), behind=_behind(text, c),
                     deadline=fixed or _deadline(text, now.date(), c))
        elif _subjects(f["title"] + "\n" + f["text"], c) & done:
            continue
        if f["overdue"] and keep_days is not None and (now - f["overdue"]).total_seconds() > keep_days * 86400:
            continue
        out.append(dict(f, order=len(out)))
    return out


def _open_lines(text: str, now: dt.datetime, c: dict, done: set) -> list[str]:
    """A note's lines without the finished ones (their subjects go into done) and the past-due ones."""
    out = []
    for l in text.splitlines():
        if _finished(l, c):
            done |= _subjects(l, c)
        elif not _overdue(l, now, c):
            out.append(l)
    return out


def _line_fact(c, src, path, rel, text, now, facts, done, line="") -> None:
    """One line as a fact: none when it says it is finished (its subjects go into done)."""
    if _finished(text, c):
        done |= _subjects(text, c)
        return
    facts.append(_fact(c, src, path, rel, text, text, now.date(), order=len(facts), line=line,
                       overdue=_overdue(text, now, c)))


def _gather(now: dt.datetime, needs, c: dict, done: set) -> list[dict]:
    today = now.date()
    facts: list[dict] = []
    for src in c["sources"]:
        try:
            files = _files(src, today.isoformat())
        except (KeyError, OSError, ValueError):
            continue
        for path, rel in files:
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            body = _strip_between(_body(raw), src.get("skip_between"))
            mode = src.get("mode", "lines")
            name = re.sub(src.get("name_strip") or r"(?!)", "", path.stem).strip()
            if mode == "lines":
                part = context._section(body, src["section"]) if src.get("section") else body
                for l in _lines(part):
                    if re.match(c["struck"], l):
                        continue
                    text = re.sub(r"^\s*[-*]\s*", "", l).strip()
                    if text:
                        _line_fact(c, src, path, rel, text, now, facts, done, line=l.rstrip())
            elif mode == "note":
                parts = [context._section(body, s) for s in src.get("sections") or []]
                text = "\n".join(p for p in parts if p) or body
                if src.get("last_lines"):
                    text = "\n".join([l for l in text.splitlines() if l.strip()][-src["last_lines"]:])
                lines = _open_lines(text.strip(), now, c, done)
                text = "\n".join(lines).strip()
                if text:
                    facts.append(dict(_fact(c, src, path, rel, src.get("title", "{name}").format(name=name, stem=path.stem),
                                            text, today, order=len(facts)), _lines=lines))
            elif mode == "sections":
                upcoming = []
                for heading, sec in _sections(body):
                    ends = _dates(heading, today, c)
                    if ends and max(ends) >= today:
                        upcoming.append((heading, sec, max(ends)))
                for heading, sec, end in upcoming[:1]:
                    lines = [heading, *_open_lines(sec, now, c, done)]
                    facts.append(dict(_fact(c, src, path, rel, src.get("title", "{heading}").format(heading=heading, name=name),
                                            "\n".join(lines), today, order=len(facts), deadline=end), _lines=lines, _fixed=end))
    o = c.get("orchestra") or {}
    if o.get("use"):
        src = {"id": o["id"], "label": o["label"], "kind": o["kind"], "root": "repo"}
        for n in needs if needs is not None else _needs():
            text = str(n.get("item") or "").strip()
            if text:
                _line_fact(c, src, None, "", text, now, facts, done)
    return facts


def _needs() -> list[dict]:
    """Orchestra's needs-you items (drafts to approve, parked tasks), as the hub lists them."""
    try:
        t = snapshot.tables(["tasks"])
        return [w for w in snapshot.waiting_items(t["tasks"]) if w.get("kind") != "note"]
    except Exception:  # noqa: BLE001 -- no Orchestra state: nothing from it
        return []


def fingerprint(facts: list[dict], now: dt.datetime) -> str:
    """What the ranking depends on: the day, whether this is a study slot or a day off (the
    prompt and the rules both say so) and every fact as read (an overdue one marked)."""
    c = _c()
    return _fid(now.date().isoformat(), f"slot={in_slot(now, c)} off={day_off(now, c)}",
                *[f["id"] + f["text"] + ("|late" if f.get("overdue") else "") for f in facts])


# -- his rules --------------------------------------------------------------------------
def _hm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))


def day_off(now: dt.datetime, c: dict | None = None) -> bool:
    c = c or _c()
    return now.strftime("%A") in c["days_off"]


def in_slot(now: dt.datetime, c: dict | None = None) -> bool:
    c = c or _c()
    t = now.time()
    return any(_hm(s["from"]) <= t < _hm(s["to"]) for s in c["study_slots"])


def guard(item: dict, c: dict) -> dict | None:
    """The item with his never-rules applied: None = never shown; a send = a draft."""
    for g in c["guard"]:
        text = f'{item["title"]} {item.get("why", "")}'
        if not re.search(g["pattern"], text):
            continue
        if g["action"] == "drop":
            return None
        if g["action"] == "draft" and not (g.get("unless") and re.search(g["unless"], item["title"])):
            item = dict(item, title=c["draft_template"].format(title=item["title"]))
    return item


# -- ranking ----------------------------------------------------------------------------
def _minutes(kind: str, c: dict, asked=None) -> int:
    m = c["minutes"]
    n = asked if isinstance(asked, int) and not isinstance(asked, bool) else m["by_kind"].get(kind, m["min"])
    return max(m["min"], min(m["max"], n))


def _why(f: dict, today: dt.date, c: dict) -> str:
    w = c["why"]
    if f["deadline"]:
        return w["deadline"].format(date=f["deadline"].strftime(w["date"]), days=(f["deadline"] - today).days)
    if f["behind"]:
        return w["behind"]
    return w["waiting"].format(source=f["label"])


def rules(facts: list[dict], now: dt.datetime, c: dict | None = None) -> list[dict]:
    """The plain ranking: soonest deadline, then (in a study slot) study, then behind, then the
    oldest waiting (source order). Every rankable fact, best first."""
    c = c or _c()
    slot = in_slot(now, c)
    far = dt.date.max
    ranked = sorted((f for f in facts if f["rank"]),
                    key=lambda f: (f["deadline"] or far, 0 if slot and f["kind"] == c["study_kind"] else 1,
                                   0 if f["behind"] else 1, f["order"]))
    return [{"fact": f["id"], "title": f["title"], "why": _why(f, now.date(), c),
             "minutes": _minutes(f["kind"], c), "kind": f["kind"]} for f in ranked]


def prompt(facts: list[dict], now: dt.datetime, c: dict) -> str:
    m = c["model"]
    lines, used = [], 0
    for f in facts:
        if f.get("overdue"):  # past its deadline: the card's 'still relevant?' line, never a pick
            continue
        line = json.dumps({"id": f["id"], "from": f["label"], "kind": f["kind"],
                           "due": f["deadline"].isoformat() if f["deadline"] else None, "text": f["text"]},
                          ensure_ascii=False)
        if used + len(line) > c["facts_chars"]:
            break
        lines.append(line)
        used += len(line)
    slots = ", ".join(f'{s["from"]}-{s["to"]}' for s in c["study_slots"])
    return "\n".join(m["prompt"]).format(now=now.strftime("%H:%M"), weekday=now.strftime("%A %d %B %Y"),
                                         day_off=day_off(now, c), in_slot=in_slot(now, c), slots=slots,
                                         kinds=", ".join(c["kinds"]), n=c["ask_count"], facts="\n".join(lines))


def parse(reply, facts: list[dict], c: dict) -> list[dict]:
    """The model's reply as ranked items; raises ValueError on anything that isn't the shape asked
    for (not JSON, no items, a field of the wrong type, a source not among the facts, a kind not
    in kinds). One bad item fails the whole reply: a model that half-follows is not trusted."""
    data = json.loads(reply) if isinstance(reply, str) else reply
    if not isinstance(data, dict) or not isinstance(data.get("items"), list) or not data["items"]:
        raise ValueError("model reply: no items")
    ids = {f["id"] for f in facts}
    example = c["model"]["example"]["items"][0]
    out = []
    for it in data["items"]:
        if not isinstance(it, dict):
            raise ValueError("model reply: an item is not an object")
        for k, v in example.items():
            if not isinstance(it.get(k), type(v)) or isinstance(it.get(k), bool):
                raise ValueError(f"model reply: {k} is not a {type(v).__name__}")
        if it["source"] not in ids:
            raise ValueError(f"model reply: unknown source {it['source']!r}")
        if it["kind"] not in c["kinds"]:
            raise ValueError(f"model reply: unknown kind {it['kind']!r}")
        if not it["title"].strip():
            raise ValueError("model reply: empty title")
        out.append({"fact": it["source"], "title": it["title"].strip(), "why": it["why"].strip(),
                    "minutes": _minutes(it["kind"], c, it["minutes"]), "kind": it["kind"]})
    return out


def ask_model(text: str, c: dict) -> str:
    """One call to the local model, through local_llm (the GPU lease: a held lease raises
    LeaseBusy). Returns the reply's text. Raises on any failure."""
    if str(snapshot.REPO) not in sys.path:
        sys.path.insert(0, str(snapshot.REPO))
    import local_llm
    import model_routing
    import ollama_output
    m = c["model"]
    model = model_routing.model_for(m["job"], entry=m["entry"])
    body = {"model": model, "stream": False, "format": ollama_output.schema_from_example(m["example"]),
            "messages": [{"role": "user", "content": text}], "options": m["options"]}
    data = local_llm.http(None, m["path"], body, job=m["job"], timeout=float(m["timeout_s"]))
    return (data.get("message") or {}).get("content") or ""


def rank(facts: list[dict], now: dt.datetime, ask=None, c: dict | None = None) -> tuple[str, list[dict]]:
    """("model", items) from the model, or ("rules", items) when it can't answer or answers badly."""
    c = c or _c()
    ask = ask or ask_model
    if not any(f["rank"] for f in facts):
        return "rules", []
    try:
        return "model", parse(ask(prompt(facts, now, c), c), facts, c)
    except Exception:  # noqa: BLE001 -- down, lease held, timeout, bad JSON: the rules ranking
        return "rules", rules(facts, now, c)


# -- done / snooze state ------------------------------------------------------------------
# Every Done / Snooze is one transaction (_held): the state file's lock is taken, the state read,
# the hot.md line struck if asked, the state written, the lock let go. So two presses at once
# (two tabs, Done and Snooze on one item, two items) are taken one after the other and neither
# overwrites the other. Each write goes through its own temporary file (_replace), and a note
# that changes between our read and our write is read again, never overwritten. What cannot be
# saved safely raises Conflict: nothing is recorded, the item stays on the card, the page says why.
class Conflict(RuntimeError):
    """A Done / Snooze not saved: the lock stayed busy, the note kept changing, or the write failed."""


_held_locks: dict = {}  # lock file -> threading.Lock: this process's turn, before the OS lock


def _state_path() -> Path:
    return snapshot.REVIEW / _c()["state_file"]


def _try_lock(fh) -> bool:
    try:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    try:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_UN)
    except OSError:
        pass


@contextlib.contextmanager
def _held(name: str, c: dict):
    """Hold one named lock (this process's threads, then other processes through an OS lock on a
    file in txn.lock_dir) for the body; Conflict when it is not free within txn.lock_wait_s."""
    t = c["txn"]
    lp = snapshot.REVIEW / t["lock_dir"] / (name + t["lock_suffix"])
    with _lock:
        tl = _held_locks.setdefault(str(lp), threading.Lock())
    wait = float(t["lock_wait_s"])
    deadline = time.monotonic() + wait
    if not tl.acquire(timeout=wait):
        raise Conflict(c["words"]["busy_state"])
    try:
        lp.parent.mkdir(parents=True, exist_ok=True)
        with open(lp, "a+b") as fh:
            while not _try_lock(fh):
                if time.monotonic() >= deadline:
                    raise Conflict(c["words"]["busy_state"])
                time.sleep(t["lock_poll_ms"] / 1000)
            try:
                yield
            finally:
                _unlock(fh)
    finally:
        tl.release()


def _replace(p: Path, data: bytes, c: dict) -> None:
    """Write p through a temporary file of its own (never a name another write shares), retrying
    the swap while Windows holds p open (a reader); Conflict when it still fails."""
    t = c["txn"]
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=t["tmp_prefix"] + p.name + ".", suffix=t["tmp_suffix"])
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        for n in range(max(1, int(t["replace_tries"]))):
            try:
                os.replace(tmp, p)
                return
            except OSError as e:
                why = e
                if n + 1 < t["replace_tries"]:
                    time.sleep(t["replace_wait_ms"] / 1000)
        raise Conflict(c["words"]["save_failed"].format(why=f"{type(why).__name__}: {why}"))
    finally:
        try:
            os.unlink(tmp)  # still there only when the swap failed: our own temporary file
        except OSError:
            pass


def _fresh_state(s, now: dt.datetime) -> dict:
    day = now.date().isoformat()
    if not isinstance(s, dict) or s.get("day") != day:
        s = {"day": day}
    for k in ("done", "snoozed"):
        if not isinstance(s.get(k), dict):
            s[k] = {}
    return s


def load_state(now: dt.datetime) -> dict:
    """{"day", "done": {id: when}, "snoozed": {id: until}}; a new day starts empty."""
    try:
        s = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    return _fresh_state(s, now)


def _load_for_write(now: dt.datetime, c: dict) -> dict:
    """The state to change: as load_state, but a file that is there and cannot be read now (held
    open, access denied) is tried again and then refused -- never taken for an empty state and
    written over, which would drop every other Done of the day."""
    p, t = _state_path(), c["txn"]
    for n in range(max(1, int(t["replace_tries"]))):
        try:
            raw = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            return _fresh_state({}, now)
        except OSError as e:
            why = e
            time.sleep(t["replace_wait_ms"] / 1000)
            continue
        try:
            return _fresh_state(json.loads(raw), now)
        except ValueError:
            return _fresh_state({}, now)  # not JSON: nothing in it to keep
    raise Conflict(c["words"]["save_failed"].format(why=f"{type(why).__name__}: {why}"))


def _save_state(s: dict, c: dict | None = None) -> None:
    c = c or _c()
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    _replace(p, json.dumps(s, indent=1, ensure_ascii=False).encode("utf-8"), c)


def hidden(state: dict, now: dt.datetime) -> set:
    out = set(state.get("done", {}))
    for fid, until in state.get("snoozed", {}).items():
        try:
            if dt.datetime.fromisoformat(until) > now:
                out.add(fid)
        except (TypeError, ValueError):
            pass
    return out


def _struck(raw: str, fact: dict, now: dt.datetime, c: dict) -> str | None:
    """The note's text with the fact's line struck, or None when it no longer holds that line."""
    lines = raw.splitlines(keepends=True)
    for i, l in enumerate(lines):
        body = l.rstrip("\r\n")
        if body != fact["line"]:
            continue
        m = re.match(r"^(\s*[-*]\s*)(.*)$", body)
        if not m:
            return None
        s = c["strike"]
        when = s["date"].format(d=now.day, mon=now.strftime("%b"))
        lines[i] = s["template"].format(lead=m.group(1), text=m.group(2), date=when) + l[len(body):]
        return "".join(lines)
    return None


def _read_now(p: Path) -> bytes | None:
    """The note as it is just before the swap (its own function, so a test can edit in between)."""
    try:
        return p.read_bytes()
    except OSError:
        return None


def _tries(fn, c: dict):
    """fn() tried txn.replace_tries times, txn.replace_wait_ms apart, while Windows says the file
    is in use (PermissionError); FileExistsError / FileNotFoundError are answers, not retried."""
    t = c["txn"]
    n_max = max(1, int(t["replace_tries"]))
    for n in range(n_max):
        try:
            return fn()
        except (FileExistsError, FileNotFoundError):
            raise
        except OSError as e:
            why = e
            if n + 1 < n_max:
                time.sleep(t["replace_wait_ms"] / 1000)
    raise Conflict(c["words"]["save_failed"].format(why=f"{type(why).__name__}: {why}"))


def _place(src: Path, dst: Path) -> None:
    """Move src to dst, never over a dst that is there (FileExistsError instead): rename on
    Windows refuses an existing target; elsewhere a hard link does, then src goes."""
    if os.name == "nt":
        os.rename(src, dst)
    else:
        os.link(src, dst)
        os.unlink(src)


def _asides(p: Path, c: dict) -> list[Path]:
    t = c["txn"]
    return sorted(p.parent.glob(_glob.escape(t["tmp_prefix"] + p.name + ".") + "*" + _glob.escape(t["aside_suffix"])),
                  key=lambda q: q.stat().st_mtime_ns)


def _recover(p: Path, c: dict) -> None:
    """A note left moved aside (the hub stopped between the two steps of _swap_note): put the
    newest copy back when the note itself is gone. Copies beside a note that is there are kept."""
    if p.exists():
        return
    for q in reversed(_asides(p, c)):
        try:
            _place(q, p)
            return
        except FileExistsError:
            return
        except OSError:
            continue


def _swap_note(p: Path, got: bytes, data: bytes, c: dict, label: str) -> bool:
    """p becomes data only if it is still byte for byte got, with no moment in which another
    program's save can be written over: the note is first moved aside (one rename; a save after
    it makes a new file and is never touched), the moved copy is compared, and data is put in
    place only where no file has appeared meanwhile. False (p as the other program left it) when
    it changed; Conflict when it cannot be done or a copy had to be kept (txn.aside_suffix)."""
    t = c["txn"]
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=t["tmp_prefix"] + p.name + ".", suffix=t["tmp_suffix"])
    tmp = Path(tmp)
    aside = Path(str(tmp)[: -len(t["tmp_suffix"])] + t["aside_suffix"]) if t["tmp_suffix"] else \
        Path(str(tmp) + t["aside_suffix"])
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if _read_now(p) != got:  # changed since it was read: no need to move it
            return False
        try:
            _tries(lambda: os.replace(p, aside), c)  # aside is our own fresh name: nothing there
        except FileNotFoundError:
            return False
        _moved(p)
        held = aside.read_bytes()
        if held != got:  # saved between the comparison and the move: put his version back
            try:
                _tries(lambda: _place(aside, p), c)
            except FileExistsError:  # and saved again since: the newest stays, the other is kept
                raise Conflict(c["words"]["note_kept"].format(source=label, copy=aside.name))
            return False
        try:
            _tries(lambda: _place(tmp, p), c)
        except FileExistsError:  # a save landed while it was aside: his stays, ours is not written
            _unlink(aside)  # what was moved aside is exactly what was read (got): nothing lost
            return False
        except Conflict:
            try:
                _place(aside, p)  # could not put ours in: the note goes back as it was
            except OSError:
                raise Conflict(c["words"]["note_kept"].format(source=label, copy=aside.name))
            raise
        _unlink(aside)
        return True
    finally:
        _unlink(tmp)  # still there only when ours was not put in place


def _unlink(p: Path) -> None:
    try:
        os.unlink(p)
    except OSError:
        pass


def _moved(p: Path) -> None:
    """Called once the note is moved aside, before the comparison (a test saves the note here)."""


def _strike(fact: dict, now: dt.datetime, c: dict) -> tuple | None:
    """strike(), returning (path, bytes before, bytes after, label) when it struck, else None."""
    if not fact.get("line"):
        return None
    p = _root(fact["root"]) / fact["rel"]
    label = fact.get("label") or p.name
    with _held("note-" + _fid(p.resolve()), c):
        _recover(p, c)
    for _ in range(max(1, int(c["txn"]["note_tries"]))):
        try:
            got = p.read_bytes()
            new = _struck(got.decode("utf-8"), fact, now, c)
        except (OSError, UnicodeDecodeError):
            return None
        if new is None:
            return None
        new = new.encode("utf-8")
        with _held("note-" + _fid(p.resolve()), c):
            if _swap_note(p, got, new, c, label):
                return p, got, new, label
    raise Conflict(c["words"]["note_changed"].format(source=label))


def strike(fact: dict, now: dt.datetime, c: dict | None = None) -> bool:
    """Strike the fact's line in its note, only when the note still holds exactly that line.
    The note is written only if it is byte for byte what was read (Obsidian or Chuen may save it
    meanwhile, even during the write: see _swap_note); a note that changed is read again,
    txn.note_tries times, then Conflict."""
    return _strike(fact, now, c or _c()) is not None


def _unstrike(done: tuple, why: Conflict, c: dict) -> None:
    """The Done could not be recorded after its line was struck: put the note back as it was
    (only if it is still exactly what the strike wrote), so a failure leaves nothing changed.
    A note edited since keeps its strike and the reason says so."""
    p, before, after, label = done
    try:
        with _held("note-" + _fid(p.resolve()), c):
            if _swap_note(p, after, before, c, label):
                return
    except Conflict:
        pass
    raise Conflict(c["words"]["struck_not_saved"].format(source=label, why=why))


def act(action: str, fid: str, now: dt.datetime, facts: dict | None = None) -> dict:
    """Done or snooze one fact, as one transaction (see Conflict above). facts: id -> fact
    (default: the card last built). Done strikes its hot.md line when it came from there and
    still matches; either way it is recorded. An item already done today stays done (a Snooze
    or a second Done after it changes nothing). Raises Conflict when it could not be saved."""
    c = _c()
    facts = _last if facts is None else facts
    if action not in ("done", "snooze") or not isinstance(fid, str) or not fid:
        raise ValueError("action is done or snooze, with an id")
    out = {"ok": True, "id": fid, "action": action, "struck": False}
    with _held(c["txn"]["state_lock"], c):
        s = _load_for_write(now, c)
        if fid in s["done"]:
            return dict(out, already=True, said=c["words"]["already_done"])
        struck = None
        if action == "done":
            f = facts.get(fid)
            struck = _strike(f, now, c) if f else None  # a Conflict here records nothing
            out["struck"] = struck is not None
            s["done"][fid] = now.isoformat(timespec="seconds")
        else:
            s["snoozed"][fid] = (now + dt.timedelta(minutes=c["snooze_minutes"])).isoformat(timespec="seconds")
        try:
            _save_state(s, c)
        except (Conflict, OSError) as e:
            why = e if isinstance(e, Conflict) else \
                Conflict(c["words"]["save_failed"].format(why=f"{type(e).__name__}: {e}"))
            if struck:
                _unstrike(struck, why, c)  # the note back as it was, else a reason naming the strike
            if why is e:
                raise
            raise why from e
    return out


# -- choosing the 3 -------------------------------------------------------------------------
def pick(ranked: list[dict], facts: list[dict], now: dt.datetime, state: dict, c: dict | None = None,
         fill: list[dict] | None = None) -> list[dict]:
    """The first count items his rules allow, from ranked then fill; one per fact."""
    c = c or _c()
    by = {f["id"]: f for f in facts}
    off, gone = day_off(now, c), hidden(state, now)
    urgent = now.date() + dt.timedelta(days=c["urgent_days"])
    out, seen = [], set()
    for it in [*ranked, *(fill or [])]:
        f = by.get(it["fact"])
        if not f or f["id"] in seen or f["id"] in gone or f.get("overdue"):
            continue
        if off and (it["kind"] == c["study_kind"] or f["kind"] == c["study_kind"]
                    or not (f["deadline"] and f["deadline"] <= urgent)):
            continue
        g = guard(it, c)
        if g is None:
            continue
        seen.add(f["id"])
        # due: the fact's deadline (a date, or None), for the live page's Today card
        out.append(dict(g, id=f["id"], source=f["label"], link=link(f), line=f["line"], due=f["deadline"]))
        if len(out) >= c["count"]:
            break
    return out


def link(f: dict) -> str:
    c = _c()
    if not f.get("rel"):
        return ""
    if f["root"] == "vault":
        o = c["obsidian"]
        vault = o.get("vault_name") or context.VAULT.name
        rel = f["rel"][:-3] if f["rel"].endswith(".md") else f["rel"]
        return o["uri"].format(vault=urllib.parse.quote(vault, safe=""), file=urllib.parse.quote(rel, safe=""))
    return c["file_uri"].format(path=urllib.parse.quote((_root(f["root"]) / f["rel"]).as_posix(), safe="/:"))


# -- what the card shows ------------------------------------------------------------------
def _remember(facts: list[dict]) -> None:
    global _last
    _last = {f["id"]: f for f in facts}


def _kept_path(c: dict) -> Path | None:
    return snapshot.REVIEW / c["keep_file"] if c.get("keep_file") else None


def _kept(fp: str, c: dict) -> dict | None:
    """The model's ranking for these inputs as last saved (keep_file), so a restarted hub shows
    the same 3 and does not ask again; None when it was for other inputs or is unreadable."""
    p = _kept_path(c)
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p else None
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("fp") != fp or not isinstance(data.get("ranked"), list):
        return None
    return {"at": time.monotonic(), "mode": "model", "ranked": data["ranked"], "tried": time.monotonic()}


def _keep(fp: str, ranked: list[dict], c: dict) -> None:
    p = _kept_path(c)
    if not p:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        _replace(p, json.dumps({"fp": fp, "ranked": ranked}, ensure_ascii=False).encode("utf-8"), c)
    except (Conflict, OSError):
        pass  # kept in memory only: a restart asks the model once more


def _background(fp: str, facts: list[dict], now: dt.datetime, ask) -> None:
    try:
        c = _c()
        mode, ranked = rank(facts, now, ask, c)
        with _lock:
            had = _mem.get(fp)
            if mode != "model" and had and had["mode"] == "model":
                had["tried"] = time.monotonic()  # a busy model never takes back the answer it gave
            else:
                _mem[fp] = {"at": time.monotonic(), "mode": mode, "ranked": ranked, "tried": time.monotonic()}
        if mode == "model":
            _keep(fp, ranked, c)
    finally:
        with _lock:
            _running.discard(fp)


def current(now: dt.datetime, needs: list[dict] | None = None, *, model_up: bool = True, ask=None,
            wait: bool = False) -> dict:
    """The card's data: {"mode", "items", "overdue", "facts", "day_off"}. The model's ranking for
    these facts when there is one; else the rules now, and (model_up, model enabled) one
    background ranking, or with wait=True the model's answer before returning (the CLI).
    stable (Chuen, 25 Nov 2026: a different 3 on each reload): the model's answer stands, saved
    in keep_file, until the facts change, and is not asked again meanwhile; without it, it is
    asked again after suggest_refresh_minutes. A failed ask never replaces an answer."""
    c = _c()
    facts = gather(now, needs)
    _remember(facts)
    fp = fingerprint(facts, now)
    state = load_state(now)
    base = rules(facts, now, c)
    kept = None if fp in _mem else _kept(fp, c)
    with _lock:
        if kept and fp not in _mem:
            _mem[fp] = kept
        hit = _mem.get(fp)
        fresh = bool(hit and hit["mode"] == "model"
                     and (c.get("stable") or time.monotonic() - hit["at"] < c["suggest_refresh_minutes"] * 60))
        retry = not hit or time.monotonic() - hit["tried"] >= (
            c["suggest_refresh_minutes"] if hit["mode"] == "model" else c["busy_retry_minutes"]) * 60
        start = (not fresh and retry and model_up and c["model"]["enabled"] and fp not in _running
                 and any(f["rank"] for f in facts))
        if start:
            _running.add(fp)
    if start:
        if wait:
            _background(fp, facts, now, ask)
        else:
            threading.Thread(target=_background, args=(fp, facts, now, ask), daemon=True).start()
    with _lock:
        hit = _mem.get(fp)
    mode, ranked = (hit["mode"], hit["ranked"]) if hit and hit["mode"] == "model" else ("rules", base)
    items = pick(ranked, facts, now, state, c, fill=base)
    gone = hidden(state, now)
    late = sorted((f for f in facts if f.get("overdue") and f["id"] not in gone), key=lambda f: f["overdue"])
    overdue = [{"id": f["id"], "title": f["title"], "source": f["label"], "link": link(f), "was": f["overdue"]}
               for f in late[:int((c.get("overdue") or {}).get("max", len(late)))]]
    return {"mode": mode, "items": items, "overdue": overdue, "facts": facts, "day_off": day_off(now, c)}


def card(data: dict) -> str:
    """The card's HTML (v3 mission-board style): three cards, each title, why, time pill, source
    link, Done and Snooze; the mode; a "why these?" list of the facts the ranking was given."""
    c = _c()
    w = c["words"]
    mode = w["mode_model"] if data["mode"] == "model" else w["mode_rules"]
    url = _e(c["http_path"])
    items = []
    for it in data["items"]:
        src = (f'<a class="src" href="{_e(it["link"])}">{_e(it["source"])}</a>' if it["link"]
               else f'<span class="src">{_e(it["source"])}</span>')
        items.append(
            f'<li class="sg {_e(it["kind"])}" data-id="{_e(it["id"])}"><b class="t">{_e(it["title"])}</b>'
            f'<span class="why">{_e(it["why"])}</span>'
            f'<span class="meta"><span class="pill">{_e(w["minutes"].format(n=it["minutes"]))}</span>{src}</span>'
            f'<span class="acts"><button type="button" data-suggest="done" data-id="{_e(it["id"])}" data-url="{url}">'
            f'{_e(w["done"])}</button><button type="button" data-suggest="snooze" data-id="{_e(it["id"])}" '
            f'data-url="{url}">{_e(w["snooze"])}</button></span>'
            f'<span class="sg-said" role="status" data-sg-said="{_e(it["id"])}" data-busy="{_e(w["busy"])}"></span></li>')
    if items:
        body = f'<ul class="do-next">{"".join(items)}</ul>'
    else:
        body = f'<div class="none">{_e(w["day_off"] if data["day_off"] else w["none"])}</div>'
    o = c.get("overdue") or {}
    late = []
    for it in data.get("overdue") or []:
        text = o["row"].format(title=it["title"], date=it["was"].strftime(c["why"]["date"]))
        name = f'<a href="{_e(it["link"])}">{_e(text)}</a>' if it["link"] else _e(text)
        late.append(f'<li data-id="{_e(it["id"])}"><span class="t">{name}</span>'
                    f'<button type="button" data-suggest="done" data-id="{_e(it["id"])}" data-url="{url}">{_e(o["done"])}</button>'
                    f'<span class="sg-said" role="status" data-sg-said="{_e(it["id"])}" data-busy="{_e(w["busy"])}"></span></li>')
    if late:
        body += f'<div class="sg-late"><span class="sg-late-h">{_e(o["heading"])}</span><ul>{"".join(late)}</ul></div>'
    given = "".join(f'<li><b>{_e(f["label"])}</b> {_e(_cut(f["text"], 160))}</li>' for f in data["facts"])
    facts = (f'<details class="why-these"><summary>{_e(w["why_toggle"])}</summary>'
             f'<ul>{given or "<li>" + _e(w["no_facts"]) + "</li>"}</ul></details>')
    return f'<span class="sg-mode">{_e(mode)}</span>{body}{facts}'


def show(data: dict) -> str:
    """The suggestions as plain text, for the terminal."""
    c = _c()
    w = c["words"]
    out = [w["mode_model"] if data["mode"] == "model" else w["mode_rules"]]
    for n, it in enumerate(data["items"], 1):
        out.append(f'{n}. {it["title"]} ({w["minutes"].format(n=it["minutes"])}, {it["kind"]}, {it["source"]})')
        out.append(f'   {it["why"]}')
    if not data["items"]:
        out.append(w["day_off"] if data["day_off"] else w["none"])
    o = c.get("overdue") or {}
    for it in data.get("overdue") or []:
        out.append(f'{o["heading"]} ' + o["row"].format(title=it["title"], date=it["was"].strftime(c["why"]["date"])))
    return "\n".join(out)


def main(dry_run: bool = True) -> int:
    """python -m atrium suggest [--dry-run]: today's suggestions, the model asked and waited for
    when Ollama answers. Writes nothing (the card's buttons are the only writers)."""
    sys.stdout.reconfigure(encoding="utf-8")
    from . import board
    up = board._ollama() is not None
    print(show(current(dt.datetime.now(), model_up=up, wait=True)))
    return 0
