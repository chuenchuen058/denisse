"""python -m atrium digest --results [--week YYYY-MM-DD] [--dry]: the weekly results digest.

What got measured or shipped, with numbers, per project, once per finished week, the raw
material for the master's story (task 2026-12-17T1349). Weekly, on the weeks digest.weekly
uses, so the two digests of a week cover the same days: the work arrives in Orchestra tasks of
hours to days, so a daily page would be mostly empty, and a month is too long to remember what
a number was for.

The source is Orchestra's archive: a task that passed and merged is moved, with its report, to
review/archive/<the day>/. Each report there whose first line is the pass line gives its title,
its commits and the DONE lines that carry a number. Tasks are grouped by project (the first
project whose pattern matches the task), and the week goes into one vault page, appended under a
hidden marker so a week is written once however often the hourly task runs. Only that page is
committed in the vault. Everything (paths, patterns, wording) is atrium/config.json
digest.results.
"""
from __future__ import annotations

import datetime as dt
import re
import subprocess
from pathlib import Path

from . import chatlog, conf, digest, handoff


def cfg() -> dict | None:
    """digest.results, or None when an older config copy has no such block."""
    return conf.section("digest").get("results")


def _field(text: str, name: str) -> str:
    for line in text.splitlines():
        if line.startswith(name + ":"):
            return line.split(":", 1)[1].strip()
    return ""


def _section(text: str, header: str, header_re: re.Pattern) -> list[str]:
    """The lines after the report header line `header`, up to the next header line."""
    out, inside = [], False
    for line in text.splitlines():
        if inside and header_re.match(line):
            break
        if inside:
            out.append(line)
        elif line.strip() == header:
            inside = True
    return out


def _cut(s: str, n: int) -> str:
    ell = conf.section("digest")["ellipsis"]
    return s if len(s) <= n else s[:n - len(ell)] + ell


def _days(start: dt.datetime, end: dt.datetime) -> list[dt.date]:
    d, out = start.date(), []
    while d < end.date():
        out.append(d)
        d += dt.timedelta(days=1)
    return out


def tasks(review: Path, start: dt.datetime, end: dt.datetime, c: dict) -> list[dict]:
    """The week's passed tasks from review/archive/<day>/: [{slug, title, day, project, numbers, commits}],
    oldest day first."""
    header_re, number_re = re.compile(c["header_pattern"]), re.compile(c["number_pattern"])
    projects = [(p["name"], re.compile(p["tasks"])) for p in c["projects"]]
    out = []
    for day in _days(start, end):
        folder = review / "archive" / day.isoformat()
        for rp in sorted(folder.glob("*.report.md")):
            try:
                report = rp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if report.splitlines()[:1] != [c["pass_line"]]:
                continue
            slug = rp.name[:-len(".report.md")]
            try:
                task = (folder / f"{slug}.md").read_text(encoding="utf-8", errors="replace")
            except OSError:
                task = ""
            title = next((l[2:].strip() for l in task.splitlines() if l.startswith("# ")), slug)
            hay = "\n".join([title, slug, *(_field(task, f) for f in c["match_fields"])])
            project = next((name for name, pat in projects if pat.search(hay)), c["unmatched"])
            bullet = c["bullet"]
            done = [l.strip()[len(bullet):].strip() for l in _section(report, c["done_header"], header_re)
                    if l.strip().startswith(bullet.strip())]
            numbers = [_cut(l, c["line_chars"]) for l in done if number_re.search(l)][:c["lines_per_task"]]
            commits = re.findall(c["commit_pattern"], _field(report, c["commits_field"]))
            out.append(dict(slug=slug, title=_cut(title, c["title_chars"]), day=day.isoformat(),
                            project=project, numbers=numbers, commits=commits))
    return out


def body(found: list[dict], start: dt.datetime, c: dict) -> str:
    """The week's section: projects in config order (unmatched last), tasks in archive order."""
    order = [p["name"] for p in c["projects"]] + [c["unmatched"]]
    blocks = [c["marker"].format(week_id=start.date().isoformat()),
              c["week_heading"].format(week=start.strftime(c["week_format"]))]
    for name in order:
        mine = [t for t in found if t["project"] == name]
        if not mine:
            continue
        lines = [c["project_heading"].format(project=name), ""]
        for t in mine:
            hashes = c["hash_join"].join(c["hash"].format(hash=h[:c["hash_chars"]]) for h in t["commits"])
            lines.append(c["task_line"].format(title=t["title"], day=t["day"],
                                               commits=c["commits"].format(hashes=hashes) if hashes else ""))
            lines += [c["number_line"].format(text=n) for n in t["numbers"]] or [c["no_numbers"]]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _commit(vault: Path, page: Path, msg: str) -> str:
    """Commit the page alone in the vault; "" or the error."""
    g = conf.section("chatlog")
    rel = str(page.relative_to(vault))
    try:
        for args in (["add", "--", rel], ["commit", "-q", "-m", msg, "--", rel]):
            subprocess.run([*g["git"], *args], cwd=vault, check=True, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=g["git_timeout_s"])
    except (OSError, subprocess.SubprocessError) as exc:
        return (getattr(exc, "stderr", "") or str(exc)).strip()
    return ""


def run(dry: bool = False, repo: Path | None = None, vault: Path | None = None,
        now: dt.datetime | None = None, commit: bool = True, week: dt.date | None = None) -> str:
    """Write each due week's results section once. week: that date's week instead of the due ones."""
    c = cfg()
    if not c or not c.get("on"):
        return (c or {}).get("words", {}).get("off", "results digest: off (digest.results)")
    w, wc = c["words"], digest._wc()
    repo = Path(repo) if repo else digest.repo_root()
    vault = Path(vault) if vault else handoff.VAULT
    now = now or dt.datetime.now().replace(microsecond=0)
    weeks = [digest.week_start(dt.datetime.combine(week, dt.time(12)), wc)] if week else digest.due_weeks(now, wc)
    page = vault / c["page"]
    chatlog._guard(vault, page)
    msgs = [w["dry_header"]] if dry else []
    for start in weeks:
        said = dict(week=start.strftime(c["week_format"]), page=c["page"])
        found = tasks(repo / c["review"], start, start + dt.timedelta(days=7), c)
        if not found:
            msgs.append(w["none"].format(**said))
            continue
        text = body(found, start, c)
        if dry:
            msgs.append(text)
            continue
        old = page.read_text(encoding="utf-8") if page.exists() else ""
        if c["marker"].format(week_id=start.date().isoformat()) in old:
            msgs.append(w["already"].format(**said))
            continue
        page.parent.mkdir(parents=True, exist_ok=True)
        if not old:
            page.write_text(c["new_page"], encoding="utf-8", newline="\n")
        chatlog._append(page, text)
        msg = w["saved"].format(n=len(found), projects=len({t["project"] for t in found}), **said)
        if commit:
            err = _commit(vault, page, c["commit"].format(week_id=start.date().isoformat()))
            msg += w["not_committed"].format(error=err) if err else ""
        msgs.append(msg)
    return (w["dry_join"] if dry else "\n").join(msgs)
