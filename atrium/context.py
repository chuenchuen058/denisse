"""One context pack for every agent (after Thomas's `atrium-context show --lane`).

Codex, Gemini and Copilot can't be trusted to go and read the vault, so the
agent hub hands them this pack at the top of every task instead. It holds the
live, shared state, trimmed to a per-lane budget so it never swamps the task.
Which notes, sections and line counts go in, in what order, and every budget,
priority, reserve and sentence live in atrium/config.json ("context").

The budget is for the WHOLE pack: header, headings and notices count. Space is
allocated, not first-come: every part has a guaranteed reserve (served in
priority order), may then grow up to its cap, and a long list can't starve the
sections after it. Finished items (struck through or ticked) are left out.
Anything that is missing, unreadable, stale or cut says so in the pack, with
the path of the full note. When the budget can't even hold the mandatory parts
the pack says that instead of silently dropping them.

Missing notes never raise. Read-only.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import os
import re
import sys
import time
from pathlib import Path

from . import conf

REPO = Path(__file__).resolve().parent.parent


def _vault() -> Path:
    """DENISSE_VAULT, else settings.vault() (config.json / Obsidian's own registry),
    else the fallback in atrium/config.json under the home folder."""
    if os.environ.get("DENISSE_VAULT"):
        return Path(os.environ["DENISSE_VAULT"])
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    try:
        import settings
        return Path(settings.vault())
    except Exception:
        return Path.home() / conf.section("vault")["fallback"]


VAULT = _vault()
_C = conf.section("context")
LANES = tuple(_C["lanes"])
BUDGET = dict(_C["budget"])


_reads: dict[str, tuple[tuple, str]] = {}


def _read_status(rel: str) -> tuple[str, str, float]:
    """(text, status, mtime): status is "ok", "missing" or "unreadable". Re-read only when
    the mtime or size moved: the live page reads hot.md once per section, every rebuild."""
    p = VAULT / rel
    try:
        s = p.stat()
    except (FileNotFoundError, NotADirectoryError):
        return "", "missing", 0.0
    except OSError:
        return "", "unreadable", 0.0
    try:
        hit = _reads.get(str(p))
        if hit and hit[0] == (s.st_mtime_ns, s.st_size):
            return hit[1], "ok", s.st_mtime
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", "unreadable", s.st_mtime
    _reads[str(p)] = ((s.st_mtime_ns, s.st_size), text)
    return text, "ok", s.st_mtime


def _read(rel: str) -> str:
    """A vault note's text ("" when it can't be read)."""
    return _read_status(rel)[0]


def _body(text: str) -> str:
    return re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S).strip()


def _section(text: str, heading: str) -> str:
    m = re.search(rf"^##+ {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def _bullets(text: str, last: int | None = None) -> str:
    lines = [l for l in text.splitlines() if l.lstrip().startswith(("- ", "* ", "|"))]
    lines = [l for l in lines if not re.match(r"^\|\s*-", l)]
    return "\n".join(lines[-last:] if last else lines)


def _known_only(text: str, unknown: str) -> str:
    """Drop the areas (### headings) whose every line is still unknown."""
    kept, pending = [], None
    for l in text.splitlines():
        if not l.strip() or unknown in l:
            continue
        if l.startswith("#"):
            pending = l
            continue
        if pending:
            kept.append(pending); pending = None
        kept.append(l)
    return "\n".join(kept)


def _drop_done(text: str, patterns: list[str]) -> tuple[str, int]:
    """Lines that are finished (struck through, ticked) are not context; (text, how many dropped)."""
    rx = [re.compile(p) for p in patterns]
    kept, n = [], 0
    for l in text.splitlines():
        if any(r.search(l) for r in rx):
            n += 1
        else:
            kept.append(l)
    return "\n".join(kept), n


def _shorten(line: str, limit: int, ellipsis: str) -> str:
    if not limit or len(line) <= limit:
        return line
    return line[: max(limit - len(ellipsis), 0)].rstrip() + ellipsis


def _cut_blocks(lines: list[str], limit: int, note: str) -> list[str]:
    """A blank-line-separated block longer than `limit` lines keeps its first lines and a count,
    so one long list inside a note can't take the whole section."""
    if not limit:
        return lines
    out, block = [], []

    def flush():
        if len(block) > limit:
            out.extend(block[:limit])
            out.append(note.format(n=len(block) - limit))
        else:
            out.extend(block)
        block.clear()

    for l in lines:
        if l.strip():
            block.append(l)
        else:
            flush()
            out.append("")
    flush()
    return out


@dataclasses.dataclass
class Section:
    title: str
    source: str
    status: str = "ok"          # ok | missing | unreadable | empty
    stale: str = ""             # the stale notice, when it applies
    lines: list = dataclasses.field(default_factory=list)
    done_dropped: int = 0
    shown: int = 0
    included: bool = False
    cut: bool = False
    chars: int = 0              # what this section occupies in the pack
    spec: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class Pack:
    lane: str
    budget: int
    text: str
    sections: list
    omitted: list
    too_small: bool = False

    def __str__(self) -> str:
        return self.text


def _age(seconds: float) -> str:
    return f"{seconds / 86400:.1f} d"


def _prepare(p: dict, c: dict, today: str, now: float) -> Section:
    source = p["note"].format(today=today)
    sec = Section(p["title"].format(today=today), source, spec=p)
    raw, status, mtime = _read_status(source)
    sec.status = status
    if status != "ok":
        return sec
    text = raw
    if p.get("body"):
        text = _body(text)
    if p.get("section"):
        text = _section(text, p["section"])
    if p.get("strip_heading"):
        text = re.sub(rf"\A## {re.escape(p['strip_heading'])}\s*\n", "", text)
    text, sec.done_dropped = _drop_done(text, c["done_patterns"])
    if p.get("known_only"):
        text = _known_only(text, c["unknown_marker"])
    if p.get("bullets"):
        text = _bullets(text, last=p.get("last"))
    lines = text.strip().splitlines()
    lines = [_shorten(l, p.get("line_chars", 0), c["line_ellipsis"]) for l in lines]
    lines = _cut_blocks(lines, p.get("block_max_lines", 0),
                        c["notes"]["block_cut"].replace("{source}", source))
    while lines and not lines[-1].strip():
        lines.pop()
    sec.lines = lines
    if not any(l.strip() for l in lines):
        sec.status = "empty"
    limit = p.get("stale_days")
    if limit and now - mtime > limit * 86400:
        sec.stale = c["notes"]["stale"].format(source=source, age=_age(now - mtime), limit=limit)
    return sec


def _notice(sec: Section, c: dict) -> list[str]:
    """Lines that go under the heading before the content: why it is missing, or that it may be old."""
    n = c["notes"]
    if sec.status == "missing":
        return [n["missing_optional" if sec.spec.get("optional") else "missing"].format(source=sec.source)]
    if sec.status == "unreadable":
        return [n["unreadable"].format(source=sec.source)]
    return [sec.stale] if sec.stale else []


def _head(sec: Section, c: dict) -> str:
    return "\n".join([f"\n## {sec.title}"] + _notice(sec, c))


def _fit(sec: Section, room: int, c: dict) -> list[str]:
    """The lines of `sec` that fit in `room` chars (after the heading and notices), plus the cut
    notice when some were left out. Head or tail per the part's `keep`."""
    lines = sec.lines
    if sum(len(l) + 1 for l in lines) <= room:
        sec.shown, sec.cut = sum(1 for l in lines if l.strip()), False
        return list(lines)
    total = sum(1 for l in lines if l.strip())
    note_for = lambda k: c["notes"]["cut"].format(shown=k, total=total, source=sec.source)
    tail = sec.spec.get("keep") == "tail"
    order = list(reversed(lines)) if tail else list(lines)
    taken, used, k = [], 0, 0
    room_for_lines = room - len(note_for(total)) - 1
    for l in order:
        if used + len(l) + 1 > room_for_lines:
            break
        taken.append(l)
        used += len(l) + 1
        k += 1 if l.strip() else 0
    if tail:
        taken.reverse()
    while taken and not taken[0 if tail else -1].strip():
        taken.pop(0 if tail else -1)
    k = sum(1 for l in taken if l.strip())
    sec.shown, sec.cut = k, True
    note = note_for(k)
    return ([note] + taken) if tail else (taken + [note])


def _render(sec: Section, alloc: int, c: dict) -> str:
    head = _head(sec, c)
    room = alloc - len(head) - 1
    body = _fit(sec, room, c) if sec.lines and room > 0 else []
    text = "\n".join([head] + body)
    if len(text) > alloc:  # a single line longer than the room: cut it, never overrun
        text = text[:alloc]
        sec.cut = True
    return text


def build(lane: str | None = None) -> Pack:
    c = conf.section("context")
    lane = lane or c["default_lane"]
    budget = int(BUDGET.get(lane, c["default_budget"]))
    today = dt.date.today().isoformat()
    now = time.time()
    head = [c["header"].format(lane=lane, now=dt.datetime.now().strftime(c["header_time"])), c["preamble"]]
    head_cost = len("\n".join(head)) + 2  # join to the first section + trailing newline

    secs = [_prepare(p, c, today, now) for p in c["parts"]]
    # a note that exists but has nothing open is not a section; a missing/unreadable one is, so it is seen
    cands = [s for s in secs if s.status != "empty" or s.spec.get("mandatory")]
    for s in secs:
        if s not in cands:
            s.included = False

    def need(s):
        return len(_head(s, c)) + 1 + sum(len(l) + 1 for l in s.lines)

    def floor(s):
        return min(need(s), len(_head(s, c)) + 1 + int(s.spec.get("reserve", 0) * budget))

    def ceiling(s):
        return min(need(s), len(_head(s, c)) + 1 + int(s.spec.get("cap", 1) * budget))

    by_pri = sorted(cands, key=lambda s: s.spec.get("priority", 99))
    omitted: list[Section] = []
    alloc: dict[int, int] = {}
    mandatory_short = False
    for _ in range(len(cands) + 2):  # the footer naming omissions costs room: settle it
        footer = (c["notes"]["omitted_footer"].format(
            list=", ".join(f"{s.title} ({s.source})" for s in omitted)) if omitted else "")
        remaining = budget - head_cost - (len(footer) + 1 if footer else 0)
        alloc, now_omitted, mandatory_short = {}, [], False
        for s in by_pri:
            f = floor(s)
            mand = bool(s.spec.get("mandatory"))
            if f + 1 > remaining or (not mand and f < min(need(s), c["min_section_chars"])):
                if mand:
                    mandatory_short = True
                    continue
                now_omitted.append(s)
                continue
            alloc[id(s)] = f
            remaining -= f + 1
        if [id(s) for s in now_omitted] == [id(s) for s in omitted]:
            break
        omitted = now_omitted
    if mandatory_short:
        return _too_small(c, lane, budget, head, head_cost, [s for s in by_pri if s.spec.get("mandatory")], secs)
    for s in by_pri:  # grow, most important first, up to each cap
        if id(s) in alloc:
            add = min(ceiling(s) - alloc[id(s)], remaining)
            if add > 0:
                alloc[id(s)] += add
                remaining -= add

    pieces, kept = [], []
    for s in secs:
        if id(s) in alloc:
            text = _render(s, alloc[id(s)], c)
            s.included, s.chars = True, len(text)
            pieces.append(text)
            kept.append(s)
    om = [s for s in cands if id(s) not in alloc]
    if om:
        pieces.append(c["notes"]["omitted_footer"].format(list=", ".join(f"{s.title} ({s.source})" for s in om)))
    text = "\n".join(head + pieces) + "\n"
    if len(text) > budget:  # last guard; only reachable when even the header exceeds the budget
        text = text[: max(budget - 1, 0)] + "\n"
    return Pack(lane, budget, text, secs, om)


def _too_small(c, lane, budget, head, head_cost, mandatory, secs) -> Pack:
    """The budget can't hold the header and the mandatory sections: say so, and still use the
    room for as much of them as fits (the budget holds either way)."""
    need = head_cost + sum(len(_head(s, c)) + 1 + sum(len(l) + 1 for l in s.lines) + 1 for s in mandatory)
    say = lambda names: c["notes"]["too_small"].format(budget=budget, need=need, list=", ".join(names))
    notice = say(f"{s.title} ({s.source})" for s in mandatory)
    if head_cost + len(notice) > budget:  # no room for titles too: the paths are what must be read
        notice = say(s.source for s in mandatory)
    pieces = [notice]
    remaining = budget - head_cost - len(notice) - 1
    for s in mandatory:
        if remaining > len(_head(s, c)) + 2:
            text = _render(s, min(remaining, len(_head(s, c)) + 1 + sum(len(l) + 1 for l in s.lines)), c)
            s.included, s.chars = True, len(text)
            pieces.append(text)
            remaining -= len(text) + 1
    text = "\n".join(head + pieces) + "\n"
    if len(text) > budget:
        text = text[: max(budget - 1, 0)] + "\n"
    return Pack(lane, budget, text, secs, [s for s in mandatory if not s.included], too_small=True)


def parts() -> list[tuple[str, str]]:
    """(title, text) of every configured part after its filters, before any budget."""
    c = conf.section("context")
    today, now = dt.date.today().isoformat(), time.time()
    return [(s.title, "\n".join(s.lines)) for s in (_prepare(p, c, today, now) for p in c["parts"])]


def show(lane: str | None = None) -> str:
    return build(lane).text
