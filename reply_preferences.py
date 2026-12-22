"""
How Chuen wants Denisse to talk: his standing instructions, kept as data
and read into every prompt.

"you dont have to say the file path", "keep it short and simple", "ask if
i want the path next time", "say me instead of Chuen" -- each of these was
said more than once on 2026-10-31, and the model agreed every time and
did it again the next reply. One became a task ("ask for file path next
time"), one was written into her own settings file, one into a text file
on his desk. None of those is where an instruction about how to reply
belongs. This store is.

Two ways in: the model's reply_preference tool (for anything worded in a
way nobody listed), and the fast path in brain.py (phrases in
tool_policy.json, so it works with Ollama down and answers at once). One
way out: prompt_block() is appended to the system prompt on every turn, so
the preferences are in front of the model whenever it writes a reply.
Nothing here is persisted into the conversation.

The file is private (memory/, gitignored). Capped so a wrong one can't
pile up unseen: the oldest goes when a new one arrives past the cap, and
"forget that" removes one by its words. The cap, the words and every
sentence returned are data: runtime.defaults.json "reply_preferences",
overridden in config.json settings.runtime (AGENTS.md Rule 0).

Reads and saves go through safe_json: the tray, scripts/ask.py and the eval
all write this file, and a read that failed used to count as "nothing
saved", so the next add wrote one preference over all the others.
"""

import datetime
import os
import re
import threading

import runtime_config
import safe_json

ROOT = os.path.dirname(os.path.abspath(__file__))
# DENISSE_REPLY_PREFERENCES points the store elsewhere (the checks sandbox,
# the eval's scratch folder); the default is private, under memory/.
FILE = os.environ.get("DENISSE_REPLY_PREFERENCES") or os.path.join(ROOT, "memory", "reply_preferences.json")

_lock = threading.Lock()
_WORD = re.compile(r"[a-z0-9']+")


def _cfg() -> dict:
    return runtime_config.get("reply_preferences")


def _say(key, /, **fields) -> str:
    return runtime_config.wording("reply_preferences", key, **fields)


def _words(text: str) -> set:
    return set(_WORD.findall((text or "").lower()))


def _read() -> list:
    """The saved preferences. A damaged file is kept aside by safe_json and
    reads as none; one that can't be opened raises OSError."""
    data = safe_json.read_json(FILE, [])
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"].strip()]


def load() -> list:
    """[{"text": ..., "at": ...}, ...], oldest first. Unreadable -> []."""
    try:
        return _read()
    except OSError:
        return []


def _save(items: list) -> None:
    safe_json.write_json_atomic(FILE, items, indent=2, ensure_ascii=False)


def _clean(text: str) -> str:
    t = " ".join((text or "").split()).strip(" .!")
    return t[:_cfg()["max_chars"]]


def _lines(items: list) -> str:
    return "\n".join(_say("item", text=p["text"]) for p in items)


def add(text: str) -> str:
    """Save one standing instruction. Returns what happened, in plain words."""
    t = _clean(text)
    if not t:
        return _say("empty")
    try:
        with _lock, safe_json.locked(FILE):
            items = _read()
            for p in items:
                if _words(p["text"]) == _words(t):
                    return _say("duplicate", text=p["text"])
            items.append({"text": t, "at": datetime.datetime.now().isoformat(timespec="minutes")})
            _save(items[-_cfg()["max_items"]:])
    except OSError as exc:
        return _say("save_failed", error=exc)
    return _say("added", text=t)


def remove(text: str) -> str:
    """Drop the saved preference his words best match (by word overlap)."""
    want = _words(text) - set(_cfg()["remove_ignore_words"])
    try:
        with _lock, safe_json.locked(FILE):
            items = _read()
            if not items:
                return _say("none_to_remove")
            scored = [(len(want & _words(p["text"])), i) for i, p in enumerate(items)]
            best, idx = max(scored)
            if best == 0:
                return _say("no_match", saved=_say("saved_separator").join(p["text"] for p in items))
            gone = items.pop(idx)
            _save(items)
    except OSError as exc:
        return _say("update_failed", error=exc)
    return _say("removed", text=gone["text"])


def listing() -> str:
    items = load()
    if not items:
        return _say("none_saved")
    return _say("listing", items=_lines(items))


def prompt_block() -> str:
    """The lines added to the system prompt, or "" when nothing is saved."""
    items = load()
    if not items:
        return ""
    return _say("prompt", items=_lines(items))


def tool(action: str = "add", text: str = "") -> str:
    """The reply_preference tool: add (the default), or one of the remove or
    list words in the config's "actions"."""
    a = (action or "").strip().lower()
    actions = _cfg()["actions"]
    if a in actions["remove"]:
        return remove(text)
    if a in actions["list"]:
        return listing()
    return add(text)
