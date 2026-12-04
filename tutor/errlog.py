"""The error log: every mistake a mock exam or a code drill found, per module.

One JSON file per module in the Don data folder (tutor.json errors.file),
newest last, capped at errors.keep. mock.py and drill.py append; nothing
here names a module, a path or a sentence.

    add(paths, module, entries, today)   append [{source, text, ...}]; returns the file written
    load(paths, module)                  the entries, oldest first
"""
from __future__ import annotations

import datetime as dt

from . import don
from .conf import CONFIG, Module, Paths

_E = CONFIG["errors"]


def name(module: Module) -> str:
    return _E["file"].format(slug=module.slug)


def load(paths: Paths, module: Module) -> list:
    data = don.load_json(paths, name(module)) or {}
    return list(data.get("entries", []))


def add(paths: Paths, module: Module, entries: list, today: dt.date | None = None) -> str | None:
    """Append `entries` (dicts with at least `source` and `text`); None when there is nothing to add."""
    if not entries:
        return None
    today = today or dt.date.today()
    kept = (load(paths, module) + [{"date": today.isoformat(), **e} for e in entries])[-_E["keep"]:]
    return don.save_json(paths, name(module), {"module": module.title, "code": module.code,
                                               "updated": today.isoformat(), "entries": kept})
