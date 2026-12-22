"""Autopilot: when Orchestra's queue runs dry, write the next tasks (Chuen, 9 Nov 2026: "I want
it to be autonomous so an AI agent puts the prompt in Claude Code for me and updates it
continuously so I don't have to put it in myself").

    made = refill(cfg=..., review=..., repo=..., vault=..., state=..., available=..., power=...,
                  busy=..., files_of=..., log=...)

The runner calls it once the queue has had no runnable Queue: auto task for config
autopilot_empty_ticks ticks in a row (orchestra/runner.py autopilot_step, idle_ticks() here);
every decision it takes is one `AUTOPILOT ...` line in runner.log, and a refill that wrote
tasks one `REFILL <n> task(s) from <notes>` line (autopilot_refill_log). Every task's body
starts with a Source: line naming the note and line it came from (autopilot_source_line).

Where the work comes from (each a switch in config autopilot_sources, read in that order; those
listed in autopilot_sources_off are not read: shipped, not_done / odd / parked,
docs/orchestra_vs_thomas.md):
  hot_active, projects  the vault's live lists, config autopilot_vault_lists: hot.md "Active
            right now", then Atlas/Projects/Projects overview.md "Needs you this week" and
            "Orchestra tidy" (task 2026-12-11T2130: the Inbox alone had run dry, so from 15 Nov
            the planner logged "nothing new in the sources" once and wrote nothing for weeks)
  plans     the unticked `- [ ]` items of Chuen's project plans, config autopilot_plans (13 Dec
            2026: "his plans are Orchestra's to-do list"): each plan names the repo its work is
            done in (config repos, orchestra/repos.py); the first unticked item of every stage
            first, then the second, ...; a dated progress note after the item is context. Such
            a task gets a Repo: and a Plan-Item: line (config repo_header, plan_item_header) and,
            for Queue: auto, that repo's own gate
  inbox     Inbox lines in the vault's Atlas/Task Ideas.md
  not_done  NOT DONE lines of recent reports (archive and parked)
  odd       ODD lines of recent reports
  parked    parked tasks (a follow-up, unless the runner parked it waiting on Chuen)
  waiting   hot.md "Waiting on Chuen" items (not Orchestra's own block, which is generated); off
            unless config autopilot_waiting_source is true: those lines are Chuen's own errands
            (15 Nov 2026), and the struck-through ones were already done
  sessions  what Chuen asked for again and again in his own past agent sessions (the vault's
            session and chat notes), ranked by recurrence and recency, each with links to the
            notes it came from (atrium/autopilot_sessions.py, config autopilot_sessions)
  vault_ideas  open items anywhere in the vault's project notes (open bullets under configured
            sections, unticked `- [ ]` lines) and idea rows of Atlas/Links.md, each linking to the
            [[note#heading]] it came from (atrium/autopilot_ideas.py, config autopilot_vault_ideas)
  followups, repo_plans, next_steps  (task 2026-12-16T0001) one follow-up per PARTIAL / TIMEOUT
            report (its facts and what to do differently), the unticked plan items and "Next steps"
            bullets in the repos' own docs (atrium/autopilot_review.py)
  goals     when the Inbox runs low, the Claude planner reads Atlas/Goals.md, each project's vault
            pages and repo docs and writes next steps (a result, a demo, an open question closed)
            into the Inbox (atrium/autopilot_goals.py, config autopilot_goals); not read directly
  maintenance  the daily maintenance jobs in config autopilot_maintenance_jobs (dead code, shipped
            experiments, missing tests, stale tests, near-duplicate code; task 2026-12-21T0241): at most
            one task per job per repo per day, its text from config, last day kept in state.json
hot_active is off as shipped (16 Dec 2026: hot.md "Active right now" is status, not tasks).

Never idle (task 2026-12-16T0001): when a lane slot with allowance has been free for
autopilot_idle_minutes (the runner's `must`) and the sources give nothing runnable, the improvement
review in atrium/autopilot_review.py writes the tasks, and failing that one AUTOPILOT line per
source says why.

One home for ideas (config autopilot_ideas_home; 16 Dec 2026): with the Inbox read, the sources it
collects (sessions, vault_ideas, not_done, odd, when on) are not planned directly; every idea is
appended once to the Inbox of Atlas/Task Ideas.md with its link and date, and the planner reads the
Inbox first: Chuen's own lines, then the found ones (source "found"). A line that becomes a task moves
to "Turned into tasks" with the task's name; the runner ticks it when the task merges.

Spec grilling (atrium/autopilot_spec.py, config autopilot_spec; 16 Dec 2026): before a picked idea
from any source is queued, the planner writes its spec (goal, done-when check, files, gate, risks,
decisions), which becomes the task body; a decision no note or repo file backs is marked GUESS, and
an idea whose decisions are mostly GUESS becomes one question for Chuen (a draft titled with it,
listed in hot.md "Waiting on Chuen") instead of a task to build. The planner is the local model when
the classifier is, or the Claude planner when that answered instead (GPU busy; refill's `grill`
injects one in tests). With no planner answer (timeout, error, broken JSON) the idea is held and planned
again next refill, counted per Source-Key in .review/autopilot_planner_retries.json; after
autopilot_spec max_planner_retries tries it is a draft. orchestra/respec.py re-plans such drafts.

From every source, a line struck through (it starts with one of config autopilot_struck_open:
~~...~~ and the like) or marked done (a regex in autopilot_done_markers) is done, not work.

What decides (the model's job, not a keyword list, AGENTS.md Rule 0): each candidate goes to
the local model (config autopilot_classifier "model") with the question in config, answered
as JSON: is it actionable, repo-only, a bug fix, a title, the files it would touch, and the
action it would take outside the repo as Chuen (outside_action, judged by the rule in the
prompt). If the local model can't answer (GPU busy, Ollama down) the Claude planner is asked
(config autopilot_claude_*, while the Claude lane has allowance); with no answer at all the
fallback rule in config applies, and it never says repo-only: the task is then a draft. Queue:
auto only for repo-only work whose gate can run here, on a guarded lane with a gate of a known
shape (orchestra/unattended.py); anything else (an outside action named, not repo-only) is Queue: draft, which
the runner lists in hot.md "Waiting on Chuen". The task body still tells the lane to stop
and put such a thing on HUMAN.

Limits, all in config: the laptop on AC (unknown counts as AC, as for dispatch); a lane with
allowance (not LIMITED, spend cap not reached for a priced lane); at most
autopilot_max_per_hour / _per_day / _per_refill new tasks; never a task whose files overlap a
queued or running task (or another new one); never anything open, parked or done in the
last autopilot_dedupe_days (same title or file slug, queued, running, parked or archived, or
the same source line already decided). A live-list line the model could not read yet
(autopilot_fallback_hold) is held and asked again, not decided on the fallback rule. Work is
spread over the lanes with allowance left: the one with the fewest recent runs gets it. A bug
fix goes to bugfix_lane whatever that says, unless that lane has no allowance.

The ledger of decisions is <review>/autopilot.json. The only vault writes are the ideas home's, in
the Inbox note, under the vault lock (atrium/autopilot_ideas.py); every other note is only read. Tests
pass a temp vault and inject `classify`, `grill`, `create` and `lock`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER = "autopilot.json"
FINAL = ("created", "dropped", "exists")  # statuses that block the same source line again
PLANNER_RETRIES = "autopilot_planner_retries.json"


@dataclass
class Candidate:
    source: str            # inbox / not_done / odd / parked / waiting
    origin: str            # where it came from: a note name or a task slug
    text: str              # the line itself
    context: str = ""      # what the classifier and the task body also get
    bugfix: bool = False   # known from the source alone (a PARTIAL/FAIL follow-up, a failed park)
    line: int = 0          # 1-based line in the note it came from; 0 = not from a note
    repo: str = ""         # the repo the work is done in (config repos); "" = this repo
    ident: str = ""        # what makes it the same idea, when not its source, origin and text (sessions)
    link: str = ""         # [[note#heading]] it came from, when finer than origin (vault_ideas)
    raw: str = ""          # an Inbox line's exact bullet text, to move it when picked (inbox, found)
    detail: str = ""       # more of the task body: a follow-up's report facts, a review idea's before/after
    weight: str = ""       # the task's Weight: ("" = config autopilot_weight); a TIMEOUT follow-up gets a longer cap
    reading: dict | None = None  # the source's own reading, written from config (maintenance): no model, no grilling

    @property
    def where(self) -> str:
        """The note and line (hot.md line 23), or the origin when there is no line."""
        return f"{self.origin} line {self.line}" if self.line else self.origin

    @property
    def key(self) -> str:
        if self.ident:
            return hashlib.sha1(self.ident.encode("utf-8")).hexdigest()[:16]
        norm = " ".join(self.text.lower().split())
        return hashlib.sha1(f"{self.source}|{self.origin}|{norm}".encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- reading the sources

BULLET = re.compile(r"^\s*[-*+]\s+(?:\[( |x|X)\]\s+)?(.+?)\s*$")


def section_lines(text: str, heading: str) -> list[tuple[int, str]]:
    """(1-based line number, line) for the body under a markdown heading named `heading` (any
    level), up to the next heading of the same or a higher level. The exact name wins; else
    the first heading that starts with it as whole words ("Orchestra tidy" finds "Orchestra
    tidy (waiting on your yes)")."""
    lines = text.splitlines()
    want = " ".join(heading.split()).lower()
    if not want:
        return []
    heads = []
    for i, line in enumerate(lines):
        m = re.match(r"^(#+)\s+(.*?)\s*#*\s*$", line)
        if m:
            heads.append((i, len(m.group(1)), " ".join(m.group(2).split()).lower()))
    hit = next((h for h in heads if h[2] == want), None)
    hit = hit or next((h for h in heads if h[2].startswith(want) and not h[2][len(want)].isalnum()), None)
    if hit is None:
        return []
    i, level, _ = hit
    body = []
    for n in range(i + 1, len(lines)):
        h = re.match(r"^(#+)\s", lines[n])
        if h and len(h.group(1)) <= level:
            break
        body.append((n + 1, lines[n]))
    return body


def section(text: str, heading: str) -> str:
    """The body under a markdown heading named `heading` (section_lines), as text."""
    return "\n".join(line for _n, line in section_lines(text, heading))


def is_done(s: str, cfg: dict) -> bool:
    """A bullet's text is done: struck through (it opens with one of config autopilot_struck_open,
    as hot.md's "~~Send the UROP emails ...~~ sent (Chuen, 10 Nov)") or it matches one of the
    regexes in autopilot_done_markers (case-insensitive). A marker that will not compile is
    skipped: it can only ever have kept a line out."""
    s = s.strip()
    if any(m and s.startswith(m) for m in cfg.get("autopilot_struck_open") or []):
        return True
    for pat in cfg.get("autopilot_done_markers") or []:
        try:
            if re.search(pat, s, re.I):
                return True
        except re.error:
            continue
    return False


def bullets_at(lines: list[tuple[int, str]], cfg: dict) -> list[tuple[int, str]]:
    """(line number, text) of the open bullet lines that say something: not a checked `- [x]`,
    not struck through or marked done (is_done), not one of config autopilot_empty_bullets."""
    empty = cfg["autopilot_empty_bullets"]
    out = []
    for n, line in lines:
        m = BULLET.match(line)
        if not m or (m.group(1) or "").lower() == "x":
            continue
        s = m.group(2).strip()
        if s and s.strip(" .`").lower() not in empty and not is_done(s, cfg):
            out.append((n, s))
    return out


def bullets(text: str, cfg: dict) -> list[str]:
    """The text of bullets_at() for a block of text."""
    return [s for _n, s in bullets_at(list(enumerate(text.splitlines(), 1)), cfg)]


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def report_sections(text: str) -> dict:
    """RESULT and the NOT DONE / ODD blocks of a session report."""
    out, key = {}, None
    for line in text.splitlines():
        h = re.match(r"^([A-Z][A-Z ]+):\s*(.*)$", line)
        if h:
            key = h.group(1).strip()
            out[key] = h.group(2)
        elif key:
            out[key] += "\n" + line
    # Consumers compare a status word, even when the section includes commentary.
    m = re.search(r"^RESULT:[ \t]*(\w+)", text.lstrip(), re.I | re.M)
    out["RESULT"] = m.group(1).upper() if m else ""
    return out


def from_inbox(vault: Path | None, cfg: dict) -> list[Candidate]:
    """The Inbox lines: Chuen's own first (source inbox), then the ones the autopilot found and
    appended (they carry config autopilot_ideas_home marker; source found_source), each in note order."""
    if vault is None:
        return []
    note = cfg["autopilot_inbox_note"]
    body = section_lines(_read(vault / note), cfg["autopilot_inbox_heading"])
    home = cfg.get("autopilot_ideas_home") or {}
    marker, found = str(home.get("marker") or ""), str(home.get("found_source") or "found")
    own, theirs = [], []
    for n, s in bullets_at(body, cfg):
        if marker and marker in s:
            from atrium import autopilot_ideas
            text, link, day = autopilot_ideas.parse_found(s, cfg)
            ctx = str(home.get("found_context") or "").format(date=day or "-")
            theirs.append(Candidate(found, note, text, context=ctx, line=n, raw=s, link=link))
        else:
            own.append(Candidate("inbox", note, s, line=n, raw=s))
    return own + theirs


def wanted(cfg: dict) -> list[str]:
    """The sources read: autopilot_sources less autopilot_sources_off, less "waiting" unless
    autopilot_waiting_source."""
    off = set(cfg.get("autopilot_sources_off") or [])
    if not cfg.get("autopilot_waiting_source"):
        off.add("waiting")
    return [s for s in cfg["autopilot_sources"] if s not in off]


def home_collects(cfg: dict, vault: Path | None) -> list[str]:
    """The sources whose ideas go to the Inbox instead of straight to the planner (config
    autopilot_ideas_home collect, those that are read), when the home is on, there is a vault and
    the Inbox is read; else []."""
    home = cfg.get("autopilot_ideas_home") or {}
    want = wanted(cfg)
    if not home.get("on") or vault is None or "inbox" not in want:
        return []
    return [s for s in home.get("collect") or [] if s in want and s != "inbox"]


def from_vault_list(vault: Path | None, cfg: dict, source: str) -> list[Candidate]:
    """The open bullets of one of the vault's live lists (config autopilot_vault_lists[source]:
    a note and the sections read, in order), each with its note and line. Read only."""
    spec = (cfg.get("autopilot_vault_lists") or {}).get(source) or {}
    note = spec.get("note")
    if vault is None or not note:
        return []
    text = _read(vault / note)
    out = []
    for heading in spec.get("sections") or []:
        out += [Candidate(source, note, s, line=n) for n, s in bullets_at(section_lines(text, heading), cfg)]
    return out


def _matches(text: str, patterns, flags=0):
    """The first re.search hit of one of `patterns` in `text`; a pattern that will not compile is skipped."""
    for pat in patterns or []:
        try:
            m = re.search(pat, text, flags)
        except re.error:
            continue
        if m:
            return m
    return None


def plan_stages(text: str, cfg: dict) -> list[tuple[str, list[tuple[int, str]]]]:
    """[(stage heading, its lines)] in the note's order: the headings that match one of config
    autopilot_plans_stage_patterns, each with section_lines() under it."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^#+\s+(.*?)\s*#*\s*$", line)
        if m and _matches(m.group(1), cfg.get("autopilot_plans_stage_patterns")):
            out.append((m.group(1), section_lines(text, m.group(1))))
    return out


def split_progress(item: str, cfg: dict) -> tuple[str, str]:
    """(the item, its dated progress note) split where one of autopilot_plans_context_patterns
    first matches; (item, "") when none does."""
    m = _matches(item, cfg.get("autopilot_plans_context_patterns"))
    if not m or m.start() == 0:
        return item.strip(), ""
    return item[: m.start()].strip(), item[m.start():].strip()


def from_plans(vault: Path | None, cfg: dict) -> list[Candidate]:
    """The unticked items of each plan in config autopilot_plans: round-robin over its stages
    (every stage's first open item, then every stage's second, ...), each with its note, line
    and repo. Read only."""
    if vault is None:
        return []
    empty = cfg["autopilot_empty_bullets"]
    out = []
    for spec in cfg.get("autopilot_plans") or []:
        note, repo = str(spec.get("note") or ""), str(spec.get("repo") or "")
        if not note:
            continue
        about = ""
        if repo:
            r = _repos().named(repo, cfg)
            about = r.about if r else ""
        per_stage = []
        for stage, body in plan_stages(_read(vault / note), cfg):
            items = []
            for n, line in body:
                m = _matches(line, cfg.get("autopilot_plans_item_patterns"))
                s = (m.groupdict().get("text") or "").strip() if m else ""
                if not s or s.strip(" .`").lower() in empty or is_done(s, cfg):
                    continue
                item, progress = split_progress(s, cfg)
                ctx = str(cfg.get("autopilot_plans_context") or "").format(
                    stage=stage, progress=progress or "-", repo=repo or "-", about=about or "-")
                items.append(Candidate("plans", note, item, context=ctx, line=n, repo=repo))
            per_stage.append(items)
        for rank in range(max((len(x) for x in per_stage), default=0)):
            out += [items[rank] for items in per_stage if rank < len(items)]
    return out


def _repos():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from orchestra import repos
    return repos


def recent_reports(review: Path, cfg: dict, at: dt.datetime) -> list[Path]:
    cutoff = (at.date() - dt.timedelta(days=int(cfg["autopilot_report_days"]))).isoformat()
    archive = review / "archive"
    days = [d for d in archive.glob("*") if d.is_dir() and d.name >= cutoff] if archive.is_dir() else []
    out = [p for d in sorted(days) for p in sorted(d.glob("*.report.md"))]
    parked = review / "parked"
    out += sorted(parked.glob("*.report.md")) if parked.is_dir() else []
    return out


def from_reports(review: Path, cfg: dict, at: dt.datetime) -> list[Candidate]:
    out = []
    bug_results = [r.upper() for r in cfg["autopilot_bugfix_results"]]
    for p in recent_reports(review, cfg, at):
        sec = report_sections(_read(p))
        slug = p.name[: -len(".report.md")]
        for source, name in (("not_done", "NOT DONE"), ("odd", "ODD")):
            for s in bullets(sec.get(name, ""), cfg):
                out.append(Candidate(source, slug, s, context=f"report {slug}: RESULT {sec['RESULT'] or '?'}",
                                     bugfix=source == "not_done" and sec["RESULT"] in bug_results))
    return out


def from_parked(review: Path, state: dict, cfg: dict) -> list[Candidate]:
    parked = review / "parked"
    out = []
    bug_results = [r.upper() for r in cfg["autopilot_bugfix_results"]]
    for why in sorted(parked.glob("*.why.txt")) if parked.is_dir() else []:
        slug = why.name[: -len(".why.txt")]
        first = (_read(why).splitlines() or [""])[0]
        reason = first.split(" ", 1)[-1].strip() if " " in first else first.strip()
        if any(re.search(p, reason, re.I) for p in cfg["autopilot_parked_skip_patterns"]):
            continue
        title = next((l[2:].strip() for l in _read(parked / f"{slug}.md").splitlines() if l.startswith("# ")), slug)
        last = str(((state.get("tasks") or {}).get(slug) or {}).get("last_result") or "").upper()
        # A session PASS that was parked after it failed the runner's gate, review or merge is a bug fix.
        bug = last in bug_results or last == "PASS"
        out.append(Candidate("parked", slug, f"{title}: {reason}", context=f"parked task {slug}, last result {last or '?'}",
                             bugfix=bug))
    return out


def from_waiting(vault: Path | None, cfg: dict) -> list[Candidate]:
    if vault is None:
        return []
    text = _read(vault / cfg["autopilot_hot_note"])
    body, inside = [], False
    opener, closer = cfg["autopilot_waiting_skip_open"], cfg["autopilot_waiting_skip_close"]
    for n, line in section_lines(text, cfg["autopilot_waiting_heading"]):
        # Orchestra's own generated block: the runner's items, not new work
        inside = inside or opener in line
        if not inside:
            body.append((n, line))
        if closer in line:
            inside = False
    note = cfg["autopilot_hot_note"]
    return [Candidate("waiting", note, s, line=n) for n, s in bullets_at(body, cfg)]


MAINTENANCE = "maintenance"  # the source name and its state.json key (runner.py _merge_into keeps it)


def maintenance_repo_label(name: str, cfg: dict, repo: Path | None) -> str:
    """The repo a maintenance job runs in, as its title names it: the config repos name, else this repo's."""
    return name or str(cfg.get("autopilot_home_repo_name") or (Path(repo).name if repo else ""))


def from_maintenance(review: Path, state: dict, cfg: dict, at: dt.datetime, repo: Path | None = None,
                     busy=()) -> list[Candidate]:
    """At most one candidate per job in config autopilot_maintenance_jobs, per repo in
    autopilot_maintenance_repos, per day: not a job already offered today (state.json maintenance),
    nor one whose last task is still queued or running (`busy` slugs, <review>/queue), nor one with
    autopilot_maintenance_park_limit of its tasks parked. Each carries its reading: the job text is
    config's, repo-only by definition (task 2026-12-21T0241)."""
    review = Path(review)
    day = at.date().isoformat()
    seen = state.get(MAINTENANCE) or {}
    limit = int(cfg.get("autopilot_maintenance_park_limit") or 0)
    busy = set(busy)
    out = []
    for name in cfg.get("autopilot_maintenance_repos") or [""]:
        label = maintenance_repo_label(name, cfg, repo)
        for job in cfg.get("autopilot_maintenance_jobs") or []:
            key = str(job.get("key") or "")
            if not key:
                continue
            mine = seen.get(f"{name}/{key}") or {}
            slugs = [str(s) for s in mine.get("slugs") or []]
            if mine.get("day") == day:
                continue
            if slugs and (slugs[-1] in busy or (review / "queue" / f"{slugs[-1]}.md").exists()):
                continue
            if limit and sum((review / "parked" / f"{s}.md").exists() for s in slugs) >= limit:
                continue
            title = cfg["autopilot_maintenance_title"].format(day=day, repo=label, title=job.get("title") or key)
            rules = str(cfg.get("autopilot_maintenance_rules") or "").format(files=job.get("files") or "-")
            text = " ".join(f"{job.get('spec') or ''} {rules}".split())
            reading = {"actionable": True, "repo_only": True, "bugfix": False, "title": title, "files": [],
                       "why": f"config autopilot_maintenance_jobs {key}", "maintenance_job": f"{name}/{key}"}
            out.append(Candidate(MAINTENANCE, f"autopilot_maintenance_jobs {key}", text,
                                 context=f"may touch {job.get('files') or '-'} in {label}", repo=name,
                                 ident=f"{MAINTENANCE}|{name}|{key}|{day}", weight=str(job.get("weight") or ""),
                                 reading=reading))
    return out


def maintenance_mark(state: dict, job: str, slug: str, at: dt.datetime, cfg: dict) -> None:
    """Record that a maintenance job was offered today as task `slug` (state.json maintenance)."""
    entry = state.setdefault(MAINTENANCE, {}).setdefault(job, {})
    keep = max(1, int(cfg.get("autopilot_maintenance_keep") or 1))
    entry["day"] = at.date().isoformat()
    entry["slugs"] = ([str(s) for s in entry.get("slugs") or []] + [slug])[-keep:]


def candidates(*, cfg, review, vault, state, at, only=None, repo: Path | None = None,
               reasons: dict | None = None, busy=()) -> list[Candidate]:
    """Every candidate from the sources switched on in config autopilot_sources, in that order,
    less those in autopilot_sources_off, and less "waiting" unless autopilot_waiting_source. The
    sources the ideas home collects (home_collects) are left out: their ideas reach the planner
    through the Inbox. `only`: read just these sources (what the home collects).
    `repo`: this repo's folder, for the repo-doc sources (None = this repo's docs are not read).
    `reasons` (if given) gets source -> why it gave nothing, for each source that gave nothing.
    `busy`: the queued and running task slugs (the maintenance source skips a job still in flight)."""
    from atrium import autopilot_review as review_src
    want = wanted(cfg)
    off = [s for s in cfg["autopilot_sources"] if s not in want]
    collected: set = set()
    if only is not None:
        want = [s for s in want if s in only]
    else:
        collected = set(home_collects(cfg, vault))
        want = [s for s in want if s not in collected]
    found = str((cfg.get("autopilot_ideas_home") or {}).get("found_source") or "found")
    out, reports_read = [], False
    for src in want:
        before = len(out)
        if src == "followups":
            out += review_src.from_followups(review, cfg, at)
        elif src in (cfg.get("autopilot_repo_docs") or {}):
            out += review_src.from_repo_docs(cfg, repo, src)
        elif src == "inbox":
            out += from_inbox(vault, cfg)
        elif src in ("not_done", "odd") and not reports_read:
            reports_read = True
            out += from_reports(review, cfg, at)  # one read gives both; the filter below keeps the wanted
        elif src == "parked":
            out += from_parked(review, state, cfg)
        elif src == "plans":
            out += from_plans(vault, cfg)
        elif src == MAINTENANCE:
            out += from_maintenance(review, state, cfg, at, repo, busy)
        elif src == "waiting":
            out += from_waiting(vault, cfg)
        elif src == "sessions":
            from atrium import autopilot_sessions
            out += autopilot_sessions.from_sessions(vault, review, cfg, at)
        elif src == "vault_ideas":
            from atrium import autopilot_ideas
            out += autopilot_ideas.from_vault_ideas(vault, cfg)
        elif src in (cfg.get("autopilot_vault_lists") or {}):
            out += from_vault_list(vault, cfg, src)
        elif src == "goals":  # writes its ideas into the Inbox (atrium/autopilot_goals.py, refill)
            if reasons is not None:
                reasons[src] = "writes to the Inbox when it runs low (autopilot_goals)"
            continue
        if reasons is not None and len(out) == before and src not in ("not_done", "odd"):
            needs_vault = src in ("inbox", "plans", "waiting", "sessions", "vault_ideas") or                 src in (cfg.get("autopilot_vault_lists") or {})
            reasons[src] = "no vault folder" if needs_vault and vault is None else "no open item"
    if reasons is not None:
        for src in ("not_done", "odd"):
            if src in want and not any(c.source == src for c in out):
                reasons[src] = "no open item"
        for src in off:
            reasons[src] = "off in config"
        for src in collected:
            reasons[src] = "collected into the Inbox (autopilot_ideas_home)"
    return [c for c in out if c.source in want or (c.source == found and "inbox" in want)]


def archived_same_title(title: str, review: Path, cfg: dict, at: dt.datetime) -> list[Path]:
    """Archived tasks (drafts too: any Queue) with this title, from the last
    autopilot_dedupe_days before `at`. A folder of <review>/archive is dated by the first
    YYYY-MM-DD in its name (2026-11-15, closed-2026-11-12), else by its files' modified time."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from orchestra.new_task import first_title, norm
    archive = Path(review) / "archive"
    if not archive.is_dir() or not norm(title):
        return []
    cutoff = at - dt.timedelta(days=int(cfg["autopilot_dedupe_days"]))
    out = []
    for d in sorted(archive.iterdir()):
        if not d.is_dir():
            continue
        m = re.search(r"\d{4}-\d{2}-\d{2}", d.name)
        try:
            day = dt.datetime.fromisoformat(m.group(0)) if m else None
        except ValueError:
            day = None
        if day is not None and day.date() < cutoff.date():
            continue
        for p in sorted(d.glob("*.md")):
            if p.name.endswith(".report.md") or norm(first_title(p)) != norm(title):
                continue
            if day is None:
                try:
                    if dt.datetime.fromtimestamp(p.stat().st_mtime) < cutoff:
                        continue
                except OSError:
                    continue
            out.append(p)
    return out


# ---------------------------------------------------------------- deciding

def fallback_classify(c: Candidate, cfg: dict) -> dict:
    """No model answer: the config rule. Never repo-only, so whatever it keeps is a draft."""
    return {"actionable": c.source in cfg["autopilot_fallback_actionable"], "repo_only": False,
            "bugfix": c.bugfix, "title": "", "files": [], "why": "fallback rule (no model answer)",
            "fallback": True}


def classify_prompt(c: Candidate, cfg: dict) -> str:
    """The question about one candidate (config autopilot_classify_prompt, or the one for its
    source), for the local model and the Claude planner alike."""
    by = cfg.get("autopilot_classify_prompt_by_source") or {}
    alias = (cfg.get("autopilot_classify_prompt_alias") or {}).get(c.source)
    template = by.get(c.source) or (by.get(alias) if alias else None) or cfg["autopilot_classify_prompt"]
    target = _repos().named(c.repo, cfg) if c.repo else None
    return template.format(source=cfg["autopilot_source_names"].get(c.source, c.source), origin=c.origin,
                           text=c.text, context=c.context or "-", repo=c.repo or "-",
                           about=(target.about if target else "") or "-",
                           kinds=", ".join(cfg.get("autopilot_outside_kinds") or []))


def check_shape(out, example: dict) -> None:
    """ValueError unless `out` has every key of the example with a value of the same type."""
    if not isinstance(out, dict):
        raise ValueError("reply is not a JSON object")
    for k, v in example.items():
        if not isinstance(out.get(k), type(v)):
            raise ValueError(f"model reply: {k} is not a {type(v).__name__}")


def model_classify(c: Candidate, cfg: dict) -> dict:
    """The local model's reading of one candidate, as JSON constrained to the config example's
    shape. Raises on any failure; the caller falls back."""
    import urllib.request  # noqa: F401  (local_llm's transport; tests patch urlopen)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import ollama_output
    example = cfg["autopilot_classify_example"]
    prompt = classify_prompt(c, cfg)
    import model_routing
    model = model_routing.model_for(cfg.get("autopilot_routing_job"), cfg["autopilot_model"])
    body = {"model": model, "stream": False, "format": ollama_output.schema_from_example(example),
            "messages": [{"role": "user", "content": prompt}], "options": cfg["autopilot_model_options"]}
    # local_llm: the GPU lease, the model's one num_ctx (these options name none: without it Ollama
    # reloads the model at its 4096 default), a reply cap, the wedge check.
    import local_llm
    base, _, rest = cfg["autopilot_model_url"].partition("/api/")
    data = local_llm.http(base, "/api/" + rest, body, job=cfg.get("autopilot_routing_job"),
                          timeout=float(cfg["autopilot_model_timeout_s"]))
    out = json.loads((data.get("message") or {}).get("content") or "")
    check_shape(out, example)
    out["why"] = "model"
    return out


def gpu_busy(repo: Path, cfg: dict) -> str | None:
    """Why the GPU is busy now, or None: the consult's own test (orchestra/consult.py gpu_busy:
    the gpu.lease held by another job, or nvidia-smi at least consult_gpu_busy_pct busy)."""
    orch = str(ROOT / "orchestra")
    if orch not in sys.path:
        sys.path.insert(0, orch)
    try:
        import consult
        rule = {**consult.rules(), **{k: cfg[k] for k in consult.RULE_KEYS if k in cfg}}
        return consult.gpu_busy(Path(repo), rule, consult.load())
    except Exception:  # noqa: BLE001 -- no consult data: the model call's own lease still applies
        return None


_MODEL_DOWN: dict = {}  # until when the local model counts as unreachable (this process)
_CLAUDE_CALLS: dict = {}  # Claude planner classify calls left in this refill (refill() sets it)


def claude_or_fallback(c: Candidate, cfg: dict, log, why: str, claude_ok: bool) -> dict:
    """The local model gave no answer (`why`): ask the configured Claude planner instead
    (config autopilot_claude_fallback, task 2026-12-16T0001: a busy GPU held every live-list line
    while Claude sat at 95%), if its lane has allowance; else, or if it fails too, the fallback rule."""
    left = _CLAUDE_CALLS.get("left", 0)
    if claude_ok and cfg.get("autopilot_claude_fallback") and left <= 0:
        why += "; Claude planner calls used up for this refill (autopilot_claude_max_per_refill)"
    elif claude_ok and cfg.get("autopilot_claude_fallback"):
        _CLAUDE_CALLS["left"] = left - 1
        try:
            from atrium import autopilot_review
            out = dict(autopilot_review.claude_classify(c, cfg))
            out["why"] = f"claude planner ({why})"
            out["planner"] = "claude"  # grill_one asks the same planner for the spec
            out.setdefault("files", [])
            out.setdefault("title", "")
            log(f"AUTOPILOT {why} for {c.key}; asked the Claude planner instead")
            return out
        except Exception as e:  # noqa: BLE001 -- no Claude answer either: the fallback rule
            log(f"AUTOPILOT Claude planner could not classify {c.key} ({type(e).__name__}: {str(e)[:120]}); fallback rule")
    out = fallback_classify(c, cfg)
    out["why"] = f"fallback rule ({why})"
    return out


def classify_one(c: Candidate, cfg: dict, classify, log, repo: Path = ROOT, claude_ok: bool = False) -> dict:
    """The candidate's reading: `classify` (tests), else the local model, else (GPU busy, model
    down or no answer) the Claude planner when `claude_ok`, else the fallback rule."""
    if classify is None and cfg["autopilot_classifier"] == "model":
        busy = gpu_busy(repo, cfg)
        if busy:  # Denisse or another job has the GPU: no local model call now
            log(f"AUTOPILOT GPU busy for {c.key} ({busy})")
            return claude_or_fallback(c, cfg, log, f"GPU busy: {busy}", claude_ok)
        classify = model_classify
    if classify is None:
        return fallback_classify(c, cfg)
    # 13 Dec 2026: with Ollama down (a stuck auto-update) every candidate was tried on every tick, 289 failed
    # calls in 40 minutes. After a connection failure the model is skipped for autopilot_model_down_minutes.
    if classify is model_classify and _MODEL_DOWN.get("until") and dt.datetime.now() < _MODEL_DOWN["until"]:
        return claude_or_fallback(c, cfg, log, "model unreachable, retry after " + _MODEL_DOWN["until"].strftime("%H:%M"),
                                  claude_ok)
    try:
        out = dict(classify(c, cfg))
    except Exception as e:  # noqa: BLE001 -- a model that can't answer is the fallback rule, logged
        unreachable = isinstance(e, (OSError, ConnectionError)) or "refused" in str(e)
        if classify is model_classify and unreachable:
            _MODEL_DOWN["until"] = dt.datetime.now() + dt.timedelta(minutes=float(cfg["autopilot_model_down_minutes"]))
            log(f"AUTOPILOT model unreachable ({type(e).__name__}: {str(e)[:120]}); not asked again until "
                f"{_MODEL_DOWN['until']:%H:%M}")
        else:
            log(f"AUTOPILOT model could not classify {c.key} ({type(e).__name__}: {str(e)[:120]}); fallback rule")
        if classify is model_classify:
            return claude_or_fallback(c, cfg, log, "model gave no answer", claude_ok)
        return fallback_classify(c, cfg)
    out.setdefault("files", [])
    out.setdefault("title", "")
    return out


def gate_runnable(gate: list[str], repo: Path) -> bool:
    """Every gate command's program exists here: a repo path (.venv\\Scripts\\python.exe) or on PATH."""
    if not gate:
        return False
    for cmd in gate:
        try:
            prog = shlex.split(cmd, posix=False)[0].strip('"')
        except (ValueError, IndexError):
            return False
        if not ((repo / prog).exists() or Path(prog).is_absolute() and Path(prog).exists() or shutil.which(prog)):
            return False
    return True


def recent_runs(state: dict, lane: str, at: dt.datetime, hours: float) -> int:
    cutoff = at - dt.timedelta(hours=hours)
    n = 0
    for ts in (state.get("tasks") or {}).values():
        for h in ts.get("history") or []:
            try:
                end = dt.datetime.fromisoformat(h.get("end", ""))
            except (TypeError, ValueError):
                continue
            if h.get("lane") == lane and end >= cutoff:
                n += 1
    return n


def choose_lane(bugfix: bool, available: dict, load: dict, cfg: dict,
                prefer: dict | None = None) -> tuple[str | None, str]:
    """(lane, why). Bug fixes to bugfix_lane if it has allowance; then a lane the allowance plan
    is spending down before its reset (`prefer`: lane -> (rank, why), lowest rank first;
    orchestra/allowance.py); otherwise the lane with allowance left and the fewest recent runs
    (config order breaks a tie)."""
    order = list(cfg["autopilot_lanes"])
    free = [l for l in order if l in available and available[l] is None]
    if not free:
        return None, "no lane has allowance left: " + "; ".join(f"{l} {w}" for l, w in available.items() if w)
    want = cfg["bugfix_lane"]
    if bugfix and want in free:
        return want, cfg["bugfix_route_note"].format(lane=want)
    spend = [l for l in free if l in (prefer or {})]
    if spend:
        lane = min(spend, key=lambda l: (prefer[l][0], order.index(l)))
        return lane, prefer[lane][1]
    lane = min(free, key=lambda l: (load.get(l, 0), order.index(l)))
    why = "fewest recent runs (" + ", ".join(f"{l} {load.get(l, 0)}" for l in free) + ")"
    if bugfix and want:
        why += f"; a bug fix, but {want} is {available.get(want) or 'not a planner lane'}"
    return lane, why


def guarded_choice(lane: str, gate: list[str], available: dict, cfg: dict) -> tuple[str | None, str | None]:
    """(lane, None) when the autopilot's task may run unattended on `lane`; else (a guarded
    autopilot lane with allowance, None) if there is one; else (None, why it stays a draft).
    The rule is orchestra/unattended.py's, which new_task.create() enforces again."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from orchestra import unattended
    source = cfg["autopilot_source"]
    refused = unattended.problem(source, lane, gate, cfg)
    if not refused:
        return lane, None
    guarded = {str(l).lower() for l in cfg.get("guarded_lanes") or []}
    for alt in cfg["autopilot_lanes"]:
        free = alt in available and available[alt] is None
        if free and alt.lower() in guarded and not unattended.problem(source, alt, gate, cfg):
            return alt, None
    return None, refused


def make_title(c: Candidate, cls: dict, cfg: dict) -> str:
    raw = " ".join(str(cls.get("title") or "").split()) or " ".join(c.text.split())
    raw = re.sub(r"[`*_\[\]]+", "", raw).strip(" .:-")
    n = int(cfg["autopilot_title_max"])
    raw = raw if len(raw) <= n else raw[: n - 1].rstrip() + "…"
    return cfg["autopilot_titles"].get(c.source, "{text}").format(text=raw)


def acts_as_chuen(cls: dict, cfg: dict) -> str | None:
    """The draft reason when the reading of a task says it would act outside a repo or the vault in
    Chuen's name (its config autopilot_outside_action_key: email, post, pay, publish, sign in,
    delete outside a repo, ...), else None. The model judges the task's actual actions against the
    rule in its prompt (config); no keyword list (AGENTS.md Rule 0; task 2026-12-16T0001: the old
    cue list made "fix the message parser" and vault-only edits into drafts). A reading with no
    such key at all (the fallback rule) is never repo-only anyway, so it stays a draft."""
    action = " ".join(str(cls.get(cfg["autopilot_outside_action_key"]) or "").split())
    kind_key = cfg.get("autopilot_outside_kind_key")
    if kind_key and kind_key in cls:
        # The kind, picked from config autopilot_outside_kinds, decides: the free text alone made
        # in-repo work ("update repo files") into drafts, 29 of 44 on 19 Dec 2026.
        # A kind off the list (not "none", not a listed kind) falls back to the free text: unsure stays safe.
        kind = str(cls.get(kind_key) or "").strip(" .`\"'").lower()
        if kind in cfg["autopilot_empty_bullets"]:
            return None
        if kind in [k.lower() for k in cfg.get("autopilot_outside_kinds") or []]:
            action = action or kind
    if not action or action.strip(" .`").lower() in cfg["autopilot_empty_bullets"]:
        return None
    return cfg["autopilot_outside_action_why"].format(action=action[:120])


def plainly_repo_code(files: set, repo: Path) -> bool:
    """At least one of the files it names exists in the repo: a code change, not an errand."""
    root = repo.resolve()
    for f in files:
        p = (repo / f).resolve()
        if p.is_file() and p.is_relative_to(root):
            return True
    return False


def make_body(c: Candidate, cfg: dict, why: str, spec: str = "") -> str:
    """The task body: the Source: line (the note and line it came from), the grilled spec when
    there is one (atrium/autopilot_spec.py render), then autopilot_body."""
    body = cfg["autopilot_body"].format(text=c.text, source=cfg["autopilot_source_names"].get(c.source, c.source),
                                        origin=c.origin, context=c.context or "-", why=why)
    if spec:
        body = f"{spec}\n\n{body}"
    if c.detail:  # a follow-up's report facts, a review idea's before/after (atrium/autopilot_review.py)
        body = f"{body}\n\n{c.detail}"
    src = cfg.get("autopilot_source_line")
    return f"{src.format(source=cfg['autopilot_source'], where=c.where)}\n\n{body}" if src else body


def grill_one(c: Candidate, cls: dict, cfg: dict, grill, classify, gate: list[str], vault: Path | None,
              repo: Path, log) -> tuple[dict | None, str]:
    """(spec, "") from the planner, or (None, why there is none). The planner runs only when config
    autopilot_spec "on" and either `grill` is given (the planner's ask, tests) or the classifier is
    the local model: the spec comes from whichever planner answered the classify question (the
    local model, or the Claude planner when the GPU was busy); (None, "") when it does not run at all."""
    sc = cfg.get("autopilot_spec") or {}
    if not sc.get("on"):
        return None, ""
    if grill is None:
        if classify is not None or cfg["autopilot_classifier"] != "model":
            return None, ""
        if cls.get("fallback"):  # the model did not answer the classifier (busy, down): no planner either
            return None, sc["words"]["no_planner"].format(why=cls.get("why", "?"))
        if cls.get("planner") == "claude":  # the local model could not answer: the Claude planner writes the spec too
            from atrium import autopilot_review
            grill = autopilot_review.claude_spec_ask
    from atrium import autopilot_spec
    try:
        return autopilot_spec.grill(c, cls, cfg, vault=vault, repo=repo, gate=gate, ask=grill), ""
    except Exception as e:  # noqa: BLE001 -- no spec: the task is a draft, logged
        why = f"{type(e).__name__}: {str(e)[:120]}"
        log(f"AUTOPILOT planner could not write a spec for {c.key} ({why})")
        return None, sc["words"]["no_planner"].format(why=why)


def spec_setting(cfg: dict, key: str):
    """autopilot_spec[key], else atrium/autopilot_spec_defaults.json's (why it is there: its _note).
    runner.validated fills top-level keys only, so a nested key config.json lacks has no other default."""
    sc = cfg.get("autopilot_spec") or {}
    if key in sc:
        return sc[key]
    return json.loads((Path(__file__).with_name("autopilot_spec_defaults.json")).read_text(encoding="utf-8"))[key]


def load_planner_retries(review: Path) -> dict:
    """Source-Key -> {"n": failed planner attempts, "why", "at"} (PLANNER_RETRIES under .review/)."""
    try:
        data = json.loads((Path(review) / PLANNER_RETRIES).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_planner_retries(review: Path, data: dict) -> None:
    review = Path(review)
    review.mkdir(parents=True, exist_ok=True)
    tmp = review / (PLANNER_RETRIES + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, review / PLANNER_RETRIES)


def planner_failed(review: Path, key: str, why: str, at: dt.datetime) -> int:
    """Count one more failed planner attempt for this Source-Key; returns the count so far."""
    data = load_planner_retries(review)
    entry = data.get(key) if isinstance(data.get(key), dict) else {}
    n = int(entry.get("n", 0)) + 1
    data[key] = {"n": n, "why": why, "at": at.isoformat()}
    _save_planner_retries(review, data)
    return n


def planner_settled(review: Path, key: str) -> None:
    """The planner answered, or its last try filed a draft: the count starts again from nothing."""
    data = load_planner_retries(review)
    if data.pop(key, None) is not None:
        _save_planner_retries(review, data)


def task_headers(c: Candidate, cfg: dict) -> dict:
    """The extra header lines a candidate's task carries: its repo (config repo_header) and, for a
    plan item, the note, line and item (config plan_item_header), which the runner names in the
    vault note when the task merges, for the next tidy to tick. {} for any other candidate."""
    out = {}
    if c.repo and cfg.get("repo_header"):
        out[str(cfg["repo_header"])] = c.repo
    if c.source == "plans" and cfg.get("plan_item_header"):
        out[str(cfg["plan_item_header"])] = f"{c.where}: {c.text}"
    if cfg.get("autopilot_key_header"):  # read back by autopilot_review.known_keys(): never written twice
        out[str(cfg["autopilot_key_header"])] = c.key
    return out


def slug_of(title: str) -> str:
    """The part of a task file name the title gives (orchestra/new_task.py create())."""
    return re.sub(r"[^a-z0-9]+", "-", str(title).lower()).strip("-")[:50]


STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{4}-")


def same_slug(title: str, review: Path, cfg: dict, at: dt.datetime, running=()) -> str | None:
    """The slug of a task with this title's slug that is queued, running, parked, or archived in
    the last autopilot_dedupe_days (the time stamp and any -2 suffix aside), else None."""
    want = slug_of(title)
    if not want:
        return None
    review = Path(review)
    cutoff = (at.date() - dt.timedelta(days=int(cfg["autopilot_dedupe_days"]))).isoformat()
    places = [review / "queue", review / "parked"]
    archive = review / "archive"
    if archive.is_dir():
        for d in archive.iterdir():
            m = re.search(r"\d{4}-\d{2}-\d{2}", d.name)
            if d.is_dir() and (m is None or m.group(0) >= cutoff):
                places.append(d)
    stems = list(running)
    for d in places:
        stems += [p.stem for p in d.glob("*.md") if not p.name.endswith(".report.md")] if d.is_dir() else []
    for stem in stems:
        rest = STAMP.sub("", stem)
        if rest == want or re.fullmatch(re.escape(want) + r"-\d+", rest):
            return stem
    return None


# ---------------------------------------------------------------- ledger

def load_ledger(review: Path) -> dict:
    try:
        data = json.loads((review / LEDGER).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"entries": [], "last_skip": ""}


def save_ledger(review: Path, ledger: dict, at: dt.datetime, keep_days: int) -> None:
    cutoff = (at - dt.timedelta(days=keep_days)).isoformat()
    ledger["entries"] = [e for e in ledger["entries"] if str(e.get("at", "")) >= cutoff]
    review.mkdir(parents=True, exist_ok=True)
    tmp = review / (LEDGER + ".tmp")
    tmp.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    os.replace(tmp, review / LEDGER)


def _since(entries: list, at: dt.datetime, delta: dt.timedelta, status: str, auto: bool | None = None) -> int:
    """Entries with this status since `delta` ago; auto True/False counts only auto tasks / only drafts."""
    cutoff = (at - delta).isoformat()
    return sum(1 for e in entries if e.get("status") == status and str(e.get("at", "")) >= cutoff
               and (auto is None or bool(e.get("auto")) == auto))


def move_inbox_lines(ledger: dict, cfg: dict, vault: Path | None, review: Path, lock, log) -> None:
    """Move the Inbox lines that became tasks (ledger idea_moves: [line text, task slug]) under
    config autopilot_ideas_home turned_heading. Kept in the ledger and tried again next refill when
    the note changed under the write or the vault lock was held; dropped when the home is off."""
    pending = ledger.get("idea_moves") or []
    if not pending:
        return
    if not (cfg.get("autopilot_ideas_home") or {}).get("on") or vault is None:
        ledger.pop("idea_moves", None)
        return
    from atrium import autopilot_ideas
    try:
        done = autopilot_ideas.move_picked(vault, [tuple(p) for p in pending], cfg, lock=lock, review=review)
    except Exception as e:  # noqa: BLE001 -- the Inbox must never stop the planner
        log(f"AUTOPILOT Inbox lines not moved yet ({type(e).__name__}: {str(e)[:160]}); next refill")
        return
    if done:
        log(f"AUTOPILOT moved {len(pending)} Inbox line(s) to {cfg['autopilot_ideas_home']['turned_heading']}: "
            + ", ".join(slug for _raw, slug in pending))
        ledger.pop("idea_moves", None)
    else:
        log(f"AUTOPILOT Inbox lines not moved yet: {cfg['autopilot_inbox_note']} changed while read; next refill")


# ---------------------------------------------------------------- the planner

def _skip(ledger: dict, review: Path, cfg: dict, at: dt.datetime, log, why: str) -> list:
    """Log why a refill made nothing, once when the reason changes (not once per tick); returns []."""
    if ledger.get("last_skip") != why:
        log(f"AUTOPILOT skip: {why}")
        ledger["last_skip"] = why
        save_ledger(review, ledger, at, int(cfg["autopilot_dedupe_days"]))
    return []


def _collect_ideas(cfg: dict, review: Path, vault: Path | None, state: dict, at: dt.datetime,
                   ledger: dict, lock, log) -> None:
    """Config home_collects: every idea found goes to the Inbox once; the planner then reads it from there."""
    collect = home_collects(cfg, vault)
    if not collect:
        return
    from atrium import autopilot_ideas
    try:
        found = candidates(cfg=cfg, review=review, vault=vault, state=state, at=at, only=collect)
        added = autopilot_ideas.append_ideas(vault, found, cfg, ledger, at, lock=lock, review=review, log=log)
    except Exception as e:  # noqa: BLE001 -- the Inbox must never stop the planner
        added = []
        log(f"AUTOPILOT ideas could not be collected: {type(e).__name__}: {str(e)[:160]}")
    if added:
        log(f"AUTOPILOT {len(added)} idea(s) appended to {cfg['autopilot_inbox_note']} "
            f"{cfg['autopilot_inbox_heading']} from {', '.join(collect)}")
        save_ledger(review, ledger, at, int(cfg["autopilot_dedupe_days"]))


def _task_room(cfg: dict, entries: list, at: dt.datetime) -> tuple[int, int, str]:
    """(auto-task room, draft room, why both are used up or ""): the hour/day/per-refill caps."""
    # 12 Dec 2026: drafts cost nothing until Chuen approves them, so with autopilot_cap_counts_drafts false
    # they don't use up the auto-task caps (8 drafts from status lines had filled the day and stopped the
    # planner); they have their own daily cap instead, so hot.md can't fill with them either.
    only_auto = None if cfg["autopilot_cap_counts_drafts"] else True
    hour = int(cfg["autopilot_max_per_hour"]) - _since(entries, at, dt.timedelta(hours=1), "created", only_auto)
    day = int(cfg["autopilot_max_per_day"]) - _since(entries, at, dt.timedelta(days=1), "created", only_auto)
    room = min(hour, day, int(cfg["autopilot_max_per_refill"]))
    draft_room = (int(cfg["autopilot_max_drafts_per_day"]) - _since(entries, at, dt.timedelta(days=1), "created", False)
                  if only_auto else room)
    why = ""
    if room <= 0 and draft_room <= 0:
        why = (f"cap reached ({'hour' if hour <= 0 else 'day' if day <= 0 else 'per refill'}: "
               f"{cfg['autopilot_max_per_hour']}/hour, {cfg['autopilot_max_per_day']}/day)")
    return room, draft_room, why


def _read_sources(cfg: dict, review: Path, repo: Path, vault: Path | None, state: dict, at: dt.datetime,
                  entries: list, busy=()) -> dict:
    """The sources' candidates minus what is decided or already written: decided, known, held, held_before,
    cands, reasons (source -> why it gave nothing)."""
    from atrium import autopilot_review as rv
    window = dt.timedelta(days=int(cfg["autopilot_dedupe_days"]))
    decided = {e["key"]: e for e in entries if e.get("status") in FINAL
               and str(e.get("at", "")) >= (at - window).isoformat()}
    known = rv.known_keys(review, cfg)  # ideas already written, in any folder, whatever became of them
    held = {e["key"]: e for e in entries if e.get("status") == "held"}
    reasons: dict = {}
    every = candidates(cfg=cfg, review=review, vault=vault, state=state, at=at, repo=repo, reasons=reasons,
                       busy=busy)
    cands = [c for c in every if c.key not in decided and c.key not in known]
    for src in dict.fromkeys(c.source for c in every):
        if not any(c.source == src for c in cands):
            reasons[src] = "every item already written or decided"
    return {"decided": decided, "known": known, "held": held, "reasons": reasons, "cands": cands,
            "held_before": {k: e.get("why") for k, e in held.items()}}


def _creator(create):
    """(create, same_title): new_task's pair, or the injected create and its same_title (default none)."""
    if create is None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from orchestra import new_task
        return new_task.create, new_task.same_title
    return create, getattr(create, "same_title", lambda _t, _r: [])


class _Run:
    """One refill's working state and its per-candidate steps. Built by refill(); its attributes are the
    refill's inputs (cfg, review, repo, vault, available, busy, log, classify, files_of, grill, prefer,
    at, ledger, entries, create, same_title, claude_ok, room, draft_room, held, held_before, rereadable:
    the keys the sources gave, which come back next refill) plus what it
    makes: made, made_slugs, made_from, made_n, taken, load, outcome."""

    def __init__(self, **kw):
        vars(self).update(kw)
        self.load = {l: recent_runs(self.state, l, self.at, float(self.cfg["autopilot_balance_hours"]))
                     for l in self.cfg["autopilot_lanes"]}
        self.home_gate = list(self.cfg["autopilot_gate"])
        self.home_can = gate_runnable(self.home_gate, self.repo)
        self.taken: dict = {k: set(v) for k, v in self.busy.items()}
        self.made, self.made_slugs, self.made_from = [], [], []
        self.outcome: dict = {}  # source -> {status: count}, for the reason lines
        self.made_n = {"auto": 0, "draft": 0}

    def where(self, c: Candidate):
        """(repo path, gate, gate runnable here, why not) for the repo the candidate's work is in."""
        if not c.repo:
            return self.repo, self.home_gate, self.home_can, None
        r = _repos().named(c.repo, self.cfg)
        if r is None:
            return None, [], False, f"repo {c.repo!r} is not in config repos"
        g = r.gate_commands(str(self.cfg.get("repo_python_placeholder") or "{python}"))
        return r.path, g, gate_runnable(g, r.path), None

    def gate_of(self, name: str) -> list:
        return self.where(Candidate("", "", "", repo=name))[1]

    def note(self, c: Candidate, status: str, why: str, **extra) -> None:
        self.entries[:] = [e for e in self.entries if not (e.get("key") == c.key and e.get("status") == "held")]
        self.entries.append({"at": self.at.isoformat(), "key": c.key, "status": status, "source": c.source,
                             "origin": c.origin, "text": c.text[:200], "why": why, **extra})
        counts = self.outcome.setdefault(c.source, {})
        counts[status] = counts.get(status, 0) + 1

    def hold(self, c: Candidate, title: str, why: str, cls: dict) -> None:
        """Hold the candidate; log it once, when the reason is new."""
        if self.held_before.get(c.key) != why:
            self.log(f"AUTOPILOT held {title!r}: {why}")
        self.note(c, "held", why, cls=cls)

    def full(self) -> bool:
        return (len(self.made) >= int(self.cfg["autopilot_max_per_refill"])
                or (self.made_n["auto"] >= self.room and self.made_n["draft"] >= self.draft_room))

    def process(self, cands: list) -> None:
        for c in cands:
            if self.full() or self.one(c):
                break

    def reading(self, c: Candidate):
        """The model's reading of the candidate, or None when it was held or dropped (noted)."""
        # A held candidate keeps its reading: the model is asked once, not every tick.
        cached = c.reading or (self.held.get(c.key) or {}).get("cls")
        cls = dict(cached) if isinstance(cached, dict) else classify_one(
            c, self.cfg, self.classify, self.log, self.repo, self.claude_ok)
        if cls.get("fallback") and c.source in (self.cfg.get("autopilot_fallback_hold") or []):
            # No model answer for a live vault list: ask again next refill rather than decide on a guess.
            why = "held: no model answer yet"
            if self.held_before.get(c.key) != why:
                self.log(f"AUTOPILOT held {c.source} {c.where}: no model answer; asked again next refill")
            self.note(c, "held", why)
            return None
        if not cls.get("actionable"):
            self.note(c, "dropped", f"not actionable ({cls.get('why', '?')})")
            self.log(f"AUTOPILOT dropped {c.source} {c.key}: not actionable ({cls.get('why', '?')}): {c.text[:100]}")
            return None
        return cls

    def files(self, c: Candidate, cls: dict) -> set:
        files = {str(f).replace("\\", "/") for f in cls.get("files") or [] if str(f).strip()}
        try:
            files |= set(self.files_of(f"{c.text}\n{c.context}"))
        except Exception:  # noqa: BLE001
            pass
        return files

    def queue_as(self, c: Candidate, cls: dict, lane: str, lane_why: str, gate: list, files: set, c_repo, can_gate):
        """(auto, why_queue, lane, lane_why): unattended task or draft, and the lane it goes to."""
        cfg = self.cfg
        auto = bool(cls.get("repo_only")) and can_gate
        why_queue = ("auto: repo-only, gate runnable" if auto else
                     "draft: " + ("gate not runnable here" if cls.get("repo_only") else
                                  "not shown to be repo-only (may send, spend, delete, sign in or act outside the repo)"))
        # Whatever else the reading says: a task that would act as Chuen outside a repo or the vault
        # waits for him (13 Nov 2026). The model names that action (config autopilot_outside_action_key).
        cue = acts_as_chuen(cls, cfg)
        flag = str((cfg.get("autopilot_goals") or {}).get("draft_flag") or "")
        if not cue and flag and flag in f"{c.raw} {c.text}":  # the goals planner said it sends, spends or publishes
            cue = str(cfg["autopilot_goals"].get("draft_why") or flag)
        if cue:
            auto, why_queue = False, (cue if auto else f"{why_queue}; {cue}")
        elif auto and c.source in (cfg.get("autopilot_chuen_sources") or []) and not plainly_repo_code(files, c_repo):
            auto = False
            why_queue = cfg["autopilot_chuen_source_why"].format(
                source=cfg["autopilot_source_names"].get(c.source, c.source))
        if auto:  # unattended only on a guarded lane with a gate of a known shape (audit 10 Nov, O5)
            safe, refused = guarded_choice(lane, gate, self.available, cfg)
            if safe is None:
                auto, why_queue = False, f"draft: {refused}"
            elif safe != lane:
                lane_why += f"; guarded lane {safe}, not {lane} (not guarded)"
                lane = safe
        return auto, why_queue, lane, lane_why

    def spec_for(self, c: Candidate, cls: dict, gate: list, c_repo, title: str, auto: bool, why_queue: str):
        """(title, auto, why_queue, spec_text, spec_state), or None when the question is already asked."""
        cfg = self.cfg
        if c.reading is not None:  # the job's spec is config's own text: nothing for the planner to grill
            return title, auto, why_queue, "", ""
        spec, no_spec = grill_one(c, cls, cfg, self.grill, self.classify, gate, self.vault, c_repo, self.log)
        spec_text, spec_state = "", ""
        if no_spec and self.retry_planner(c, cls, no_spec):
            return None
        if no_spec:  # the planner should have run and did not: never unattended without a spec
            auto, why_queue, spec_state = False, f"draft: {no_spec}" if auto else f"{why_queue}; {no_spec}", "none"
        elif spec is not None:
            from atrium import autopilot_spec
            spec_text, spec_state = autopilot_spec.render(spec, cfg), "grilled"
            if spec["waiting"]:  # mostly guessed: one question for Chuen, not a task to build
                title = autopilot_spec.waiting_title(spec, cfg)
                twin = same_slug(title, self.review, cfg, self.at, running=list(self.busy) + self.made_slugs)
                if twin:
                    self.note(c, "exists", f"question already asked ({twin})")
                    self.log(f"AUTOPILOT not re-asked {title!r}: {twin}")
                    return None
                auto, spec_state = False, "waiting"
                why_queue = cfg["autopilot_spec"]["words"]["waiting_why"].format(
                    guesses=spec["guesses"], decisions=len(spec["decisions"]))
        if spec is not None:
            planner_settled(self.review, c.key)
        return title, auto, why_queue, spec_text, spec_state

    def retry_planner(self, c: Candidate, cls: dict, no_spec: str) -> bool:
        """True = held for the next refill instead of filed. A planner that timed out, errored or gave
        broken JSON is not a question for Chuen, yet as a draft nothing ever re-plans it (21 Dec 2026: 40
        of 79 drafts were such, with the queue unrunnable). Only for a candidate the sources give again
        next refill (an improvement-review idea is not re-read, so held it would be lost), and only
        until config autopilot_spec max_planner_retries attempts; the last one files the draft."""
        if c.key not in self.rereadable:
            return False
        tries = planner_failed(self.review, c.key, no_spec, self.at)
        limit = int(spec_setting(self.cfg, "max_planner_retries"))
        if tries >= limit:
            planner_settled(self.review, c.key)
            self.log(f"AUTOPILOT planner failed {tries} of {limit} times for {c.key}; a draft")
            return False
        why = f"held: {no_spec}; planner try {tries} of {limit}, again next refill"
        self.log(f"AUTOPILOT {why} ({c.source} {c.where})")
        # A fallback reading (no model answer) is not kept: the next refill asks the classifier again,
        # else grill_one would see the fallback and never run the planner.
        self.note(c, "held", why, **({} if cls.get("fallback") else {"cls": cls}))
        return True

    def write(self, c: Candidate, cls: dict, title: str, lane: str, lane_why: str, gate: list, files: set,
              auto: bool, why_queue: str, spec_text: str, spec_state: str) -> None:
        """Create the task file and record it: made, load, taken, the ledger entry, the log line, the Inbox move."""
        cfg = self.cfg
        bug = bool(cls.get("bugfix")) or c.bugfix
        kind = cfg["bugfix_kinds"][0] if bug and cfg["bugfix_kinds"] else "work"
        extra = task_headers(c, cfg)  # Repo: / Plan-Item: / Source-Key:
        path = self.create(title, body=make_body(c, cfg, f"{lane_why}; {why_queue}", spec_text), gate=gate, kind=kind,
                           lane=lane, auto=auto, source=cfg["autopilot_source"], review=self.review,
                           weight=c.weight or cfg["autopilot_weight"], **({"headers": extra} if extra else {}))
        self.made.append(Path(path))
        self.made_slugs.append(Path(path).stem)
        if c.origin not in self.made_from:
            self.made_from.append(c.origin)
        self.load[lane] = self.load.get(lane, 0) + 1
        self.taken[Path(path).stem] = files
        self.note(c, "created", why_queue, slug=Path(path).stem, lane=lane, auto=auto,
                  **({"spec": spec_state} if spec_state else {}))
        self.made_n["auto" if auto else "draft"] += 1
        if cls.get("maintenance_job"):
            maintenance_mark(self.state, str(cls["maintenance_job"]), Path(path).stem, self.at, cfg)
        self.log(f"AUTOPILOT created {Path(path).name} lane={lane} ({lane_why}) {why_queue}; from {c.source} {c.where}"
                 + (f"; repo {c.repo}" if c.repo else ""))
        if c.raw:  # an Inbox line: it moves to "Turned into tasks" with the task's name
            self.ledger.setdefault("idea_moves", []).append([c.raw, Path(path).stem])

    def one(self, c: Candidate) -> bool:
        """Plan one candidate into a task, a draft, a hold or a drop. True = stop the loop (no lane free)."""
        c_repo, gate, can_gate, no_repo = self.where(c)
        if no_repo:  # a plan naming a repo that config repos doesn't have: never this repo instead
            self.note(c, "dropped", no_repo)
            self.log(f"AUTOPILOT dropped {c.source} {c.where}: {no_repo}")
            return False
        cls = self.reading(c)
        if cls is None:
            return False
        title = make_title(c, cls, self.cfg)
        same = self.same_title(title, self.review) or archived_same_title(title, self.review, self.cfg, self.at)
        twin = Path(same[0]).name if same else same_slug(title, self.review, self.cfg, self.at,
                                                          running=list(self.busy) + self.made_slugs)
        if twin:
            self.note(c, "exists", f"same title or slug as {twin}")
            self.log(f"AUTOPILOT not re-created {title!r}: queued, running, parked or done recently ({twin})")
            return False
        files = self.files(c, cls)
        clash = next(((slug, sorted(files & theirs)) for slug, theirs in sorted(self.taken.items())
                      if files & theirs), None)
        if clash:
            self.hold(c, title, f"overlaps {clash[0]} on {', '.join(clash[1][:5])}", cls)
            return False
        bug = bool(cls.get("bugfix")) or c.bugfix
        lane, lane_why = choose_lane(bug, self.available, self.load, self.cfg, self.prefer)
        if lane is None:
            self.log(f"AUTOPILOT skip: {lane_why}")
            return True
        auto, why_queue, lane, lane_why = self.queue_as(c, cls, lane, lane_why, gate, files, c_repo, can_gate)
        planned = self.spec_for(c, cls, gate, c_repo, title, auto, why_queue)
        if planned is None:
            return False
        title, auto, why_queue, spec_text, spec_state = planned
        if (auto and self.made_n["auto"] >= self.room) or (not auto and self.made_n["draft"] >= self.draft_room):
            self.hold(c, title, "held: " + ("auto-task cap reached" if auto else "draft cap reached") + "; next refill", cls)
            return False
        self.write(c, cls, title, lane, lane_why, gate, files, auto, why_queue, spec_text, spec_state)
        return False

    def review_or_explain(self, rv, must_known: set, reasons: dict, ask) -> None:
        """No auto task made though a slot sat free: review a project for ideas (Chuen, 16 Dec 2026: "there's
        always improvements"); if that gives none either, one AUTOPILOT line per source says why."""
        cfg, ledger = self.cfg, self.ledger
        more, review_why = [], []
        if cfg.get("autopilot_review"):
            more, review_why = rv.review_candidates(
                cfg=cfg, review=self.review, home=self.repo, vault=self.vault, ledger=ledger, at=self.at,
                log=self.log, claude_ok=self.claude_ok, gate_of=self.gate_of, known=must_known, ask=ask)
            self.process(more)
        else:
            review_why = ["review: off in config autopilot_review"]
        if self.made_n["auto"]:
            return
        lines = []
        for src in dict.fromkeys([*cfg["autopilot_sources"], *self.outcome]):
            got = self.outcome.get(src)
            why = (", ".join(f"{n} {s}" for s, n in sorted(got.items())) if got else reasons.get(src) or "no open item")
            lines.append(f"AUTOPILOT source {src}: {why}")
        lines += [f"AUTOPILOT {w}" for w in review_why]
        text = "\n".join(lines)
        if ledger.get("last_reasons") != text:  # once per change, not once per tick
            for line in lines:
                self.log(line)
            ledger["last_reasons"] = text


def _switched_off(review: Path) -> bool:
    """Chuen's runtime off-switch (orchestra/campaign.py autopilot-off, in <review>/control.json).
    Unreadable control file = not switched off, as campaign.dispatch_block treats it."""
    try:
        import importlib
        campaign = importlib.import_module("campaign")
    except ImportError:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "orchestra"))
        try:
            campaign = importlib.import_module("campaign")
        except ImportError:
            return False
    try:
        return campaign.autopilot_off(Path(review))
    except Exception:
        return False


def refill(*, cfg: dict, review: Path, repo: Path, vault: Path | None, state: dict, available: dict, power: dict,
           busy: dict, files_of, log, classify=None, create=None, at: dt.datetime | None = None,
           prefer: dict | None = None, grill=None, lock=None, must: bool = False, ask=None,
           goals_ask=None) -> list[Path]:
    """Write up to the caps' worth of new tasks into <review>/queue. Returns their paths.
    `grill(prompt, cfg) -> dict`: the spec planner's answer (grill_one); None = the local model.
    `lock`: the vault lock for the Inbox note's writes (atrium/autopilot_ideas.py); None = the real one.
    `must` (the runner: a lane slot free with allowance for config autopilot_idle_minutes): when
    the sources give nothing runnable, the improvement review (atrium/autopilot_review.py) runs, and
    if that gives nothing either, one AUTOPILOT line per source says why (never just "nothing
    new"). `ask` (tests) replaces the review's Claude call; `goals_ask(prompt, cfg)` (tests) the
    goals source's (atrium/autopilot_goals.py: ideas into the Inbox when it runs low)."""
    at = at or dt.datetime.now().replace(microsecond=0)
    review, repo = Path(review), Path(repo)
    if not cfg["autopilot"] or _switched_off(review):
        return []
    ledger = load_ledger(review)
    entries = ledger["entries"]
    _collect_ideas(cfg, review, vault, state, at, ledger, lock, log)
    if power.get("ac") is False:
        return _skip(ledger, review, cfg, at, log, "on battery")
    room, draft_room, capped = _task_room(cfg, entries, at)
    if capped:
        return _skip(ledger, review, cfg, at, log, capped)
    if not any(available.get(l) is None for l in cfg["autopilot_lanes"] if l in available):
        return _skip(ledger, review, cfg, at, log, choose_lane(False, available, {}, cfg)[1])
    # The Claude planner (classify fallback, improvement review) only while its lane has allowance.
    claude_ok = available.get(cfg["autopilot_claude_lane"], "not a planner lane") is None
    _CLAUDE_CALLS["left"] = int(cfg["autopilot_claude_max_per_refill"])  # each is a synchronous claude -p in the tick
    from atrium import autopilot_goals, autopilot_review as rv
    if autopilot_goals.step(vault, cfg, ledger, at, home=repo, review=review, lock=lock, log=log,
                            claude_ok=claude_ok, ask=goals_ask) or ledger.get("goals_at") == at.isoformat():
        save_ledger(review, ledger, at, int(cfg["autopilot_dedupe_days"]))
    src = _read_sources(cfg, review, repo, vault, state, at, entries, busy)
    if not src["cands"] and not must:
        return _skip(ledger, review, cfg, at, log,
                     "nothing new in the sources (" + "; ".join(f"{s}: {w}" for s, w in src["reasons"].items()) + ")")
    ledger["last_skip"] = ""
    create, same_title = _creator(create)
    run = _Run(cfg=cfg, review=review, repo=repo, vault=vault, state=state, available=available, busy=busy,
               files_of=files_of, log=log, classify=classify, create=create, same_title=same_title, at=at,
               prefer=prefer, grill=grill, ledger=ledger, entries=entries, claude_ok=claude_ok, room=room,
               draft_room=draft_room, held=src["held"], held_before=src["held_before"],
               rereadable={c.key for c in src["cands"]})
    run.process(src["cands"])
    if must and not run.made_n["auto"]:
        run.review_or_explain(rv, src["known"] | set(src["decided"]), src["reasons"], ask)
    move_inbox_lines(ledger, cfg, vault, review, lock, log)
    save_ledger(review, ledger, at, int(cfg["autopilot_dedupe_days"]))
    if run.made and cfg.get("autopilot_refill_log"):
        log(cfg["autopilot_refill_log"].format(n=len(run.made), source=", ".join(run.made_from)))
    return run.made


def idle_since(review: Path, idle: bool, at: dt.datetime) -> dt.datetime | None:
    """When the current idle stretch began (kept in the ledger, idle_since), or None when this tick
    is busy (the stretch ends). The runner compares it with config autopilot_idle_minutes."""
    review = Path(review)
    ledger = load_ledger(review)
    before = ledger.get("idle_since") or None
    now = (before or at.isoformat()) if idle else None
    if now != before:
        ledger["idle_since"] = now
        review.mkdir(parents=True, exist_ok=True)
        tmp = review / (LEDGER + ".tmp")
        tmp.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        os.replace(tmp, review / LEDGER)
    try:
        return dt.datetime.fromisoformat(now) if now else None
    except ValueError:
        return None


def idle_ticks(review: Path, idle: bool, *, reset: bool = False) -> int:
    """Count one tick toward autopilot_empty_ticks: the ticks in a row the queue has had no
    runnable Queue: auto task. A busy tick (idle False) or `reset` (a refill wrote a task)
    starts the count again. Kept in the ledger (idle_ticks); returns the count now."""
    review = Path(review)
    ledger = load_ledger(review)
    before = int(ledger.get("idle_ticks") or 0)
    n = 0 if reset or not idle else before + 1
    if n != before:
        ledger["idle_ticks"] = n
        review.mkdir(parents=True, exist_ok=True)
        tmp = review / (LEDGER + ".tmp")
        tmp.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        os.replace(tmp, review / LEDGER)
    return n
