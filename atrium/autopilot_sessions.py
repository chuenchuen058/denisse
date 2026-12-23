"""Autopilot idea source "sessions": what Chuen asked for in his own past agent sessions that keeps
coming back (task 2026-12-16T1300; one of two ideas taken from erkamyaman/sleepytoken, MIT, which is
NOT installed or vendored: it would compete with Orchestra for the same allowance and bypass the
guard).

    ideas = from_sessions(vault, review, cfg, at)   # [autopilot.Candidate], best first

Only notes already on disk and already written by this repo are read: the vault's session notes
(atrium.capture, Calendar/Sessions) and imported chat notes (atrium.import_chats, Calendar/Chats).
Which folders, which sections of a note hold the asks, the lookback window, the ranking weights and
the minimum recurrence are all config autopilot_sessions (orchestra/config.json); nothing here
knows a phrase Chuen might use (AGENTS.md Rule 0). Whether an ask is real work is the classifier's
and the spec planner's job (atrium/autopilot.py, atrium/autopilot_spec.py), as for every source.

How an idea is found:
  1. every bullet under one of the configured sections of a note dated inside the lookback window
     is an ask, less the machine-written ones (skip_ask_patterns: an Orchestra or Codex preamble,
     a tool echo; too long = a pasted prompt; too few words);
  2. asks whose word sets overlap at least `similarity` (Jaccard) are one idea; it recurs in as many
     distinct notes as it was asked in, and only ideas asked in at least min_recurrence notes stay;
  3. an idea that matches a done line (struck through, ticked or marked done: autopilot.is_done) in
     the session notes or the vault notes of done_notes, the title of a task under one of
     dedupe_folders (queue, parked, archive, ...), or an idea the autopilot already decided
     (its ledger) is dropped;
  4. the rest are ranked by weights.count x times asked + weights.notes x distinct notes +
     weights.recent x how recent (1 the day it was last asked, 0 at the window's start), and the
     best max_ideas become candidates, each with a link to every note it came from.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from atrium import autopilot as AP

SOURCE = "sessions"


def _c(cfg: dict) -> dict:
    return cfg.get("autopilot_sessions") or {}


def words(text: str, sc: dict) -> frozenset:
    """The lower-cased words of at least min_word_chars letters or digits: what two asks are compared on."""
    n = int(sc.get("min_word_chars", 3))
    return frozenset(w for w in re.findall(r"[^\W_]+", text.lower()) if len(w) >= n)


def similar(a: frozenset, b: frozenset, sc: dict) -> bool:
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= float(sc.get("similarity", 0.6))


def unescape(text: str) -> str:
    """A chat note's ask as it was typed: import_chats.markdown() escapes \\ ` * [ ] ( ) < > _."""
    return re.sub(r"\\([\\`*\[\]()<>_])", r"\1", text).strip()


def note_date(p: Path, text: str | None = None) -> dt.date | None:
    """The note's frontmatter date:, else the first YYYY-MM-DD in its file name, else None."""
    if text is not None:
        from atrium.import_chats import frontmatter
        fields, _ = frontmatter(text)
        m = re.match(r"""["']?(\d{4}-\d{2}-\d{2})""", str(fields.get("date", "")))
        if m:
            try:
                return dt.date.fromisoformat(m.group(1))
            except ValueError:
                pass
    m = re.search(r"\d{4}-\d{2}-\d{2}", p.name)
    try:
        return dt.date.fromisoformat(m.group(0)) if m else None
    except ValueError:
        return None


def _skipped(s: str, sc: dict) -> bool:
    if len(s) > int(sc.get("max_ask_chars", 400)) or len(s.split()) < int(sc.get("min_ask_words", 3)):
        return True
    return AP._matches(s, sc.get("skip_ask_patterns"), re.I) is not None


def notes(vault: Path, sc: dict, at: dt.datetime) -> list[tuple[Path, dt.date, str]]:
    """(note, date, text) of every note under the configured folders dated inside the window.
    A note's file-name date decides before it is read, so a folder of a thousand old chats costs
    a directory listing, not a thousand reads."""
    start = at.date() - dt.timedelta(days=int(sc.get("lookback_days", 14)))
    out = []
    for folder in sc.get("folders") or []:
        base = vault / folder
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.md")):
            if AP._matches(p.name, sc.get("skip_note_patterns")):
                continue
            named = note_date(p)
            if named is not None and not (start <= named <= at.date()):
                continue
            text = AP._read(p)
            when = note_date(p, text) or named
            if when is None:
                try:
                    when = dt.datetime.fromtimestamp(p.stat().st_mtime).date()
                except OSError:
                    continue
            if start <= when <= at.date():
                out.append((p, when, text))
    return out


def asks_in(text: str, sc: dict, cfg: dict) -> tuple[list[tuple[int, str]], list[str]]:
    """([(line, ask)], [done lines]) under the note's ask sections. A struck or done bullet there
    is a done line: the same ask elsewhere is not re-proposed."""
    rows, done = [], []
    for heading in sc.get("sections") or []:
        for n, line in AP.section_lines(text, heading):
            m = AP.BULLET.match(line)
            if not m:
                continue
            s = unescape(m.group(2))
            if (m.group(1) or "").lower() == "x" or AP.is_done(s, cfg):
                done.append(s)
                continue
            if s.strip(" .`").lower() in cfg.get("autopilot_empty_bullets", []) or _skipped(s, sc):
                continue
            rows.append((n, s))
    return rows, done


def done_lines(vault: Path, sc: dict, cfg: dict) -> list[str]:
    """Every struck, ticked or done-marked bullet in the vault notes of done_notes."""
    out = []
    for note in sc.get("done_notes") or []:
        for line in AP._read(vault / note).splitlines():
            m = AP.BULLET.match(line)
            if m and ((m.group(1) or "").lower() == "x" or AP.is_done(m.group(2), cfg)):
                out.append(m.group(2))
    return out


def task_titles(review: Path, sc: dict) -> list[str]:
    """The titles of every task under dedupe_folders (each with its day folders below it)."""
    out = []
    for name in sc.get("dedupe_folders") or []:
        base = Path(review) / name
        if not base.is_dir():
            continue
        for p in base.rglob("*.md"):
            if p.name.count(".") != 1:  # <slug>.md; its .report.md / .review.md siblings aren't tasks
                continue
            first = next((l[2:].strip() for l in AP._read(p).splitlines() if l.startswith("# ")), "")
            out.append(first or p.stem)
    return out


def link(vault: Path, p: Path) -> str:
    """An Obsidian link to the note (vault-relative, no .md)."""
    try:
        rel = p.relative_to(vault).with_suffix("").as_posix()
    except ValueError:
        rel = p.with_suffix("").as_posix()
    return f"[[{rel}]]"


def ideas(vault: Path | None, review: Path, cfg: dict, at: dt.datetime) -> list[dict]:
    """The ranked ideas: {text, count, notes, last, score, where: [(note, line)]}, best first."""
    sc = _c(cfg)
    if vault is None or not sc:
        return []
    clusters: list[dict] = []
    done: list[str] = []
    for p, when, text in notes(vault, sc, at):
        rows, struck = asks_in(text, sc, cfg)
        done += struck
        for n, s in rows:
            w = words(s, sc)
            if not w:
                continue
            hit = next((c for c in clusters if similar(w, c["words"], sc)), None)
            if hit is None:
                hit = {"words": w, "texts": {}, "where": [], "notes": set(), "last": when}
                clusters.append(hit)
            norm = " ".join(s.split())
            hit["texts"][norm] = hit["texts"].get(norm, 0) + 1
            hit["where"].append((p, n, when))
            hit["notes"].add(p)
            hit["last"] = max(hit["last"], when)
    known = [words(t, sc) for t in done + done_lines(vault, sc, cfg) + task_titles(review, sc)]
    window = dt.timedelta(days=int(cfg.get("autopilot_dedupe_days", 14)))
    known += [words(str(e.get("text") or ""), sc) for e in AP.load_ledger(Path(review))["entries"]
              if e.get("status") in AP.FINAL and str(e.get("at", "")) >= (at - window).isoformat()]
    weights = sc.get("weights") or {}
    days = max(1, int(sc.get("lookback_days", 14)))
    out = []
    for c in clusters:
        if len(c["notes"]) < int(sc.get("min_recurrence", 2)):
            continue
        if any(similar(c["words"], k, sc) for k in known):
            continue
        text = max(c["texts"], key=lambda t: c["texts"][t])  # the wording asked most often (first seen on a tie)
        recent = 1 - min(days, (at.date() - c["last"]).days) / days
        score = (float(weights.get("count", 1)) * len(c["where"]) + float(weights.get("notes", 1)) * len(c["notes"])
                 + float(weights.get("recent", 1)) * recent)
        where = sorted(c["where"], key=lambda x: (x[2], str(x[0])), reverse=True)
        out.append({"text": text, "count": len(c["where"]), "notes": len(c["notes"]), "last": c["last"],
                    "score": round(score, 3), "where": [(p, n) for p, n, _d in where], "words": c["words"]})
    out.sort(key=lambda i: (-i["score"], i["text"]))
    return out[: int(sc.get("max_ideas", 5))]


def from_sessions(vault: Path | None, review: Path, cfg: dict, at: dt.datetime) -> list:
    """The ideas as autopilot candidates. origin = a link to the note it was last asked in; the
    context names how often, when, and links every note it came from; the key is the idea's words,
    not the note, so a new note asking it again is not a new idea."""
    sc = _c(cfg)
    out = []
    for i in ideas(vault, review, cfg, at):
        p, line = i["where"][0]
        links = []
        for q, _n in i["where"]:
            if link(vault, q) not in links:
                links.append(link(vault, q))
        shown = links[: int(sc.get("max_links", 5))]
        ctx = str(sc.get("context") or "{count} {notes} {last} {links}").format(
            count=i["count"], notes=i["notes"], last=i["last"].isoformat(), score=i["score"],
            links=", ".join(shown) + (f" (+{len(links) - len(shown)})" if len(links) > len(shown) else ""))
        out.append(AP.Candidate(SOURCE, link(vault, p), i["text"], context=ctx, line=line,
                                ident=SOURCE + "|" + " ".join(sorted(i["words"]))))
    return out
