"""Checked handoff: save a stuck or full Claude Code session before /clear or a reset.

The agent writes the narrative (goal, current state, files, changes, failed approaches,
next step) to a draft file; this script CHECKS it against reality before saving it:
every required section is present, every file named under the files section exists,
and the git state (branch, HEAD, uncommitted files) plus an optional test command are
recorded as they are now. The checked note goes into the vault next to the automatic
session captures, and one line goes into today's handoff log.

    python -m atrium.checked_handoff --project denisse --draft draft.md [--cwd DIR] [--test "cmd"]

Exit 0 = saved and every check passed; 1 = saved but a check failed (the note says
which); 2 = not saved (draft unreadable or missing a section, or no vault).
Every path, heading, label and limit lives in atrium/config.json "checked_handoff"
(shipped values: atrium/config_defaults.json).
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

from . import conf, handoff
from .context import VAULT


def cfg() -> dict:
    return conf.layered(("checked_handoff",), ("checked_handoff",))


def sections(text: str) -> dict[str, str]:
    """'## Heading' -> body, headings compared case-insensitively. A '#' line inside a fenced
    code block (a shell comment in a pasted command) is body, not a heading; a heading that
    comes twice keeps both bodies."""
    out, cur, fence = {}, None, None
    for line in text.splitlines():
        f = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        mark = f.group(1) if f else ""
        if mark and fence is None:
            fence = mark
        elif mark and mark[0] == fence[0] and len(mark) >= len(fence) and line.strip() == mark:
            fence = None
        m = None if (fence or mark) else re.match(r"^#{1,6}\s+(.*?)\s*$", line)
        if m:
            cur = m.group(1).strip().lower()
            out.setdefault(cur, "")
        elif cur is not None:
            out[cur] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def missing_sections(text: str, c: dict) -> list[str]:
    have = sections(text)
    return [s for s in c["required_sections"] if s.lower() not in have or not have[s.lower()]]


def _run(cmd: list[str] | str, cwd: Path, timeout: int, shell: bool = False, both: bool = True):
    """(exit code, output): stdout and stderr together, stripped; both=False: stdout alone, as
    printed (git's porcelain lines start with a meaningful space, and a warning on stderr is
    not one of them). (None, why) when the command could not be run or timed out."""
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           shell=shell, encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout + p.stderr).strip() if both else p.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)


def git_facts(cwd: Path, c: dict) -> list[tuple[bool, str]]:
    L, t, git = c["labels"], c["git_timeout_s"], list(c["git"])
    code, _ = _run([*git, "rev-parse", "--is-inside-work-tree"], cwd, t)
    if code != 0:
        return [(True, L["no_git"])]
    _, branch = _run([*git, "rev-parse", "--abbrev-ref", "HEAD"], cwd, t)
    _, head = _run([*git, "log", "-1", "--format=%h %s"], cwd, t)
    facts = [(True, L["branch"].format(branch=branch, head=head))]
    code, status = _run([*git, *c["git_status_args"]], cwd, t, both=False)
    if code != 0:  # the tree's state is not known: said, never written down as clean or as files
        why = " ".join(str(status).split()) if code is None else code
        return facts + [(False, L["no_status"].format(why=why))]
    dirty = [l for l in status.splitlines() if l.strip()]
    if dirty:
        shown = dirty[:c["max_dirty_listed"]]
        more = len(dirty) - len(shown)
        facts.append((True, L["dirty"].format(n=len(dirty), files=", ".join(s[3:] for s in shown),
                                              more=L["more"].format(n=more) if more else "")))
    else:
        facts.append((True, L["clean"]))
    return facts


def file_checks(text: str, cwd: Path, c: dict) -> list[tuple[bool, str]]:
    body = sections(text).get(c["files_section"].lower(), "")
    paths = re.findall(c["path_pattern"], body)
    out = []
    for p in dict.fromkeys(paths):
        f = Path(p) if Path(p).is_absolute() else cwd / p
        out.append((f.exists(), c["labels"]["file_ok" if f.exists() else "file_missing"].format(path=p)))
    return out


def test_check(cmd: str, cwd: Path, c: dict) -> tuple[bool, str]:
    code, out = _run(cmd, cwd, c["test_timeout_s"], shell=True)
    tail = "\n".join(out.splitlines()[-c["test_tail_lines"]:])
    ok = code == 0
    return ok, c["labels"]["test"].format(cmd=cmd, code=code, tail=tail)


def note_path(project: str, c: dict, vault: Path, today: str) -> Path:
    d = vault / c["dir"]
    base = c["file"].format(date=today, project=project)
    p = d / base
    n = 2
    while p.exists():
        p = d / c["file_again"].format(date=today, project=project, n=n)
        n += 1
    return p


def render(project: str, draft: str, checks: list[tuple[bool, str]], cwd: Path, c: dict,
           note: str, now: dt.datetime) -> str:
    L = c["labels"]
    lines = [L["ok_mark"] + " " + t if ok else L["bad_mark"] + " " + t for ok, t in checks]
    front = c["frontmatter"].format(name=note, project=project, date=now.date().isoformat(),
                                    tags=", ".join(c["tags"]))
    return (front + "\n" + c["title"].format(project=project, date=now.date().isoformat()) + "\n\n"
            + draft.strip() + "\n\n"
            + c["checks_heading"].format(time=now.strftime(c["time_format"]), cwd=cwd) + "\n"
            + "\n".join(f"- {l}" for l in lines) + "\n\n"
            + c["resume_heading"] + "\n\n" + c["resume_prompt"].format(note=note) + "\n")


def save(project: str, draft: str, cwd: Path, test: str | None = None,
         vault: Path | None = None, now: dt.datetime | None = None) -> tuple[int, str]:
    c = cfg()
    vault = Path(vault) if vault else VAULT
    now = now or dt.datetime.now()
    if not vault.is_dir():
        return 2, c["labels"]["no_vault"]
    miss = missing_sections(draft, c)
    if miss:
        return 2, c["labels"]["missing"].format(sections=", ".join(miss))
    checks = git_facts(cwd, c) + file_checks(draft, cwd, c)
    if test:
        checks.append(test_check(test, cwd, c))
    p = note_path(project, c, vault, now.date().isoformat())
    p.parent.mkdir(parents=True, exist_ok=True)
    note = p.stem
    p.write_text(render(project, draft, checks, cwd, c, note, now), encoding="utf-8")
    nxt = sections(draft).get(c["next_section"].lower(), "")
    nxt = re.sub(r"\s+", " ", nxt)[:c["next_chars"]]
    handoff.remember(c["agent"], [c["line"].format(project=project, next=nxt, note=note)],
                     vault=vault, now=now)
    failed = [t for ok, t in checks if not ok]
    msg = c["labels"]["saved"].format(path=p)
    if failed:
        return 1, msg + "\n" + c["labels"]["failed"].format(n=len(failed)) + "\n" + "\n".join(failed)
    return 0, msg


def main(argv: list[str] | None = None) -> int:
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("--project", required=True)
    a.add_argument("--draft", required=True, type=Path)
    a.add_argument("--cwd", type=Path, default=Path.cwd())
    a.add_argument("--test", default=None)
    args = a.parse_args(argv)
    # a Windows console is cp1252: a path or a test's output outside it must not turn a saved
    # handoff into a traceback (exit 1 would then say a check failed)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        draft = args.draft.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:  # nothing was saved: exit 2, as the contract above says
        print(cfg()["labels"]["no_draft"].format(path=args.draft, why=type(exc).__name__))
        return 2
    code, msg = save(args.project, draft, args.cwd.resolve(), args.test)
    print(msg)
    return code


if __name__ == "__main__":
    sys.exit(main())
