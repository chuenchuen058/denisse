"""The error log: every wrong or partial part of a study session, one table row each.

Chuen (16 Nov 2026): study beyond Anki needs a record of how he goes wrong. The log is one
note in the Don area (session.json errorlog.file), append-only: rows are added at the end,
never edited or removed, and a row is written the moment the part is marked.

    path(paths)                       the note's path
    append(paths, rows, today)        add rows (dicts with session.json errorlog.columns); returns the path
    read(paths)                       every row, as dicts
    slips(paths)                      {(module, week): rows} -- what the interleaved picker weights by
    summary(paths, module)            one line for `weak`, '' when the log has nothing on the module
"""
from __future__ import annotations

import collections
import datetime as dt
import os
import re

from . import don
from .conf import Module, Paths
from .session_conf import S

_L = S["errorlog"]


def path(paths: Paths) -> str:
    return os.path.join(paths.don_dir, _L["file"].format(**don.ctx()))


def _cell(value) -> str:
    """One table cell: one line, the pipe escaped so it cannot split the row."""
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip().replace("|", "\\|")


def _front(today: dt.date) -> str:
    c = don.ctx(today=today.isoformat())
    c["name"] = _L["name"].format(**c)
    return "\n".join(line.format(**c) for line in _L["front"]) + "\n"


def append(paths: Paths, rows: list, today: dt.date | None = None) -> str:
    """Add `rows` at the end of the note (the heading and table header first when it is new)."""
    today = today or dt.date.today()
    target = path(paths)
    if not rows:
        return target
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fresh = not os.path.exists(target) or os.path.getsize(target) == 0
    lines = [_L["row"].format(**{k: _cell(row.get(k, "")) for k in _L["columns"]}) for row in rows]
    with open(target, "a", encoding="utf-8", newline="\n") as f:
        if fresh:
            f.write(_front(today))
        elif not _ends_with_newline(target):
            f.write("\n")
        f.write("\n".join(lines) + "\n")
    return target


def _ends_with_newline(target: str) -> bool:
    with open(target, "rb") as f:
        f.seek(0, os.SEEK_END)
        if f.tell() == 0:
            return True
        f.seek(-1, os.SEEK_END)
        return f.read(1) == b"\n"


def _split(line: str) -> list:
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def read(paths: Paths) -> list:
    try:
        with open(path(paths), encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    header = _L["front"][-2]
    out, seen_header = [], False
    for line in lines:
        if not line.startswith("|"):
            continue
        if line.strip() == header.strip():
            seen_header = True
            continue
        if not seen_header or set(line.replace("|", "").strip()) <= set("-: "):
            continue
        cells = _split(line)
        if len(cells) == len(_L["columns"]):
            out.append(dict(zip(_L["columns"], cells)))
    return out


def slips(paths: Paths) -> dict:
    """{(module title lower case, week): how many rows} -- what the interleaved picker weights by."""
    counts: collections.Counter = collections.Counter()
    for row in read(paths):
        if row["week"].isdigit():
            counts[(row["module"].casefold(), int(row["week"]))] += 1
    return dict(counts)


def summary(paths: Paths, module: Module) -> str:
    rows = [r for r in read(paths) if r["module"].casefold() == module.title.casefold()]
    if not rows:
        return ""
    weeks = collections.Counter(r["week"] for r in rows if r["week"]).most_common(_L["top_types"])
    types = collections.Counter(r["mistake"] for r in rows if r["mistake"]).most_common(_L["top_types"])
    return _L["weak_line"].format(
        n=len(rows), module=module.title,
        weeks=_L["sep"].join(_L["weak_week"].format(week=w, n=n) for w, n in weeks),
        types=_L["sep"].join(_L["weak_type"].format(type=t, n=n) for t, n in types))
