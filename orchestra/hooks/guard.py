"""PreToolUse hook for Orchestra sessions, loaded by the runner with `claude -p --settings`.

Real limits live here, not in the allow list (Thomas, 31 Oct: `Bash(python:*)` and
`Bash(git:*)` already allow pushing, `git -C ../denisse commit`, `reset --hard`...).

  * Write/Edit outside this session's worktree -> denied, with the worktree path to use,
    except inside the extra roots the runner passes in ORCHESTRA_WRITABLE (config
    lane_extra_write_roots, e.g. the Obsidian vault; Chuen said yes 16 Dec 2026), minus any
    path part named in ORCHESTRA_WRITABLE_DENY (config lane_extra_write_deny, e.g. .obsidian, .git).
    Paths are resolved with realpath first: the worktree's .venv is a junction to the main
    checkout's venv, so <worktree>/.venv/... looks inside but lands in the main checkout.
  * Bash: git push, git -C, reset --hard, clean -f, gh, recursive deletes, or any
    command naming the main checkout -> denied
  * the campaign controls (.review/campaign.json, .review/control.json, orchestra/campaign_seed.json)
    and `campaign.py pause|resume|stop|emergency-stop|disable-schedule` -> denied: a worker may
    not move the deadline, the concurrency or the spend cap, nor resume what Chuen paused;
    likewise game mode (.review/gamemode.json, `gamemode on|off`)
Every call appends to <worktree>/.review/hook.log, so the runner can tell the hook loaded.
Fails open on its own errors (a broken guard must not stall a run), and that is logged too.
This is a guard rail, not a sandbox: `python -c` can still do anything Python can.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

GIT = r"(^|[;&|(\n])\s*git\s+(?:-c\s+\S+\s+|--?[\w-]+(?:=\S+)?\s+)*"
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
BASH_DENY = [
    # git subcommands only count at a command position, so the word "push" inside a
    # heredoc or commit message isn't a push (first real run, 31 Oct: a report was refused)
    (GIT + r"push\b", "pushing is Chuen's step"),
    (r"(^|[;&|(\n])\s*git\s+-C\b", "git -C can reach another checkout; run git inside this worktree"),
    (GIT + r"reset\s+--hard\b", "reset --hard throws work away"),
    (GIT + r"clean\s+-\w*f", "git clean -f deletes untracked files"),
    (r"(^|[\s;&|])gh\s", "the GitHub CLI acts on the public repo"),
    (r"\brm\s+-\w*r\w*f|\brm\s+-\w*f\w*r|\bRemove-Item\b[^|;&]*-Recurse|\brmdir\s+/s", "recursive delete"),
    (r"\bworktree\s+(remove|prune)\b", "the runner manages worktrees"),
]


# Campaign controls belong to Chuen (orchestra/campaign.py). Matched by name anywhere, so a
# worker's own worktree copy is refused too: it has no business editing one.
CONTROL_FILES = re.compile(r"(^|/)\.review/(campaign|control|gamemode)\.json$|(^|/)campaign_seed\.json$", re.I)
CONTROL_NAMES = re.compile(r"\b(campaign|control|gamemode)\.json\b|\bcampaign_seed\.json\b", re.I)
WRITE_HINT = re.compile(r">|\btee\b|\b(cp|mv|rm|del|copy|move|touch|truncate|ren|rename)\b|\bsed\s+-i|"
                        r"Set-Content|Add-Content|Out-File|Copy-Item|Move-Item|Remove-Item|New-Item|"
                        r"write_text|write_bytes|open\(|json\.dump|os\.replace|os\.rename|unlink|shutil", re.I)
CONTROL_CLI = re.compile(r"campaign(\.py)?[\"']?\s+(pause|resume|stop|emergency-stop|disable-schedule)\b"
                         r"|gamemode(\.py)?[\"']?\s+(on|off)\b", re.I)  # game mode too (orchestra/gamemode.py)


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\s*(?=\n|$)", re.S)


def strip_heredocs(cmd: str) -> str:
    """A heredoc body is text being written, not commands being run."""
    return HEREDOC.sub("<<HEREDOC", cmd)


def norm(p: str, real: bool = False) -> str:
    """Compare-ready path: absolute, case-folded, forward slashes. real=True also follows
    symlinks and junctions, so the check is on where a write actually lands."""
    p = os.path.realpath(p) if real else os.path.abspath(p)
    return os.path.normcase(p).replace("\\", "/").rstrip("/")


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def extra_roots() -> list:
    raw = os.environ.get("ORCHESTRA_WRITABLE", "")
    return [norm(r, real=True) for r in raw.split(os.pathsep) if r.strip()]


def denied_parts() -> set:
    raw = os.environ.get("ORCHESTRA_WRITABLE_DENY", "")
    return {p.strip().lower() for p in raw.split(os.pathsep) if p.strip()}


def decide(data: dict, worktree: str, main: str) -> str | None:
    tool = data.get("tool_name")
    inp = data.get("tool_input") or {}
    if tool in WRITE_TOOLS:
        path = inp.get("file_path") or inp.get("notebook_path") or ""
        if not path:
            return None
        cwd = data.get("cwd") or worktree
        full = path if os.path.isabs(path) else os.path.join(cwd, path)
        target, wt = norm(full, real=True), norm(worktree, real=True)
        if CONTROL_FILES.search(target) or CONTROL_FILES.search(norm(full)):
            return (f"Denied by the Orchestra guard: {path} is a campaign control (deadline, slots, spend "
                    "cap, pause). Only Chuen changes it. Finish the rest and note this under ODD.")
        if inside(target, wt):
            return None
        for root in extra_roots():
            if inside(target, root):
                parts = {p.lower() for p in target[len(root):].split("/") if p}
                bad = parts & denied_parts()
                if bad:
                    return (f"Denied by the Orchestra guard: {path} is inside {sorted(bad)[0]}, which lanes "
                            "may not write (it is rewritten by its app or holds history).")
                return None
        if inside(norm(full), norm(worktree)):
            # looks inside, resolves outside: a link such as the .venv junction
            return (f"Writes must stay inside this task's worktree {worktree}; {path} goes through "
                    f"a link and really lands in {os.path.realpath(full)}. Don't write through links.")
        hint = ""
        m = norm(main, real=True) if main else ""
        if m and inside(target, m):
            hint = f" Write {os.path.join(worktree, target[len(m) + 1:])} instead."
        return f"Writes must stay inside this task's worktree {worktree}; {path} is outside it.{hint}"
    if tool == "Bash":
        cmd = strip_heredocs(inp.get("command") or "")
        if CONTROL_CLI.search(cmd):
            return ("Denied by the Orchestra guard: pause/resume/stop are Chuen's controls "
                    "(`campaign.py status` is fine). Finish the rest and note this under ODD.")
        if CONTROL_NAMES.search(cmd) and WRITE_HINT.search(cmd):
            return ("Denied by the Orchestra guard: this command looks like it changes a campaign control "
                    "file; only Chuen does. Finish the rest and note this under ODD.")
        for pat, why in BASH_DENY:
            if re.search(pat, cmd, re.I | re.M):
                return f"Denied by the Orchestra guard ({why}). Finish the rest and note this under ODD."
        low = cmd.replace("\\", "/").lower()
        # no main checkout named: norm("") would be the hook's own working directory
        mains = {norm(main).lower(), str(main).replace("\\", "/").lower().rstrip("/")} if main else set()
        if any(m and m in low.replace(m + "-wt", "") for m in mains):
            return f"Denied: this command names the main checkout {main}. Work in the worktree {worktree}."
    return None


def _log(log: Path | None, line: str) -> None:
    """hook.log is the runner's record of the hook; failing to write it never changes a decision."""
    if log is None:
        return
    try:
        with log.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def main() -> int:
    worktree = os.environ.get("ORCHESTRA_WORKTREE", "")
    mainrepo = os.environ.get("ORCHESTRA_MAIN", "")
    log = Path(worktree, ".review", "hook.log") if worktree else None
    try:
        # The event is UTF-8. On Windows sys.stdin would decode it with the ANSI code page, so a
        # non-ASCII path would no longer match the worktree it is inside.
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        why = decide(data, worktree, mainrepo) if worktree else None
    except Exception as e:  # fail open, but leave a trace
        _log(log, f"guard error: {e!r}")
        return 0
    _log(log, f"{data.get('tool_name')} {'DENY ' + why if why else 'ok'}")
    if why:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "permissionDecision": "deny",
                                                 "permissionDecisionReason": why}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
