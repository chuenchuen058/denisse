"""Autopilot ideas: read open items from the whole vault, and keep every idea the autopilot finds in
one note (Chuen, 16 Dec 2026: "keep my ideas in obsidian and also not just autopilot task checking
from chat, check obsidian too"; task 2026-12-16T1340).

    ideas = from_vault_ideas(vault, cfg)                       # source "vault_ideas"
    added = append_ideas(vault, ideas, cfg, ledger, at, lock)  # once each, into the Inbox
    moved = move_picked(vault, [(raw line text, task slug)], cfg, lock)
    tick(vault, slug, cfg, lock)                               # the task merged

Source "vault_ideas" (config autopilot_vault_ideas): every note matching one of `notes` (globs under
the vault), less `exclude` and, with skip_read_elsewhere, the notes other sources already read (the
Inbox note, autopilot_vault_lists, autopilot_plans). In each: the open bullets under one of
`sections` (matched like every other section, autopilot.section_lines) and every line matching one
of `checkbox_patterns` (an unticked `- [ ]`) anywhere. In each of `tables` (a note with a markdown
table, Atlas/Links.md), a row whose `column` holds one of `cues` is an idea: that cell from the
clause holding the cue on. Struck-through or done items are skipped (autopilot.is_done). Each idea
links back to the note and heading it came from ([[note#heading]]). Which lines are real work is
the classifier's call (atrium/autopilot.py), not a phrase list here (AGENTS.md Rule 0).

The one home (config autopilot_ideas_home): with `on`, a vault, and "inbox" among the sources read,
the sources in `collect` (sessions, vault_ideas, not_done, odd, ... whichever are switched on) are
no longer planned directly: each idea is appended once to the Inbox of autopilot_inbox_note as
`line` (its text, its source link, the date and `marker`, an Obsidian comment that marks it as
found rather than written by Chuen). Once = its normalised text + link is in the ledger
(inbox_ideas), or its normalised text is already anywhere in the note. The planner then reads the
Inbox first: Chuen's own lines, then the found ones (source `found_source`), in the order they were
appended (each source appends its ideas best first). A line that becomes a task moves to
`turned_heading` as `turned_line` (the line's text unchanged, plus the task); when that task merges
the runner ticks it (`ticked_line`). Nothing else in the note is ever rewritten or deleted.

Every write is under the vault lock (orchestra/vaultlock.py) and only lands if the note is still
what was read (replace_if_unchanged): an edit Chuen saves meanwhile wins, and the write is tried
again at the next refill.
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import hashlib
import re
import sys
from pathlib import Path

from atrium import autopilot as AP

SOURCE = "vault_ideas"
ROOT = Path(__file__).resolve().parent.parent
HEADING = re.compile(r"^(#+)\s+(.*?)\s*#*\s*$")


def _c(cfg: dict) -> dict:
    return cfg.get("autopilot_vault_ideas") or {}


def _h(cfg: dict) -> dict:
    return cfg.get("autopilot_ideas_home") or {}


def found_source(cfg: dict) -> str:
    return str(_h(cfg).get("found_source") or "found")


def norm(text: str) -> str:
    """Lower-case words only: what two ideas are compared on."""
    return " ".join(re.findall(r"[^\W_]+", str(text).lower()))


def note_link(note: str, heading: str = "") -> str:
    stem = note[:-3] if note.lower().endswith(".md") else note
    return f"[[{stem}#{heading}]]" if heading else f"[[{stem}]]"


def link_of(c) -> str:
    """Where an idea came from, as the Inbox line shows it: its own link, a wikilink origin as is, a
    vault note as [[note]], else the origin (a report's task slug)."""
    if c.link:
        return c.link
    if c.origin.startswith("[["):
        return c.origin
    return note_link(c.origin) if c.origin.lower().endswith(".md") else c.origin


def heading_above(lines: list[str], i: int) -> str:
    """The nearest heading above line index i (0-based), or ""."""
    for j in range(i, -1, -1):
        m = HEADING.match(lines[j])
        if m:
            return m.group(2)
    return ""


# ---------------------------------------------------------------- the vault-wide source

def read_elsewhere(cfg: dict) -> set:
    """Notes another source already reads: never read twice."""
    out = {str(cfg.get("autopilot_inbox_note") or "")}
    out |= {str((v or {}).get("note") or "") for v in (cfg.get("autopilot_vault_lists") or {}).values()}
    out |= {str((p or {}).get("note") or "") for p in cfg.get("autopilot_plans") or []}
    return {n.replace("\\", "/") for n in out if n}


def vault_notes(vault: Path, cfg: dict) -> list[str]:
    """The notes (vault-relative, forward slashes) matching config notes, less exclude and the notes
    read elsewhere; sorted, each once."""
    c = _c(cfg)
    skip = read_elsewhere(cfg) if c.get("skip_read_elsewhere", True) else set()
    out = []
    for pat in c.get("notes") or []:
        for p in sorted(vault.glob(pat)):
            if not p.is_file():
                continue
            rel = p.relative_to(vault).as_posix()
            if rel in out or rel in skip or any(fnmatch.fnmatch(rel, x) for x in c.get("exclude") or []):
                continue
            out.append(rel)
    return out


def _table_rows(lines: list[str]):
    """(index, cells) of a markdown table's body rows: not the header row or the |---| rule."""
    head = True
    for i, line in enumerate(lines):
        s = line.strip()
        if not s.startswith("|"):
            head = True
            continue
        cells = [x.strip() for x in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", x) for x in cells if x):
            continue
        if head:
            head = False
            continue
        yield i, cells


def from_table(vault: Path, spec: dict, cfg: dict) -> list:
    """The rows of one config table whose cue column holds a cue: the idea is that cell from the
    clause holding the cue on; context from about_column."""
    note = str(spec.get("note") or "")
    if not note:
        return []
    lines = AP._read(vault / note).splitlines()
    cues = [str(x).lower() for x in spec.get("cues") or [] if str(x).strip()]
    col, about_col = int(spec.get("column") or 0), spec.get("about_column")
    sep, cap = str(spec.get("clause_split") or ";"), int(spec.get("max_chars") or 300)
    out = []
    for i, cells in _table_rows(lines):
        try:
            cell = cells[col]
        except IndexError:
            continue
        clauses = cell.split(sep)
        at = next((k for k, cl in enumerate(clauses) if any(cue in cl.lower() for cue in cues)), None)
        if at is None:
            continue
        text = " ".join(sep.join(clauses[at:]).split()).strip()
        if not text or AP.is_done(text, cfg):
            continue
        text = text if len(text) <= cap else text[: cap - 1].rstrip() + "…"
        about = ""
        if about_col is not None:
            try:
                about = cells[int(about_col)]
            except (IndexError, ValueError):
                about = ""
        about = about if len(about) <= cap else about[: cap - 1].rstrip() + "…"
        ctx = str(spec.get("context") or "{about}").format(about=about or "-", date=cells[0] if cells else "-")
        out.append(AP.Candidate(SOURCE, note, text, context=ctx, line=i + 1,
                                link=note_link(note, heading_above(lines, i))))
    return out


def from_vault_ideas(vault: Path | None, cfg: dict) -> list:
    """Every open idea in the vault's project and area notes and its idea tables (see the module
    note), in note order, at most max_ideas."""
    if vault is None:
        return []
    c = _c(cfg)
    empty = cfg.get("autopilot_empty_bullets") or []
    out = []
    for note in vault_notes(vault, cfg):
        text = AP._read(vault / note)
        lines = text.splitlines()
        found: dict = {}
        for heading in c.get("sections") or []:
            for n, s in AP.bullets_at(AP.section_lines(text, heading), cfg):
                found.setdefault(n, s)
        for i, line in enumerate(lines):
            m = AP._matches(line, c.get("checkbox_patterns"))
            s = (m.groupdict().get("text") or "").strip() if m else ""
            if s and s.strip(" .`").lower() not in empty and not AP.is_done(s, cfg):
                found.setdefault(i + 1, s)
        for n in sorted(found):
            heading = heading_above(lines, n - 1)
            ctx = str(c.get("context") or "{link}").format(link=note_link(note, heading), note=note, heading=heading or "-")
            out.append(AP.Candidate(SOURCE, note, found[n], context=ctx, line=n, link=note_link(note, heading)))
    for spec in c.get("tables") or []:
        if spec.get("note") and (vault / spec["note"]).is_file():
            out += from_table(vault, spec, cfg)
    return out[: int(c.get("max_ideas") or len(out) or 1)]


# ---------------------------------------------------------------- the one home: Atlas/Task Ideas.md

def section_span(lines: list[str], heading: str) -> tuple[int, int] | None:
    """(heading index, end index) of the section named heading (exact name first, then the first
    heading starting with it, as autopilot.section_lines); end = the next heading of the same or a
    higher level, or len(lines)."""
    want = " ".join(heading.split()).lower()
    heads = []
    for i, line in enumerate(lines):
        m = HEADING.match(line)
        if m:
            heads.append((i, len(m.group(1)), " ".join(m.group(2).split()).lower()))
    hit = next((h for h in heads if h[2] == want), None)
    hit = hit or next((h for h in heads if h[2].startswith(want) and not h[2][len(want):][:1].isalnum()), None)
    if hit is None:
        return None
    i, level, _ = hit
    for j, lv, _ in heads:
        if j > i and lv <= level:
            return i, j
    return i, len(lines)


def _insert_at(lines: list[str], span: tuple[int, int]) -> int:
    """Where a new line goes in a section: after its last non-blank line."""
    i, end = span
    k = end
    while k > i + 1 and not lines[k - 1].strip():
        k -= 1
    return k


def _add_to_section(lines: list[str], heading: str, new: list[str]) -> list[str]:
    span = section_span(lines, heading)
    if span is None:
        while lines and not lines[-1].strip():
            lines.pop()
        return lines + ["", f"## {heading}", "", *new]
    k = _insert_at(lines, span)
    if k == span[0] + 1:  # an empty section: a blank line under the heading first
        return lines[:k] + ["", *new] + lines[k:]
    return lines[:k] + new + lines[k:]


def _join(lines: list[str], old: str) -> str:
    return "\n".join(lines) + ("\n" if old.endswith("\n") or not old else "")


def idea_line(c, cfg: dict, at: dt.datetime) -> str:
    h = _h(cfg)
    marker = str(h.get("marker") or "")
    text = " ".join(str(c.text).split())
    if marker:
        text = text.replace(marker, "").strip()
    return str(h["line"]).format(text=text, link=link_of(c), date=at.date().isoformat(), marker=marker).rstrip()


def idea_key(c) -> str:
    return hashlib.sha1(f"{norm(c.text)}|{norm(link_of(c))}".encode("utf-8")).hexdigest()[:16]


def _lock(lock, review: Path | None, cfg: dict):
    if lock is not None:
        return lock
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from orchestra import vaultlock
    return vaultlock.VaultLock(Path(review) / str(cfg.get("vault_lock_name") or "vault.lock") if review else None)


def _write(vault: Path, cfg: dict, render, lock, review) -> bool:
    """render(old text) -> new text into the Inbox note, under the vault lock, only over the text read."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from orchestra import vaultlock
    path = vault / cfg["autopilot_inbox_note"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(lock, review, cfg):
        return vaultlock.replace_if_unchanged(path, render)


def append_ideas(vault: Path, cands: list, cfg: dict, ledger: dict, at: dt.datetime, *, lock=None,
                 review: Path | None = None, log=lambda _s: None) -> list[str]:
    """Append each idea not already in the note (or remembered in the ledger's inbox_ideas) to the
    Inbox, at most max_per_refill. Returns the lines written ([] when nothing was, or the note changed
    under it: tried again next refill)."""
    h = _h(cfg)
    seen = ledger.setdefault("inbox_ideas", {})
    keep = int(h.get("remember_days") or 0)
    if keep:
        cutoff = (at.date() - dt.timedelta(days=keep)).isoformat()
        for k in [k for k, d in seen.items() if str(d) < cutoff]:
            del seen[k]
    todo, keys = [], set()
    for c in cands:
        k = idea_key(c)
        if k in seen or k in keys or not norm(c.text):
            continue
        keys.add(k)
        todo.append((k, c, idea_line(c, cfg, at)))
    if not todo:
        return []
    added, present = [], []

    def render(old: str) -> str:
        added.clear()
        present.clear()
        have = norm(old)
        for k, c, line in todo:
            if norm(c.text) in have:
                present.append(k)
            elif len(added) < int(h.get("max_per_refill") or len(todo)):
                added.append((k, line))
                have += " " + norm(c.text)
        if not added:
            return old
        return _join(_add_to_section(old.splitlines(), cfg["autopilot_inbox_heading"], [l for _k, l in added]), old)

    try:
        wrote = _write(vault, cfg, render, lock, review)
    except TimeoutError as e:
        log(f"AUTOPILOT ideas not appended to {cfg['autopilot_inbox_note']}: {e}; next refill")
        return []
    day = at.date().isoformat()
    for k in present:
        seen[k] = day
    if not wrote:
        if added:
            log(f"AUTOPILOT ideas not appended: {cfg['autopilot_inbox_note']} changed while read; next refill")
        return []
    for k, _line in added:
        seen[k] = day
    return [line for _k, line in added]


def turned(raw: str, slug: str, cfg: dict) -> str:
    return str(_h(cfg)["turned_line"]).format(text=raw, task=slug)


def move_picked(vault: Path, picks: list, cfg: dict, *, lock=None, review: Path | None = None) -> bool:
    """Move each picked Inbox line (its exact text, task slug) under turned_heading as turned_line.
    A line no longer in the Inbox (moved already, or Chuen took it out) is left alone. True when the
    note is as wanted (written, or nothing to do); False when it changed under the write."""
    h = _h(cfg)

    def render(old: str) -> str:
        lines = old.splitlines()
        out = []
        for raw, slug in picks:
            span = section_span(lines, cfg["autopilot_inbox_heading"])
            if span is None:
                continue
            hit = next((i for i in range(span[0] + 1, span[1])
                        if (m := AP.BULLET.match(lines[i])) and (m.group(2) == raw)), None)
            if hit is None:
                continue
            del lines[hit]
            out.append(turned(raw, slug, cfg))
        if not out:
            return old
        return _join(_add_to_section(lines, str(h["turned_heading"]), out), old)

    path = vault / cfg["autopilot_inbox_note"]
    if not path.is_file():
        return True
    before = AP._read(path)
    wrote = _write(vault, cfg, render, lock, review)
    return wrote or render(before) == before


def _template_re(template: str, task: str) -> re.Pattern:
    out = ""
    for part in re.split(r"(\{\w+\})", template):
        if part == "{text}":
            out += r"(?P<text>.+?)"
        elif part == "{task}":
            out += re.escape(task)
        elif re.fullmatch(r"\{\w+\}", part):
            out += r".*?"
        else:
            out += re.escape(part)
    return re.compile(r"^\s*" + out + r"\s*$")


def parse_found(s: str, cfg: dict) -> tuple[str, str, str]:
    """(idea text, link, date) of a found Inbox line's bullet text, read back through config line; a
    line that no longer fits it (Chuen edited it) is all text, less the marker."""
    h = _h(cfg)
    marker = str(h.get("marker") or "")
    line = str(h.get("line") or "")
    body = re.sub(r"^\s*[-*+]\s+", "", line)
    out = ""
    for part in re.split(r"(\{\w+\})", body):
        if part in ("{text}", "{link}", "{date}"):
            out += f"(?P<{part[1:-1]}>.+?)"
        elif part == "{marker}":
            out += re.escape(marker)
        elif re.fullmatch(r"\{\w+\}", part):
            out += r".*?"
        else:
            out += re.escape(part)
    try:
        m = re.fullmatch(r"\s*" + out + r"\s*", s)
    except re.error:
        m = None
    if m and "text" in m.groupdict():
        g = m.groupdict()
        return g["text"].strip(), (g.get("link") or "").strip(), (g.get("date") or "").strip()
    return " ".join(s.replace(marker, " ").split()) if marker else s.strip(), "", ""


def tick(vault: Path, slug: str, cfg: dict, *, lock=None, review: Path | None = None) -> bool:
    """The task `slug` merged: its turned_line under turned_heading becomes ticked_line. True when a
    line was ticked."""
    h = _h(cfg)
    path = vault / cfg["autopilot_inbox_note"]
    if not h.get("on") or not slug or not path.is_file():
        return False
    pat = _template_re(str(h["turned_line"]), slug)

    def render(old: str) -> str:
        lines = old.splitlines()
        span = section_span(lines, str(h["turned_heading"]))
        if span is None:
            return old
        for i in range(span[0] + 1, span[1]):
            m = pat.match(lines[i])
            if m:
                lines[i] = str(h["ticked_line"]).format(text=m.group("text"), task=slug)
                return _join(lines, old)
        return old

    return _write(vault, cfg, render, lock, review)
