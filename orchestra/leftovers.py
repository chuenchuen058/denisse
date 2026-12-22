"""Leftovers: the runner commits a lane's uncommitted work itself, before its own gate.

Why (17 Dec 2026): lanes often finished the work but their `git add` + `git commit` was refused
(a compound command needs an approval nobody can give unattended), so the task ended PARTIAL and
the autopilot wrote a "Follow-up: commit the files" task -- 3 times in two days. When a lane
session ends with a report, every path `git status` shows in its worktree (tracked edits and
untracked files that are not git-ignored) is staged by name (never `git add -A`) and committed
on the task branch. The runner's gate still runs afterwards, so nothing unchecked merges.

Never committed, left where they are and listed as skipped:
  - a path matching config leftover_skip (secrets-looking names, the runner's own .review/ files;
    the never_commit glob syntax of orchestra/repos.py), or one of the extra patterns the caller
    passes (the target repo's never_commit, the linked venv folders);
  - a file over leftover_max_bytes;
  - an untracked folder git lists whole (a nested repo), which `git add` would turn into a gitlink.
A skipped path the lane had already staged is unstaged, so the commit holds exactly the listed files.
Config: config.json leftover_* keys (mirrored in config_defaults.json).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from orchestra.repos import never_commit_hits
except ImportError:  # runner.py runs with orchestra/ itself on sys.path
    from repos import never_commit_hits


def _git(wt: Path, timeout: float, *args: str) -> subprocess.CompletedProcess:
    # UTF-8 whatever the console code page (see runner.git: the 2 Nov 2026 cp1252 crash).
    return subprocess.run(["git", *args], cwd=wt, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, check=False)


def changed(wt: Path, timeout: float) -> list[tuple[str, str]]:
    """(XY status, repo-relative path) for every change in the worktree, ignored files excluded.
    A rename gives both its new and its old path."""
    r = _git(wt, timeout, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if r.returncode != 0:
        raise RuntimeError(f"git status failed: {(r.stderr or r.stdout).strip()}")
    parts = r.stdout.split("\0")
    out, i = [], 0
    while i < len(parts):
        item = parts[i]
        i += 1
        if len(item) < 4:
            continue
        xy, path = item[:2], item[3:]
        out.append((xy, path))
        if "R" in xy or "C" in xy:  # -z: the source path follows as its own field
            if i < len(parts) and parts[i]:
                out.append((xy, parts[i]))
            i += 1
    return out


def sort_out(wt: Path, entries: list[tuple[str, str]], cfg: dict,
             extra_skip=()) -> tuple[list[str], list[tuple[str, str]]]:
    """(paths to commit, [(path, why skipped)])."""
    patterns = [*(cfg.get("leftover_skip") or []), *extra_skip]
    limit = cfg.get("leftover_max_bytes") or 0
    keep, skip = [], []
    for _xy, path in entries:
        if path in keep or any(p == path for p, _ in skip):
            continue
        if path.endswith("/"):
            skip.append((path, "a whole untracked folder (nested repo?)"))
        elif never_commit_hits([path], patterns):
            skip.append((path, "matches leftover_skip"))
        else:
            f = wt / path
            size = f.stat().st_size if f.is_file() else 0
            if limit and size > limit:
                skip.append((path, f"{size} bytes, over leftover_max_bytes {limit}"))
            else:
                keep.append(path)
    return keep, skip


def _pathspec_file(paths: list[str]) -> str:
    """The paths, NUL-separated, in a temp file: no command-line length limit, no quoting."""
    fd, name = tempfile.mkstemp(prefix="leftovers-", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write("\0".join(paths))
    return name


def _with_paths(wt: Path, timeout: float, paths: list[str], *args: str) -> subprocess.CompletedProcess:
    spec = _pathspec_file(paths)
    try:
        return _git(wt, timeout, *args, f"--pathspec-from-file={spec}", "--pathspec-file-nul")
    finally:
        os.unlink(spec)


def commit(wt: Path, slug: str, cfg: dict, extra_skip=(), timeout: float = 60) -> dict:
    """Commit the worktree's leftovers. Returns {"committed": [paths], "skipped": [[path, why]],
    "commit": short sha or None, "error": text or None}. Never raises for a git failure."""
    out = {"committed": [], "skipped": [], "commit": None, "error": None}
    try:
        entries = changed(wt, timeout)
        if not entries:
            return out
        keep, skip = sort_out(wt, entries, cfg, extra_skip)
        out["skipped"] = [list(s) for s in skip]
        staged_skips = [p for xy, p in entries if xy[0] not in " ?" and p in dict(skip)]
        if staged_skips:  # the lane staged it; it must not ride along in this commit
            r = _with_paths(wt, timeout, staged_skips, "reset", "-q")
            if r.returncode != 0:
                out["error"] = f"could not unstage {', '.join(staged_skips)}: {(r.stderr or r.stdout).strip()}"
                return out
        if not keep:
            return out
        r = _with_paths(wt, timeout, keep, "add")
        if r.returncode != 0:
            out["error"] = f"git add failed: {(r.stderr or r.stdout).strip()}"
            return out
        message = str(cfg.get("leftover_commit_message") or "{slug}").format(slug=slug)
        body = "\n".join(f"- {p}" for p in keep)
        r = _git(wt, timeout, "commit", "-q", "-m", message, "-m", body)
        if r.returncode != 0:
            out["error"] = f"git commit failed: {(r.stderr or r.stdout).strip()}"
            return out
        out["committed"] = keep
        out["commit"] = _git(wt, timeout, "rev-parse", "--short", "HEAD").stdout.strip() or None
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def odd_line(result: dict) -> str | None:
    """The one line for the report's ODD list, or None when there was nothing to do."""
    bits = []
    if result.get("committed"):
        bits.append(f"runner committed the lane's uncommitted work as {result.get('commit')}: "
                    + ", ".join(result["committed"]))
    if result.get("skipped"):
        bits.append("left uncommitted: " + ", ".join(f"{p} ({why})" for p, why in result["skipped"]))
    if result.get("error"):
        bits.append(f"leftover commit failed: {result['error']}")
    return "; ".join(bits) or None


def note_in_report(report: Path, line: str) -> None:
    """Add `- line` at the end of the report's ODD list (a new ODD: section if it has none).
    A "- none" placeholder there is replaced."""
    if not report.exists():
        return
    lines = report.read_text(encoding="utf-8").splitlines()
    at = next((i for i, l in enumerate(lines) if l.strip().upper().startswith("ODD:")), None)
    if at is None:
        lines += ["ODD:", f"- {line}"]
    elif lines[at].split(":", 1)[1].strip():  # "ODD: none" (or text) on the heading line itself
        rest = lines[at].split(":", 1)[1].strip()
        lines[at:at + 1] = ["ODD:", *([] if rest.strip('"').lower() == "none" else [f"- {rest}"]), f"- {line}"]
    else:
        end = at + 1
        while end < len(lines) and lines[end].lstrip().startswith("-"):
            end += 1
        if end == at + 2 and lines[at + 1].strip().strip("-").strip().strip('"').lower() == "none":
            lines[at + 1] = f"- {line}"
        else:
            lines.insert(end, f"- {line}")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")


# -- worktree cleanup: which task worktrees can Chuen remove? ------------------------------------
# Why (13 Dec 2026): an agent asked to remove 53 merged worktrees was refused by the guard hook
# (the runner manages worktrees), so the step went to Chuen as prose. This lists them and prints
# the exact lines for him; nothing here ever removes anything.
OK, DIRTY, UNMERGED, CURRENT, MAIN, MISSING = "ok", "dirty", "unmerged", "current", "main", "missing"


def list_worktrees(repo: Path, timeout: float = 60) -> list[dict]:
    """[{path, branch, prunable}] from `git worktree list --porcelain`; the main checkout is first."""
    r = _git(repo, timeout, "worktree", "list", "--porcelain")
    if r.returncode != 0:
        raise RuntimeError(f"git worktree list failed: {(r.stderr or r.stdout).strip()}")
    out, one = [], None
    for line in r.stdout.splitlines() + [""]:
        word, _, rest = line.partition(" ")
        if word == "worktree":
            one = {"path": rest, "branch": "", "prunable": False}
        elif one is None:
            continue
        elif word == "branch":
            one["branch"] = rest.removeprefix("refs/heads/")
        elif word == "prunable":
            one["prunable"] = True
        elif not line.strip():
            out.append(one)
            one = None
    return out


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def classify_worktree(repo: Path, wt: Path, base: str, current: Path | None = None,
                      timeout: float = 60) -> str:
    """One of OK (clean and every commit already on `base`: safe to remove), DIRTY (uncommitted
    or untracked files), UNMERGED (commits `base` lacks), CURRENT (the worktree of the running
    task, never removable), MAIN (the main checkout) or MISSING (folder gone; `git worktree prune`).
    Checked in that order of danger: a worktree that is both dirty and unmerged reads DIRTY."""
    if _same_path(wt, repo):
        return MAIN
    if current is not None and _same_path(wt, current):
        return CURRENT
    if not wt.is_dir():
        return MISSING
    st = _git(wt, timeout, "status", "--porcelain=v1", "--untracked-files=all")
    if st.returncode != 0 or st.stdout.strip():  # unreadable counts as not safe
        return DIRTY
    # exit 0 = HEAD is an ancestor of base; 1 = not; anything else (bad base name) = not safe
    anc = _git(wt, timeout, "merge-base", "--is-ancestor", "HEAD", base)
    return OK if anc.returncode == 0 else UNMERGED


def removable(repo: Path, base: str, current: Path | None = None, root: Path | None = None,
              timeout: float = 60) -> list[tuple[str, str, str]]:
    """[(class, path, branch)] for every worktree but the main checkout; with `root`, only those
    directly inside that folder (the runner's own worktrees). `base` is resolved to a commit in
    `repo` first: classify_worktree runs git inside each worktree, where a symbolic base such as
    HEAD (the runner's land_ref for its own repo) would name that worktree's own tip and read OK.
    A base that won't resolve is passed on as given, and every worktree then reads UNMERGED."""
    r = _git(repo, timeout, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    base = r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else base
    out = []
    for w in list_worktrees(repo, timeout):
        wt = Path(w["path"])
        if root is not None and not _same_path(wt.parent, root):
            continue
        kind = classify_worktree(repo, wt, base, current, timeout)
        if kind != MAIN:
            out.append((kind, w["path"], w["branch"]))
    return out


def removal_lines(rows: list[tuple[str, str, str]]) -> list[str]:
    """The `git worktree remove` line for each OK row, for Chuen to run from the main checkout.
    Paths are double-quoted (a space is legal in them); no --force, so git itself still refuses
    a worktree that turned dirty after the listing."""
    return [f'git worktree remove "{path}"' for kind, path, _b in rows if kind == OK]


def report(rows: list[tuple[str, str, str]]) -> str:
    """Counts per class, the rows that are not OK with why, then the removal lines."""
    kinds = [OK, DIRTY, UNMERGED, CURRENT, MISSING]
    head = ", ".join(f"{sum(1 for r in rows if r[0] == k)} {k}" for k in kinds)
    body = [f"# {kind}: {path}" for kind, path, _b in rows if kind != OK]
    return "\n".join([f"# worktrees: {head}", *body, *removal_lines(rows)]) + "\n"


# ---------------------------------------------------------------- tracked NOT DONE list
# Separate from the worktree leftovers above: these are steps a PARTIAL (or timed-out) run left
# for Chuen. The list is only ever added to: a re-run, or the archive backfill after the runner
# already recorded a report, keeps what is there and adds nothing twice.

def _report_result(report_text: str) -> str:
    m = re.match(r"RESULT:\s*(\w+)", (report_text.lstrip().splitlines() or [""])[0], re.I)
    return m.group(1).upper() if m else ""


def not_done_items(report_text: str, results=("PARTIAL",), result: str | None = None) -> list[str]:
    """The NOT DONE bullets of a report whose result is in `results`; [] otherwise or for a
    missing/empty section. `result` overrides the report's own RESULT line: the runner's verdict
    for a lane it killed (TIMEOUT) is not written in the report the lane left behind."""
    if (result or _report_result(report_text)).upper() not in {r.upper() for r in results}:
        return []
    try:
        from orchestra.aftercare import _not_done_items
    except ImportError:  # runner.py runs with orchestra/ itself on sys.path
        from aftercare import _not_done_items
    return [i for i in _not_done_items(report_text) if i.strip(" .").lower() not in ("none", "n/a")]


def _results(cfg: dict) -> list[str]:
    return cfg.get("not_done_results") or ["PARTIAL"]


def collect_not_done(review: Path, globs: list[str], results=("PARTIAL",)) -> list[tuple[str, str]]:
    """(report id, item) for every report under `review` matching `globs` whose result is in
    `results`, ordered by report id."""
    seen: dict[str, Path] = {}
    for g in globs:
        for f in review.glob(g):
            seen.setdefault(f.name.removesuffix(".md").removesuffix(".report"), f)
    out = []
    for rid in sorted(seen):
        text = seen[rid].read_text(encoding="utf-8", errors="replace")
        out += [(rid, item) for item in not_done_items(text, results)]
    return out


def render_not_done(entries: list[tuple[str, str]]) -> str:
    lines = ["# NOT DONE items of PARTIAL and TIMEOUT reports", "",
             f"Written by orchestra/leftovers.py; {len(entries)} open item(s). Do not edit by hand.", ""]
    last = None
    for rid, item in entries:
        if rid != last:
            lines += ["", f"## {rid}"]
            last = rid
        lines.append(f"- {item}")
    return "\n".join(lines) + "\n"


def read_not_done(path: Path) -> list[tuple[str, str]]:
    """The (report id, item) entries already in a list render_not_done wrote; [] if there is none."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out, rid = [], None
    for line in text.splitlines():
        if line.startswith("## "):
            rid = line[3:].strip()
        elif rid and line.startswith("- "):
            out.append((rid, line[2:].strip()))
    return out


def add_not_done(path: Path, entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Add `entries` to the list at `path`, keeping every entry already there and skipping one it
    already holds. Returns the entries actually added; the file is untouched when there are none."""
    have = read_not_done(path)
    known = set(have)
    new = []
    for e in entries:
        if e not in known:
            known.add(e)
            new.append(e)
    if new:
        merged = have + new
        # keep a report's items together, reports in the order they first appeared
        order = {rid: n for n, rid in enumerate(dict.fromkeys(r for r, _ in merged))}
        merged.sort(key=lambda e: order[e[0]])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_not_done(merged), encoding="utf-8")
    return new


def record_not_done(repo: Path, cfg: dict, report_id: str, report_text: str,
                    result: str | None = None) -> list[tuple[str, str]]:
    """The runner's hook: add one finished report's NOT DONE items to cfg not_done_file under
    `repo`. Reads only the text it is given (no archive, no git), and only records: it never
    changes whether the task is parked or retried."""
    if not cfg.get("not_done_file"):
        return []
    items = not_done_items(report_text, _results(cfg), result)
    return add_not_done(repo / cfg["not_done_file"], [(report_id, i) for i in items])


def write_not_done(review: Path, repo: Path, cfg: dict) -> list[tuple[str, str]]:
    """Backfill cfg not_done_file under `repo` from the reports under `review` (the archive is only
    on Chuen's machine); entries already listed are kept. Returns the entries added."""
    entries = collect_not_done(review, cfg.get("not_done_globs") or [], _results(cfg))
    return add_not_done(repo / cfg["not_done_file"], entries)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    p = argparse.ArgumentParser(description="List removable Orchestra worktrees and print the "
                                "`git worktree remove` lines (prints only; removes nothing).")
    p.add_argument("--repo", default=".", help="any checkout of the repo (default: here)")
    p.add_argument("--base", help="branch a worktree must be merged into (default: config default_branch)")
    p.add_argument("--current", help="the running task's worktree, never listed as removable")
    p.add_argument("--root", help="only worktrees directly inside this folder")
    p.add_argument("--not-done", metavar="REVIEW_DIR",
                   help="instead, add the NOT DONE items of the PARTIAL reports under this .review folder "
                        "to the tracked list (items already there are kept, none added twice)")
    a = p.parse_args(argv)
    here = Path(a.repo).resolve()
    cfg = json.loads((Path(__file__).resolve().parent / "config.json").read_text(encoding="utf-8"))
    if a.not_done:
        n = write_not_done(Path(a.not_done), here, cfg)
        sys.stdout.write(f"{len(n)} new NOT DONE item(s) added to {cfg['not_done_file']}\n")
        return 0
    base = a.base or cfg["default_branch"]
    # the first listed worktree is the main checkout whichever worktree --repo points at
    main_repo = Path(list_worktrees(here)[0]["path"])
    current = Path(a.current).resolve() if a.current else None
    root = Path(a.root).resolve() if a.root else None
    sys.stdout.write(report(removable(main_repo, base, current, root)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
