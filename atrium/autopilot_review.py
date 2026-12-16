"""Where the autopilot finds work once the vault's lists are used up (task 2026-12-16T0001; Chuen,
16 Dec 2026: "why nothing was queued ... don't tell me it ran out of ideas"; "there's always
improvements"). On 15 Dec 23:00-23:58 every slot sat idle with Claude at 95% of its five-hour
window while parked reports held seven written NOT DONE steps. (Written as atrium/autopilot_ideas.py
on that branch; landed under this name on 16 Dec 2026 because master's autopilot_ideas.py is the
vault-ideas source and the Inbox home, task 2026-12-16T1340.)

Sources (each a name in config autopilot_sources, read by atrium/autopilot.py candidates()):
  followups   the NOT DONE list of a PARTIAL / TIMEOUT report (config autopilot_followups: the
              report globs under .review, the results, the age): one follow-up task per report,
              carrying the report's own facts (GATE, DONE, ODD, ...) and what to do differently
              for that result (autopilot_followups.advice: smaller steps, a longer cap, the
              missing data) - never a blind re-run of the same prompt
  repo_plans  the unticked `- [ ]` items of the plans / roadmaps in a repo (config
              autopilot_repo_docs.repo_plans: repo -> globs, e.g. MMIA docs/*plan*.md, ROADMAP.md)
  next_steps  the bullets under the "Next steps" headings of the docs each repo declares
              (config autopilot_repo_docs.next_steps)

and, when every source is used up and a lane slot has been free for config
autopilot_idle_minutes, the improvement review (review_candidates): per project in config
autopilot_review_projects (rotated by its weight), the facts read here (largest functions, modules
no test names, the project's vault notes' "Faults" / "Next steps" sections, its recent PARTIAL /
FAIL reports) go to the configured Claude planner (autopilot_claude_argv) with
autopilot_review_prompt, which answers concrete, testable tasks (files, before, after). With no
Claude answer the facts become tasks through config autopilot_review_templates, so the review
always has something to say while a repo has a function or a module left to improve.

The Claude planner (run_claude, config autopilot_claude_*) also answers when the local model can't
(GPU busy, Ollama down): the classify question (claude_classify) and then that task's spec
(claude_spec_ask, for atrium/autopilot_spec.py), within autopilot_claude_max_per_refill calls a refill.

Every task the autopilot writes carries a Source-Key: header (config autopilot_key_header): the
hash of the line it came from. known_keys() reads it back from the queue, parked and every
archive folder, so the same idea is never written twice, even with the ledger gone.
"""
from __future__ import annotations

import ast
import datetime as dt
import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from atrium import autopilot as AP


# ---------------------------------------------------------------- dedupe across folders

def known_keys(review: Path, cfg: dict) -> set[str]:
    """Every Source-Key: value (config autopilot_key_header) in a task under one of
    autopilot_dedupe_folders (queue, parked, archive and its day folders): ideas already written,
    whatever became of them."""
    name = str(cfg.get("autopilot_key_header") or "")
    if not name:
        return set()
    want = re.compile(rf"^{re.escape(name)}:\s*(\S+)\s*$")
    out = set()
    for folder in cfg.get("autopilot_dedupe_folders") or []:
        root = Path(review) / folder
        if not root.is_dir():
            continue
        for p in root.rglob("*.md"):
            if p.name.endswith(".report.md"):
                continue
            try:
                with p.open(encoding="utf-8", errors="replace") as f:
                    head = [next(f, "") for _ in range(int(cfg["autopilot_key_header_lines"]))]
            except OSError:
                continue
            for line in head:
                m = want.match(line.rstrip("\n"))
                if m:
                    out.add(m.group(1))
                    break
    return out


# ---------------------------------------------------------------- follow-ups of parked reports

def _title_of(task: Path, fallback: str) -> str:
    for line in AP._read(task).splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def from_followups(review: Path, cfg: dict, at: dt.datetime) -> list:
    """One candidate per PARTIAL / TIMEOUT report (config autopilot_followups) with a NOT DONE list:
    its text is the task's own title, its detail the NOT DONE steps, the report's facts and the
    advice for that result. A parked task the runner left waiting on Chuen
    (autopilot_parked_skip_patterns) is his, not a follow-up."""
    spec = cfg.get("autopilot_followups") or {}
    results = {str(r).upper() for r in spec.get("results") or []}
    cutoff = at - dt.timedelta(days=float(spec.get("days") or 0))
    bug_results = {r.upper() for r in cfg["autopilot_bugfix_results"]}
    review = Path(review)
    out, seen = [], set()
    for pattern in spec.get("globs") or []:
        for p in sorted(review.glob(pattern)):
            slug = p.name[: -len(".report.md")] if p.name.endswith(".report.md") else p.stem
            if slug in seen:
                continue
            try:
                if dt.datetime.fromtimestamp(p.stat().st_mtime) < cutoff:
                    continue
            except OSError:
                continue
            sec = AP.report_sections(AP._read(p))
            result = sec.get("RESULT") or ""
            todo = AP.bullets(sec.get("NOT DONE", ""), cfg)
            if result not in results or not todo:
                continue
            why = p.with_name(f"{slug}.why.txt")
            if why.exists():
                first = (AP._read(why).splitlines() or [""])[0]
                reason = first.split(" ", 1)[-1].strip()
                if AP._matches(reason, cfg["autopilot_parked_skip_patterns"], re.I):
                    continue
            seen.add(slug)
            title = _title_of(p.with_name(f"{slug}.md"), slug)
            chars = int(spec.get("fact_chars") or 0)
            facts = "\n".join(f"{k}: {' '.join(sec[k].split())[:chars]}" for k in spec.get("facts") or []
                              if sec.get(k, "").strip())
            advice = (spec.get("advice") or {}).get(result) or (spec.get("advice") or {}).get("default", "")
            detail = str(spec.get("detail") or "").format(
                slug=slug, result=result, todo="\n".join(f"- {t}" for t in todo), facts=facts or "-", advice=advice)
            out.append(AP.Candidate("followups", slug, title, bugfix=result in bug_results, detail=detail,
                                    context=f"report {slug}: RESULT {result}; NOT DONE: " + "; ".join(todo)[:400],
                                    weight=str((spec.get("weight") or {}).get(result) or "")))
    return out


# ---------------------------------------------------------------- plans and next steps in the repos

def repo_root(name: str, home: Path | None, cfg: dict) -> Path | None:
    """The folder of repo `name` (config repos), or `home` for "" (this repo; None = not read)."""
    if not name:
        return Path(home) if home else None
    r = AP._repos().named(name, cfg)
    return Path(r.path) if r else None


def from_repo_docs(cfg: dict, home: Path, source: str) -> list:
    """The items of the docs config autopilot_repo_docs[source] names: mode "checkboxes" = every
    unticked `- [ ]` line (autopilot_plans_item_patterns), mode "sections" = the open bullets
    under the headings in "sections". Each with its repo, file and line. Read only."""
    spec = (cfg.get("autopilot_repo_docs") or {}).get(source) or {}
    home_name = str(cfg.get("autopilot_home_repo_name") or "")
    out = []
    for d in spec.get("docs") or []:
        name = str(d.get("repo") or "")
        root = repo_root(name, home, cfg)
        if root is None or not root.is_dir():
            continue
        files = []
        for g in d.get("globs") or []:
            files += [p for p in sorted(root.glob(g)) if p.is_file() and p not in files]
        for p in files:
            rel = p.relative_to(root).as_posix()
            text = AP._read(p)
            origin = f"{name or home_name}:{rel}"
            ctx = f"{rel} in repo {name or home_name}"
            if spec.get("mode") == "checkboxes":
                for n, line in enumerate(text.splitlines(), 1):
                    m = AP._matches(line, cfg.get("autopilot_plans_item_patterns"))
                    s = (m.groupdict().get("text") or "").strip() if m else ""
                    if s and s.strip(" .`").lower() not in cfg["autopilot_empty_bullets"] and not AP.is_done(s, cfg):
                        item, progress = AP.split_progress(s, cfg)
                        out.append(AP.Candidate(source, origin, item, line=n, repo=name,
                                                context=ctx + (f"; progress: {progress}" if progress else "")))
            else:
                for heading in spec.get("sections") or []:
                    for n, s in AP.bullets_at(AP.section_lines(text, heading), cfg):
                        out.append(AP.Candidate(source, origin, s, line=n, repo=name, context=f"{ctx}, {heading}"))
    return out


# ---------------------------------------------------------------- the Claude planner

def first_json(text: str):
    """The first JSON object in `text` (a reply may wrap it in prose or a code fence)."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text or ""):
        try:
            return dec.raw_decode(text[m.start():])[0]
        except ValueError:
            continue
    raise ValueError("no JSON object in the reply")


def run_claude(prompt: str, cfg: dict, *, model: str, cwd: Path, timeout: float) -> dict:
    """One `claude -p` call (config autopilot_claude_argv, {model} filled in), the prompt on stdin,
    read-only tools only; the JSON object in its answer. Raises on any failure."""
    argv = [str(a).format(model=model) for a in cfg["autopilot_claude_argv"]]
    exe = shutil.which(argv[0]) or argv[0]
    p = subprocess.run([exe, *argv[1:]], input=prompt, cwd=str(cwd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"claude exited {p.returncode}: {(p.stderr or p.stdout).strip()[:200]}")
    try:
        outer = json.loads(p.stdout)
    except ValueError:
        outer = None
    if isinstance(outer, dict):
        if outer.get("is_error"):
            raise RuntimeError(f"claude: {str(outer.get('result'))[:200]}")
        return first_json(str(outer.get("result") or ""))
    return first_json(p.stdout)


def claude_classify(c, cfg: dict) -> dict:
    """The Claude planner's reading of one candidate: the same question as the local model's
    (autopilot classify prompt) and the same JSON shape (autopilot_classify_example)."""
    example = cfg["autopilot_classify_example"]
    prompt = AP.classify_prompt(c, cfg) + "\n\n" + str(cfg["autopilot_claude_json_note"]).format(
        example=json.dumps(example))
    out = run_claude(prompt, cfg, model=str(cfg["autopilot_claude_classify_model"]), cwd=AP.ROOT,
                     timeout=float(cfg["autopilot_claude_timeout_s"]))
    AP.check_shape(out, example)
    out["why"] = "claude"
    return out


def claude_spec_ask(prompt: str, cfg: dict) -> dict:
    """The spec planner's answer (atrium/autopilot_spec.py grill's `ask`) from the Claude planner,
    for a candidate the Claude planner classified because the local model could not (the GPU busy).
    Shares the refill's budget of Claude calls (autopilot_claude_max_per_refill); raises when it is
    used up or the answer is not shaped like autopilot_spec.example, and the task is then a draft."""
    left = AP._CLAUDE_CALLS.get("left", 0)
    if left <= 0:
        raise RuntimeError("Claude planner calls used up for this refill (autopilot_claude_max_per_refill)")
    AP._CLAUDE_CALLS["left"] = left - 1
    example = cfg["autopilot_spec"]["example"]
    full = prompt + "\n\n" + str(cfg["autopilot_claude_json_note"]).format(example=json.dumps(example))
    return run_claude(full, cfg, model=str(cfg["autopilot_claude_spec_model"]), cwd=AP.ROOT,
                      timeout=float(cfg["autopilot_claude_timeout_s"]))


# ---------------------------------------------------------------- the improvement review

def _skip_dir(name: str, cfg: dict) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in cfg["autopilot_review_skip_dirs"])


def python_files(root: Path, cfg: dict) -> list[Path]:
    """The repo's .py files, not under one of autopilot_review_skip_dirs (venvs, outputs, ...)."""
    out = []
    for here, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not _skip_dir(d, cfg))
        out += [Path(here) / f for f in sorted(files) if f.endswith(".py")]
    return out


def is_test(p: Path, cfg: dict) -> bool:
    return any(fnmatch.fnmatch(p.name, pat) for pat in cfg["autopilot_review_test_globs"])


def largest_functions(root: Path, cfg: dict) -> list[tuple[str, str, int]]:
    """[(file, function, lines)] of the longest functions outside tests, at least
    autopilot_review_min_function_lines long, longest first."""
    out = []
    for p in python_files(root, cfg):
        if is_test(p, cfg):
            continue
        try:
            tree = ast.parse(AP._read(p))
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and getattr(node, "end_lineno", None):
                n = node.end_lineno - node.lineno + 1
                if n >= int(cfg["autopilot_review_min_function_lines"]):
                    out.append((p.relative_to(root).as_posix(), node.name, n))
    return sorted(out, key=lambda x: (-x[2], x[0], x[1]))


def untested_modules(root: Path, cfg: dict) -> list[str]:
    """Modules (outside tests, at least autopilot_review_min_module_lines long) whose name no test
    file mentions, largest first."""
    files = python_files(root, cfg)
    tests = " ".join(AP._read(p) for p in files if is_test(p, cfg))
    out = []
    for p in files:
        if is_test(p, cfg) or p.name == "__init__.py":
            continue
        size = len(AP._read(p).splitlines())
        if size >= int(cfg["autopilot_review_min_module_lines"]) and not re.search(rf"\b{re.escape(p.stem)}\b", tests):
            out.append((size, p.relative_to(root).as_posix()))
    return [f for _n, f in sorted(out, key=lambda x: (-x[0], x[1]))]


def note_items(vault: Path | None, project: dict, cfg: dict) -> list[tuple[str, int, str, str]]:
    """[(note, line, heading, text)]: the open bullets under the project's analysis headings
    (its "sections", e.g. Faults / Next steps) in its vault notes."""
    if vault is None:
        return []
    out = []
    for note in project.get("notes") or []:
        text = AP._read(Path(vault) / note)
        for heading in project.get("sections") or cfg["autopilot_review_sections"]:
            out += [(note, n, heading, s) for n, s in AP.bullets_at(AP.section_lines(text, heading), cfg)]
    return out


def weak_reports(review: Path, name: str, cfg: dict, at: dt.datetime) -> list[str]:
    """One line per recent report (archive and parked, autopilot_report_days) that did not PASS,
    for a task in repo `name` ("" = this repo): its result and NOT DONE."""
    out = []
    for p in AP.recent_reports(review, cfg, at):
        sec = AP.report_sections(AP._read(p))
        if sec.get("RESULT") in ("", "PASS"):
            continue
        slug = p.name[: -len(".report.md")]
        repo = ""
        for line in AP._read(p.with_name(f"{slug}.md")).splitlines()[:25]:
            if line.startswith(f"{cfg.get('repo_header') or 'Repo'}:"):
                repo = line.split(":", 1)[1].strip()
        if repo == name:
            out.append(f"{slug}: {sec['RESULT']}; NOT DONE: " + "; ".join(AP.bullets(sec.get("NOT DONE", ""), cfg))[:300])
    return out


def project_order(cfg: dict, ledger: dict) -> list[dict]:
    """autopilot_review_projects, the one most owed a review first: fewest reviews per unit of
    weight (ledger review_turns), then the heavier, then config order."""
    projects = [p for p in cfg.get("autopilot_review_projects") or [] if float(p.get("weight") or 0) > 0]
    turns = ledger.get("review_turns") or {}
    key = lambda ip: (turns.get(str(ip[1].get("repo") or ""), 0) / float(ip[1]["weight"]),
                      -float(ip[1]["weight"]), ip[0])
    return [p for _i, p in sorted(enumerate(projects), key=key)]


def facts_for(project: dict, root: Path, review: Path, vault, cfg: dict, at: dt.datetime) -> dict:
    n = int(cfg["autopilot_review_facts_max"])
    return {"functions": largest_functions(root, cfg)[:n], "untested": untested_modules(root, cfg)[:n],
            "notes": note_items(vault, project, cfg)[:n],
            "reports": weak_reports(review, str(project.get("repo") or ""), cfg, at)[:n]}


def facts_text(f: dict) -> str:
    lines = [f"- function {fn} in {file}: {k} lines" for file, fn, k in f["functions"]]
    lines += [f"- {file}: no test file names it" for file in f["untested"]]
    lines += [f"- {note} line {n} ({h}): {s}" for note, n, h, s in f["notes"]]
    lines += [f"- report {r}" for r in f["reports"]]
    return "\n".join(lines) or "- (none found)"


def from_templates(f: dict, cfg: dict) -> list[dict]:
    """Tasks from the facts alone (config autopilot_review_templates), for when no Claude answer."""
    t, out = cfg["autopilot_review_templates"], []
    for file, fn, k in f["functions"]:
        out.append({"kind": "function", "files": [file],
                    **{x: t["function"][x].format(name=fn, file=file, lines=k, max_lines=cfg["autopilot_review_min_function_lines"])
                       for x in ("title", "before", "after")}})
    for file in f["untested"]:
        stem = Path(file).stem
        out.append({"kind": "untested", "files": [file], **{x: t["untested"][x].format(file=file, stem=stem)
                                                             for x in ("title", "before", "after")}})
    for note, n, h, s in f["notes"]:
        out.append({"kind": "note", "files": [], **{x: t["note"][x].format(text=s, note=note, line=n, section=h)
                                                    for x in ("title", "before", "after")}})
    return out


def review_candidates(*, cfg: dict, review: Path, home: Path, vault, ledger: dict, at: dt.datetime, log,
                      claude_ok: bool, gate_of, known: set, ask=None) -> tuple[list, list[str]]:
    """(candidates, one reason line per project) from the improvement review of the projects in
    config autopilot_review_projects, most owed first, until one gives new candidates. `ask`
    (tests) replaces the Claude call: ask(prompt, cwd) -> {"tasks": [...]}. `known`: keys already
    written or decided, so a project whose ideas are all used up gives way to the next."""
    reasons = []
    gap = dt.timedelta(minutes=float(cfg["autopilot_review_gap_minutes"]))
    last = ledger.setdefault("review_at", {})
    for project in project_order(cfg, ledger):
        name = str(project.get("repo") or "")
        label = name or str(cfg.get("autopilot_home_repo_name") or "this repo")
        root = repo_root(name, home, cfg)
        if root is None or not root.is_dir():
            reasons.append(f"review {label}: repo folder not found")
            continue
        try:
            if last.get(label) and at - dt.datetime.fromisoformat(last[label]) < gap:
                reasons.append(f"review {label}: reviewed at {last[label]}, next after {cfg['autopilot_review_gap_minutes']} min")
                continue
        except ValueError:
            pass
        facts = facts_for(project, root, review, vault, cfg, at)
        tasks, how = [], "templates"
        if claude_ok and cfg.get("autopilot_claude_fallback") or ask is not None:
            prompt = str(cfg["autopilot_review_prompt"]).format(
                project=label, about=str(project.get("about") or "-"), facts=facts_text(facts),
                max=int(cfg["autopilot_review_max_tasks"]), gate="\n".join(gate_of(name)) or "-")
            try:
                reply = ask(prompt, root) if ask else run_claude(
                    prompt, cfg, model=str(cfg["autopilot_claude_review_model"]), cwd=root,
                    timeout=float(cfg["autopilot_review_timeout_s"]))
                tasks = [t for t in reply.get("tasks") or [] if isinstance(t, dict) and str(t.get("title") or "").strip()]
                how = "claude"
            except Exception as e:  # noqa: BLE001 -- no answer: the facts' own templates
                log(f"AUTOPILOT review {label}: Claude planner gave no answer ({type(e).__name__}: {str(e)[:120]}); templates")
        last[label] = at.isoformat()
        turns = ledger.setdefault("review_turns", {})
        turns[name] = turns.get(name, 0) + 1
        out = _as_candidates(tasks, label, name, how, cfg, gate_of, known)
        if not out and how == "claude":  # Claude's ideas all taken: the facts still have some
            out = _as_candidates(from_templates(facts, cfg), label, name, "templates", cfg, gate_of, known)
        if not out and how == "templates":
            out = _as_candidates(from_templates(facts, cfg), label, name, how, cfg, gate_of, known)
        if out:
            reasons.append(f"review {label}: {len(out)} idea(s) ({how})")
            return out, reasons
        reasons.append(f"review {label}: every idea from it is already queued, parked or done ({facts_summary(facts)})")
    if not reasons:
        reasons.append("review: no project in config autopilot_review_projects")
    return [], reasons


def facts_summary(f: dict) -> str:
    return ", ".join(f"{len(v)} {k}" for k, v in f.items())


def _as_candidates(tasks: list, label: str, name: str, how: str, cfg: dict, gate_of, known: set) -> list:
    out = []
    for t in tasks[: int(cfg["autopilot_review_max_tasks"]) * 4]:
        files = [str(f) for f in t.get("files") or [] if str(f).strip()]
        detail = str(cfg["autopilot_review_detail"]).format(
            files=", ".join(files) or "-", before=str(t.get("before") or "-"), after=str(t.get("after") or "-"),
            why=str(t.get("why") or t.get("kind") or "-"), how=how, gate="\n".join(gate_of(name)) or "-")
        c = AP.Candidate("improve", f"review:{label}", " ".join(str(t["title"]).split()), repo=name, detail=detail,
                         context=f"improvement review of {label} ({how}); files: {', '.join(files) or '-'}")
        if c.key not in known:
            out.append(c)
        if len(out) >= int(cfg["autopilot_review_max_tasks"]):
            break
    return out
