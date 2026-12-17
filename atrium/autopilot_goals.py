"""Autopilot idea source "goals": next steps that move Chuen's projects toward his goals (task
2026-12-17T1400; Chuen, 17 Dec 2026: "i want more of autopilot ideas which will help my projects").
The other sources often report "no open item" and the improvement review mostly proposes refactors
and unit tests; this one asks for results, demos and answers to open questions.

    lines = step(vault, cfg, ledger, at, home=repo, review=review, lock=lock, log=log,
                 claude_ok=..., ask=None)

Everything here is config autopilot_goals (orchestra/config.json); nothing in this file knows a
project, a phrase or a number (AGENTS.md Rule 0). When "goals" is among the sources read
(autopilot.wanted), the ideas home is on and there is a vault, each refill:
  1. counts the open lines in the Inbox (autopilot_inbox_note / autopilot_inbox_heading); with
     min_open or more, nothing is asked;
  2. asks only once per interval_hours (ledger goals_at, the time of the last ask, answered or not:
     a failing planner is not asked every tick);
  3. builds the context: goals_note, then for each of `projects` its vault notes (status, open
     questions, latest numbers) and its repo's own docs (doc_globs under the repo in config repos,
     "" = this repo), each cut to note_chars / doc_chars, every project to project_chars; and the
     Inbox and Turned-into-tasks lines already there, so the planner does not repeat them;
  4. asks the Claude planner (autopilot_review.run_claude with `model`, `timeout_s`; tests inject
     `ask(prompt, cfg) -> dict`) with `prompt` for up to per_project next steps per project, each
     with the file or number it changes, how it will be checked, its kind and any outside action;
  5. keeps only those whose kind is one of `kinds` (a measurable result, a visible demo, a closed
     open question: refactors and test-only work are other sources' business), that name what they
     change and how they are checked, at most per_project per project, and not a fuzzy repeat
     (`similarity`, Jaccard on words of min_word_chars) of an Inbox or Turned-into-tasks line or
     of each other;
  6. appends them to the Inbox through autopilot_ideas.append_ideas (the existing line, with the
     ideas home's marker), as `text` with `link`; one that would send as Chuen, spend money or
     publish (the planner's outside field) also carries draft_text with draft_flag, and the planner
     makes any task from such a line a draft (autopilot.refill, draft_why).
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from atrium import autopilot as AP

SOURCE = "goals"


def _c(cfg: dict) -> dict:
    return cfg.get("autopilot_goals") or {}


def words(text: str, gc: dict) -> frozenset:
    n = int(gc.get("min_word_chars", 3))
    return frozenset(w for w in re.findall(r"[^\W_]+", str(text).lower()) if len(w) >= n)


def similar(a: frozenset, b: frozenset, gc: dict) -> bool:
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= float(gc.get("similarity", 0.5))


def _cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[: max(0, n - 1)].rstrip() + "…"


def open_count(vault: Path, cfg: dict) -> int:
    """The open lines in the Inbox: Chuen's own and the found ones."""
    text = AP._read(vault / cfg["autopilot_inbox_note"])
    return len(AP.bullets_at(AP.section_lines(text, cfg["autopilot_inbox_heading"]), cfg))


def _line_re(template: str) -> re.Pattern:
    """A line template ({text} and any other {field}) as a regex whose group text is the idea."""
    out = ""
    for part in re.split(r"(\{\w+\})", template):
        if part == "{text}":
            out += r"(?P<text>.+?)"
        elif re.fullmatch(r"\{\w+\}", part):
            out += r".+?"
        else:
            out += re.escape(part)
    return re.compile(r"^\s*" + out + r"\s*$")


def existing(vault: Path, cfg: dict) -> list[str]:
    """The idea text of every line in the Inbox and under the ideas home's turned_heading (ticked or
    not): a found line read back through its line format, a turned line through turned_line."""
    from atrium import autopilot_ideas as AI
    home = cfg.get("autopilot_ideas_home") or {}
    marker = str(home.get("marker") or "")
    text = AP._read(vault / cfg["autopilot_inbox_note"])
    turned = _line_re(str(home.get("turned_line") or "{text}"))
    out = []
    for heading in (cfg["autopilot_inbox_heading"], str(home.get("turned_heading") or "")):
        if not heading:
            continue
        for _n, line in AP.section_lines(text, heading):
            m = AP.BULLET.match(line)
            if not m:
                continue
            s = m.group(2)
            if heading != cfg["autopilot_inbox_heading"]:
                t = turned.match(line.replace("[x]", "[ ]").replace("[X]", "[ ]"))
                s = t.group("text") if t else s
            if marker and marker in s:
                s = AI.parse_found(s, cfg)[0]
            out.append(" ".join(s.split()))
    return out


def due(ledger: dict, gc: dict, at: dt.datetime) -> bool:
    last = ledger.get("goals_at")
    if not last:
        return True
    try:
        return at - dt.datetime.fromisoformat(str(last)) >= dt.timedelta(hours=float(gc.get("interval_hours", 24)))
    except ValueError:
        return True


def _read_cut(p: Path, n: int) -> str:
    return _cut(AP._read(p).strip(), n)


def project_context(p: dict, vault: Path, home: Path | None, cfg: dict) -> str:
    """One project's notes and repo docs, each `### path` then its text, cut as configured."""
    from atrium import autopilot_review as rv
    gc = _c(cfg)
    parts = []
    for note in p.get("notes") or []:
        if (vault / note).is_file():
            parts.append(f"### {note}\n{_read_cut(vault / note, int(gc.get('note_chars', 3000)))}")
    root = rv.repo_root(str(p.get("repo") or ""), home, cfg) if "repo" in p else None
    if root is not None and Path(root).is_dir():
        seen = []
        for g in p.get("doc_globs") or gc.get("doc_globs") or []:
            for f in sorted(Path(root).glob(g)):
                if f.is_file() and f not in seen:
                    seen.append(f)
        for f in seen[: int(gc.get("docs_per_project", 4))]:
            rel = f.relative_to(root).as_posix()
            parts.append(f"### {p.get('repo') or cfg.get('autopilot_home_repo_name') or 'repo'}:{rel}\n"
                         f"{_read_cut(f, int(gc.get('doc_chars', 2000)))}")
    return _cut("\n\n".join(parts) or "-", int(gc.get("project_chars", 8000)))


def prompt_for(vault: Path, home: Path | None, cfg: dict, have: list[str]) -> str:
    gc = _c(cfg)
    projects = []
    for p in gc.get("projects") or []:
        projects.append(str(gc.get("project_block") or "## {name}\n{about}\n\n{context}").format(
            name=p.get("name") or "-", about=p.get("about") or "-", context=project_context(p, vault, home, cfg)))
    goals = _read_cut(vault / str(gc.get("goals_note") or ""), int(gc.get("goals_chars", 3000))) \
        if gc.get("goals_note") and (vault / gc["goals_note"]).is_file() else "-"
    shown = have[: int(gc.get("existing_max", 60))]
    return str(gc["prompt"]).format(
        goals=goals, projects="\n\n".join(projects) or "-", per_project=int(gc.get("per_project", 3)),
        kinds=", ".join(gc.get("kinds") or []), existing="\n".join(f"- {s}" for s in shown) or "-",
        names=", ".join(str(p.get("name")) for p in gc.get("projects") or []))


def claude_ask(prompt: str, cfg: dict, home: Path | None = None) -> dict:
    """The Claude planner's answer (read-only tools), shaped like autopilot_goals example."""
    from atrium import autopilot_review as rv
    gc = _c(cfg)
    full = prompt + "\n\n" + str(cfg["autopilot_claude_json_note"]).format(example=json.dumps(gc["example"]))
    return rv.run_claude(full, cfg, model=str(gc.get("model") or cfg["autopilot_claude_review_model"]),
                         cwd=Path(home or AP.ROOT), timeout=float(gc.get("timeout_s") or cfg["autopilot_review_timeout_s"]))


def _s(v) -> str:
    if isinstance(v, list):
        v = "; ".join(str(x) for x in v if str(x).strip())
    return " ".join(str(v or "").split())


def pick(reply, have: list[str], cfg: dict) -> list[dict]:
    """The planner's ideas that count (see the module note), in its order."""
    gc = _c(cfg)
    kinds = {str(k).lower() for k in gc.get("kinds") or []}
    names = {str(p.get("name") or "").lower(): p for p in gc.get("projects") or []}
    per = int(gc.get("per_project", 3))
    empty = cfg.get("autopilot_empty_bullets") or []
    known = [words(s, gc) for s in have]
    out, count = [], {}
    items = (reply or {}).get(str(gc.get("reply_key") or "ideas")) if isinstance(reply, dict) else None
    for i in items or []:
        if not isinstance(i, dict):
            continue
        idea = {k: _s(i.get(k)) for k in ("project", "text", "changes", "check", "kind", "outside")}
        if not idea["text"] or not idea["changes"] or not idea["check"]:
            continue
        if kinds and idea["kind"].lower() not in kinds:
            continue
        proj = names.get(idea["project"].lower())
        if names and proj is None:
            continue
        name = str((proj or {}).get("name") or idea["project"])
        if count.get(name, 0) >= per:
            continue
        w = words(idea["text"], gc)
        if not w or any(similar(w, k, gc) for k in known):
            continue
        known.append(w)
        count[name] = count.get(name, 0) + 1
        idea["project"] = name
        idea["note"] = str(((proj or {}).get("notes") or [gc.get("goals_note") or ""])[0])
        idea["draft"] = bool(idea["outside"]) and idea["outside"].strip(" .`").lower() not in empty
        out.append(idea)
    return out


def as_candidates(ideas: list[dict], cfg: dict) -> list:
    gc = _c(cfg)
    out = []
    for i in ideas:
        text = str(gc["text"]).format(project=i["project"], text=i["text"], changes=i["changes"],
                                      check=i["check"], kind=i["kind"])
        if i["draft"]:
            text += " " + str(gc.get("draft_text") or "").format(outside=i["outside"]) + " " + str(gc.get("draft_flag") or "")
        note = i["note"][:-3] if i["note"].lower().endswith(".md") else i["note"]
        link = str(gc.get("link") or "[[{note}]]").format(note=note, source=SOURCE)
        out.append(AP.Candidate(SOURCE, i["note"], " ".join(text.split()), link=link))
    return out


def step(vault: Path | None, cfg: dict, ledger: dict, at: dt.datetime, *, home: Path | None, review: Path,
         lock=None, log=lambda _s: None, claude_ok: bool = False, ask=None) -> list[str]:
    """Ask for goal-driven ideas when the Inbox is low and the interval has passed, and append the
    ones that count to the Inbox. Returns the lines written. `ask(prompt, cfg) -> dict` replaces
    the Claude planner (tests). Never raises: the Inbox must never stop the planner."""
    from atrium import autopilot_ideas as AI
    gc = _c(cfg)
    if vault is None or not gc.get("on") or SOURCE not in AP.wanted(cfg) \
            or not (cfg.get("autopilot_ideas_home") or {}).get("on"):
        return []
    try:
        n = open_count(vault, cfg)
        if n >= int(gc.get("min_open", 10)) or not due(ledger, gc, at):
            return []
        if ask is None and not (claude_ok and cfg.get("autopilot_claude_fallback")):
            return []
        have = existing(vault, cfg)
        ledger["goals_at"] = at.isoformat()
        prompt = prompt_for(vault, home, cfg, have)
        reply = ask(prompt, cfg) if ask is not None else claude_ask(prompt, cfg, home)
        ideas = pick(reply, have, cfg)
        added = AI.append_ideas(vault, as_candidates(ideas, cfg), cfg, ledger, at, lock=lock, review=review, log=log)
    except Exception as e:  # noqa: BLE001 -- no answer this time; asked again after the interval
        log(f"AUTOPILOT goals: no ideas ({type(e).__name__}: {str(e)[:160]})")
        return []
    log(f"AUTOPILOT goals: Inbox had {n} open (< {gc.get('min_open')}); {len(added)} idea(s) appended to "
        f"{cfg['autopilot_inbox_note']} {cfg['autopilot_inbox_heading']}")
    return added
