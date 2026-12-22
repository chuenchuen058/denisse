"""Spot, before dispatch, a task whose text asks for what the guard hook will refuse.

Three of eight early reports ended PARTIAL because a lane was told to write outside its worktree
or to run `git worktree remove`, which orchestra/hooks/guard.py always denies. Nothing flagged
that before a lane spent allowance on it. This is the cheap check. Pure: text and config in,
reasons out; no git, no disk, no runner import (so the runner can import it without a cycle).

Everything it looks for is config data (outside_* keys in orchestra/config.json), not code.
"""
from __future__ import annotations

import os
import re

_SEP = "[" + re.escape("\\") + "/]"
_PATH = re.compile(r"(?<![\w])[A-Za-z]:" + _SEP + r"[^\s`'\"<>|*?()\[\]]*")


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).replace("\\", "/").rstrip("/")


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _without_sections(text: str, headings: list[str]) -> str:
    """`text` minus each section whose heading line is one of `headings` (up to the next ## heading):
    the gate's commands are the runner's to run, not writes the lane makes."""
    keep, skipping = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            skipping = line.strip().lower() in {h.strip().lower() for h in headings}
        if not skipping:
            keep.append(line)
    return chr(10).join(keep)


def outside_problems(text: str, allowed: list[str], cfg: dict) -> list[str]:
    """Why `text` (a task file) asks for something the guard refuses; [] for a clean one.

    allowed: roots a lane may write (its worktree folder, the repo checkout whose relative paths
    map into the worktree, the extra write roots). cfg keys: outside_write_verbs (a regex; a
    line must match it for a path on it to count as a write), outside_skip_sections (headings left out, e.g. the gate), outside_forbidden (list of
    {"pattern", "why"}, a regex for a command the guard denies). A path on a line with no write
    verb is only being read or mentioned and is not flagged.
    """
    out: list[str] = []
    text = _without_sections(text, cfg.get("outside_skip_sections") or [])
    roots = [_norm(r) for r in allowed if r]
    verbs = re.compile(str(cfg.get("outside_write_verbs") or r"(?!)"), re.I)
    for line in text.splitlines():
        if not verbs.search(line):
            continue
        for m in _PATH.finditer(line):
            raw = m.group(0).rstrip(".,;:")
            if not any(_inside(_norm(raw), r) for r in roots):
                out.append(f"writes outside the worktree: {raw}")
    for rule in cfg.get("outside_forbidden") or []:
        if re.search(rule["pattern"], text, re.I | re.M):
            out.append(f"names a command the guard refuses: {rule['why']}")
    return list(dict.fromkeys(out))
