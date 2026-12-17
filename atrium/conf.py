"""atrium/config.json: every limit, path, name and sentence atrium/ uses (AGENTS.md Rule 0).

    conf.load()["capture"]["every_tokens"]

ATRIUM_CONFIG points at another copy (tests do). Keys starting with "_" are notes.
Read fresh on every call, so a changed file takes effect on the next run, except inside
`with conf.held():` (one live page build), where it is read once for that thread and every
call shares that copy: the build asks for a section ~1500 times, and parsing the file each
time was two thirds of the page's build time (15 Nov 2026). Treat what it returns as read-only.

atrium/config_defaults.json holds the blocks a config copy older than a card may lack. A card's
block is config.json's laid over the defaults file's (layered()), by one of two documented rules
(overlay()). The defaults file is held the same way as config.json: once per thread inside
held(), fresh on every call outside it, so the next build sees an edit to either file. Every
module asks here; none reads the defaults file or lays one block over another itself (ROADMAP
'Centralize configuration overlays', Codex 23 Nov 2026).
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
from pathlib import Path

DEFAULT = Path(__file__).with_name("config.json")
DEFAULTS = Path(__file__).with_name("config_defaults.json")
_held = threading.local()
_UNREAD = object()  # held() has not needed the defaults file yet


def path() -> Path:
    return Path(os.environ.get("ATRIUM_CONFIG") or DEFAULT)


def _read() -> dict:
    with open(path(), encoding="utf-8-sig") as f:
        return named(json.load(f))


def _read_defaults() -> dict:
    """The defaults file, or {} when it is missing, unreadable or not an object: a defaults file
    is a fallback, so its loss leaves config.json's own keys standing."""
    try:
        with open(DEFAULTS, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return named(data) if isinstance(data, dict) else {}


# -- names another part of Denisse owns ------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
_files: dict = {}  # path -> (mtime_ns, parsed JSON or None)


def _json_file(p: Path):
    """A JSON file, parsed once per change (None when missing or unreadable)."""
    try:
        stamp = p.stat().st_mtime_ns
    except OSError:
        return None
    hit = _files.get(p)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        with open(p, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    _files[p] = (stamp, data)
    return data


def names() -> dict:
    """{word: name} from config_defaults.json "names": each a key path into another JSON file
    in the repo (the study tutor's display name is tutor/tutor.json "name"), else its fallback."""
    data = _json_file(DEFAULTS)
    spec = (data.get("names") if isinstance(data, dict) else None) or {}
    out = {}
    for word, where in (spec.items() if isinstance(spec, dict) else ()):
        if _note(word) or not isinstance(where, dict):
            continue
        node = _json_file(ROOT / where["file"]) if where.get("file") else None
        for k in where.get("key") or []:
            node = node.get(k) if isinstance(node, dict) else None
        out[word] = node if isinstance(node, str) and node.strip() else str(where.get("fallback", ""))
    return out


def named(v, words: dict | None = None):
    """v with every "{word}" of names() in its strings (not its keys) replaced."""
    words = names() if words is None else words
    if not words:
        return v
    if isinstance(v, str):
        for word, name in words.items():
            v = v.replace("{" + word + "}", name)
        return v
    if isinstance(v, dict):
        return {k: named(x, words) for k, x in v.items()}
    if isinstance(v, list):
        return [named(x, words) for x in v]
    return v


def load() -> dict:
    data = getattr(_held, "data", None)
    return data if data is not None else _read()


def section(name: str) -> dict:
    return load()[name]


def defaults() -> dict:
    """atrium/config_defaults.json (held like load(): read at most once per held() build)."""
    if getattr(_held, "data", None) is None:
        return _read_defaults()
    if getattr(_held, "defaults", _UNREAD) is _UNREAD:
        _held.defaults = _read_defaults()
    return _held.defaults


@contextlib.contextmanager
def held():
    """Read the config once for everything this thread does inside (nested: the outer read)."""
    if getattr(_held, "data", None) is not None:
        yield
        return
    _held.data = _read()
    _held.defaults = _UNREAD  # read on first need: a build that asks no default never opens it
    try:
        yield
    finally:
        _held.data = None
        _held.defaults = _UNREAD


# -- overlays -------------------------------------------------------------------------
def _own(v):
    """A copy of a defaults value (dicts and lists all the way down, notes dropped), so a caller
    changing what it was given never changes the defaults held for the rest of the build."""
    if isinstance(v, dict):
        return {k: _own(x) for k, x in v.items() if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(v, list):
        return [_own(x) for x in v]
    return v


def _note(k) -> bool:
    return isinstance(k, str) and k.startswith("_")


def _deep(base, top):
    if not (isinstance(base, dict) and isinstance(top, dict)):
        return top
    out = {k: _own(v) for k, v in base.items() if not _note(k)}
    for k, v in top.items():
        if not _note(k):
            out[k] = _deep(out[k], v) if k in out else v
    return out


def _flat(base, top) -> dict:
    """top's keys over base's, one level; notes dropped. A top that is not an object (a broken
    block) raises TypeError, as it always did, so the card that reads it says so."""
    base, top = base or {}, top or {}
    if not isinstance(top, dict) or not isinstance(base, dict):
        raise TypeError(f"config block is {type(top if not isinstance(top, dict) else base).__name__}, not an object")
    out = {k: _own(v) for k, v in base.items() if not _note(k)}
    out.update({k: v for k, v in top.items() if not _note(k)})
    return out


def _at(d, parts):
    for p in parts:
        d = d.get(p) if isinstance(d, dict) else None
    return d


def overlay(base, top, keys: tuple[str, ...] | None = None):
    """top laid over base. Two rules, both dropping "_" notes:

    keys None (deep): dict by dict all the way down; anything that is not a dict on both sides
    (a list, a number, a word) is top's. A top that is not a dict is returned as it is.

    keys given (flat): top's keys over base's one level only, then each named block (a dotted
    path, "work.words": a block inside one) is itself laid one level, key by key; every other
    nested block is top's whole when top has it. The named blocks are always there ({} when
    neither side has them).
    """
    if keys is None:
        return _deep(base, top)
    out = _flat(base, top)
    for name in sorted(keys, key=lambda n: n.count(".")):  # a block before the blocks inside it
        parts = name.split(".")
        holder = _at(out, parts[:-1]) if len(parts) > 1 else out
        if isinstance(holder, dict):
            holder[parts[-1]] = _flat(_at(base, parts), _at(top, parts))
    return out


def layered(default_at: tuple[str, ...], config_at: tuple[str, ...],
            keys: tuple[str, ...] | None = None):
    """config.json's block at config_at laid over the defaults file's at default_at (overlay()).

    The defaults block is {} when the file or any key on the way is missing. config.json is
    walked strictly up to its last key (a config with no "live" -> "board" fails as before); the
    last key may be missing, empty or null (an older config copy): the defaults then stand."""
    base = _at(defaults(), default_at)
    node = load()
    for k in config_at[:-1]:
        node = node[k]
    top = node.get(config_at[-1]) or {}
    return overlay(base if isinstance(base, dict) else {}, top, keys)
