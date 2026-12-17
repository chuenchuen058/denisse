"""Leftovers: the runner commits a lane's uncommitted work itself, before its own gate.

Why (17 Dec 2026): lanes often finished the work but their `git add` + `git commit` was refused
(a compound command needs an approval nobody can give unattended), so the task ended PARTIAL and
the autopilot wrote a "Follow-up: commit the files" task -- 3 times in two days. Now, when a lane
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
import subprocess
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
