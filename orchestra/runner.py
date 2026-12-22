"""Orchestra runner: one tick = pick the top task in .review/queue/, run it in a
fresh git worktree through a model lane, check the result itself, act on it.

Run by Windows Task Scheduler every 2 minutes (see install_task.ps1), or by hand:
    .venv\\Scripts\\python.exe orchestra\\runner.py            # one tick
    .venv\\Scripts\\python.exe orchestra\\runner.py --dry-run  # show what it would run

What a tick does with a session's result (after Thomas's review, 31 Oct 2026):
  * PASS is not taken on the session's word: the runner re-runs the task's gate
    commands in the worktree and merges only if they exit 0, the hooks loaded,
    and nothing was written into the main checkout
  * a risky diff (config review_risky_patterns, or over review_max_lines) first
    goes to a fresh read-only reviewer lane; VERDICT: block parks it (2 Nov 2026), after
    auto_fix_round_max automatic fix rounds with the findings as the note (12 Nov 2026). A
    merge-only re-run reviews only after its merge onto master is clean and green (12 Nov 2026)
  * the branch is then merged onto *current* master in an integration worktree, the gate
    (plus run_checks --fast if it exists) re-runs there, and master is fast-forwarded to
    that exact tested commit; a red combined tree parks it, master moving twice parks it
  * HUMAN line, PARTIAL or FAIL -> parked; editing the task (new content) re-queues it
  * timeout / no report / lane missing -> one retry in a fresh worktree, then parked
  * a task whose exact content already PASSed recently is not run again
  * daily spend cap from claude's own total_cost_usd; maintenance <= 20% of runtime
  * on battery no new lane starts unless dispatch_on_battery; then only battery_weights tasks,
    above battery_floor_percent, at most battery_lane_slots at once (12 Nov 2026). Running and
    finished lanes still finish, gate, merge and push (2 Nov 2026, orchestra/power.py)
  * a campaign (.review/campaign.json) raises lane_slots / the spend cap until its stop_at,
    and Chuen's pause / stop (.review/control.json) block dispatch until he resumes; both
    are re-read every tick and enforced here (orchestra/campaign.py, 2 Nov 2026)
  * once a day (exams_daily_at) a hidden background process gives each agent one canary exam
    (orchestra/exams/daily.py), unless a lane is limited; it takes no lane slot (3 Nov 2026)
  * a candidate likely to edit a hot file (conflict_hot_files) that a running task is editing
    is held while another candidate exists, at most conflict_max_holds times; a PASS that
    can't merge for a conflict gets one <slug>-merge follow-up task (orchestra/conflicts.py)
  * every limit, pattern and lane command lives in orchestra/config.json with its reason;
    orchestra/config_defaults.json holds the fallbacks, used when a key is missing or its
    value has the wrong shape (logged as `config: ...`, never a crashed tick)
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
import traceback
import uuid
import dataclasses
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(HERE.parent) not in sys.path:  # no_window.py lives at the repo root; appended, never shadows
    sys.path.append(str(HERE.parent))
# No console windows for anything the runner starts: the runner itself is pythonw (no console),
# so every claude/codex/git/gate child, and their own children (the Bash tool, hooks, tests),
# would otherwise open a terminal window of its own (Chuen, 2 Nov 2026). The one shared helper
# (no_window.py, 15 Nov 2026); a reload, as the tests do, never wraps the wrapper again.
import no_window  # noqa: E402
no_window.install()
import allowance  # noqa: E402  each lane's allowance, resets and the spend-down/conserve plan (config allowance)
import claude_model  # noqa: E402  which Claude model a claude-lane task runs on (config claude_model_*)
import campaign  # noqa: E402  deadline + pause/stop; reads .review/campaign.json and control.json
import default_branch  # noqa: E402  is the main checkout on the default branch? Off it: no dispatch, no merge (audit 10 Nov, O1)
import consult  # noqa: E402  the study tutor's opinion before a lane starts; data in consult.json, advisory
import gamemode  # noqa: E402  Chuen's game mode: while it is on a tick does nothing (orchestra/gamemode.py)
import leftovers  # noqa: E402  the runner commits a lane's uncommitted work before its gate (config leftover_*)
import lane_pick  # noqa: E402  the lane (and reviewer) chosen at dispatch from config + live state (11 Nov 2026)
import outside  # noqa: E402  a task that asks for a write the guard hook refuses is held, not run (config outside_*)
import master_health  # noqa: E402  master's own baseline check; while it is red only bug fixes run (audit 10 Nov, H1)
import repos  # noqa: E402  which repo a task works in (a Repo: header, config repos; 13 Dec 2026)
import unattended  # noqa: E402  a non-human source's task runs only on a guarded lane with a known gate (audit 10 Nov, O5)
import visible  # noqa: E402  the live window and toasts, so Chuen sees a lane run (config live_window, toasts)

REPO = Path(os.environ.get("ORCHESTRA_REPO", HERE.parent))
REVIEW = REPO / ".review"
QUEUE, REPORTS, ARCHIVE, PARKED = (REVIEW / d for d in ("queue", "reports", "archive", "parked"))
STATE_FILE, LOCK_FILE, LOG_FILE = REVIEW / "state.json", REVIEW / "runner.lock", REVIEW / "runner.log"
PROMPT_FILE = REPO / "orchestra" / "review_prompt.md"  # also usable as .claude/commands/review.md
GUARD = HERE / "hooks" / "guard.py"
PRE_PUSH = HERE / "hooks" / "pre-push"  # tracked; installed into the main .git/hooks each tick
WORKTREES = REPO.parent / f"{REPO.name}-wt"
INFRA = ("TIMEOUT", "NO_REPORT", "LANE_MISSING", "WORKTREE_FAILED", "RUNNER_CRASH")

# A lane's usage limit is "come back later", not a failed attempt (2 Nov 2026: Codex printed
# the line below, the runner logged NO_REPORT, spent the retry and parked the task).
# The patterns are data: config.json "limit_patterns" (lane -> regexes), checked against the
# last limit_tail_lines of <slug>.lane.log after a run with no report. A lane not in the
# table (e.g. a custom wrapper in lanes.json) is checked against every pattern.
# (Test fixture only: a real Codex message the shipped patterns must keep recognising.)
CODEX_LIMIT_FIXTURE = ("ERROR: You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), "
                       "visit https://chatgpt.com/codex/settings/usage to purchase more credits or try again at 10:55 PM.")
CONFIG_DEFAULTS = HERE / "config_defaults.json"


def now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def log(msg: str) -> None:
    line = f"{now().isoformat()} {msg}"
    print(line)
    REVIEW.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def append_ledger_entry(slug: str, agent: str | None, seconds: int, attempt: int | None,
                       model: str | None = None, tokens: dict | None = None,
                       cost_usd: float | None = None) -> None:
    """One JSON line per completed run in the ledger under .review/; unknown values stay null."""
    review = REVIEW
    if not review.exists():
        review.mkdir(parents=True, exist_ok=True)
    ledger = review / str(C.get("credits_ledger_file", "credits.jsonl"))
    entry = {"time": now().isoformat(), "slug": slug, "agent": agent or None,
             "model": model,
             "attempt": attempt if attempt is not None else None,
             "duration_s": int(seconds),
             "tokens": {k: (tokens or {}).get(k) for k in C.get("credits_usage_keys", ["in", "out", "cache_read", "cache_write"])},
             "cost_usd": float(cost_usd) if cost_usd is not None else None,
             "unit": None}
    if agent in C.get("unpriced_lanes", []):
        entry["unit"] = "1 run"
    elif cost_usd is None and agent not in (None, "review"):
        entry["unit"] = "1 run"
    with ledger.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")


def _read_json_object(path: Path, say) -> dict | None:
    """The file's top-level object, or None (with a log line) if it is unreadable or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        say(f"config: {path.name} unreadable ({e}); using the defaults in {CONFIG_DEFAULTS.name}")
        return None
    if not isinstance(data, dict):
        say(f"config: {path.name} is not a JSON object; using the defaults in {CONFIG_DEFAULTS.name}")
        return None
    return data


def config_problem(key: str, value, default) -> str | None:
    """Why `value` can't stand in for `default` (same shape: type, list items, object values),
    or None if it can. Keys ending _patterns must hold valid regexes; _argv lists can't be empty."""
    if isinstance(default, bool):
        return None if isinstance(value, bool) else "should be true or false"
    if isinstance(default, (int, float)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "should be a number"
        return None if value >= 0 else "should not be negative"
    if isinstance(default, str):
        return None if isinstance(value, str) else "should be a string"
    if isinstance(default, list):
        if not isinstance(value, list):
            return "should be a list"
        if key.endswith("_argv") and not value:
            return "should not be an empty command"
        for item in value:
            why = config_problem(key, item, default[0]) if default else None
            if why:
                return f"item {item!r} {why}"
            if key.endswith("_patterns"):
                try:
                    re.compile(item)
                except re.error as e:
                    return f"pattern {item!r} is not a valid regex ({e})"
        return None
    if isinstance(default, dict):
        if not isinstance(value, dict):
            return "should be an object"
        proto = next(iter(default.values()), None)
        for k, v in value.items():
            ref = default.get(k, proto)
            why = config_problem(key, v, ref) if ref is not None else None
            if why:
                return f"[{k!r}] {why}"
        return None
    return None


def validated(cfg: dict, defaults: dict, complete: list, say) -> dict:
    """cfg with every default filled in, and any value of the wrong shape replaced by its
    default (logged): a bad config.json value costs a log line, never a tick."""
    out = dict(cfg)
    for key, default in defaults.items():
        if key not in out:
            out[key] = default
            continue
        why = config_problem(key, out[key], default)
        if not why and key in complete and isinstance(out[key], dict):
            missing = [k for k in default if k not in out[key]]
            why = f"is missing {', '.join(missing)}" if missing else None
        if why:
            say(f"config: {key} {why}; using the default {json.dumps(default)}")
            out[key] = default
    return out


def aftercare_on() -> bool:
    """Vault notes and pushes are for the real repo only, never a test's temp repo."""
    return os.environ.get("ORCHESTRA_AFTERCARE") == "1" or "ORCHESTRA_REPO" not in os.environ


def load_config(now_utc: dt.datetime | None = None, log_fn=None, path: Path | None = None) -> dict:
    """config.json, then the campaign's overrides while it is active -- or, with none in force,
    a standing rule's inside its window, real repo only (orchestra/campaign.py),
    then ORCHESTRA_<KEY> env vars for a single run. Every key in config_defaults.json is
    present and of the right shape afterwards. `path` picks another config file (tests)."""
    say = log_fn or log
    raw_defaults = _read_json_object(CONFIG_DEFAULTS, say) or {}
    defaults = {k: v for k, v in raw_defaults.items() if not k.startswith("_")}
    complete = raw_defaults.get("_complete") or []
    cfg = {}
    for p in ([path] if path else (HERE / "config.json", REPO / "orchestra" / "config.json")):
        if p.exists():
            cfg = {k: v for k, v in (_read_json_object(p, say) or {}).items() if not k.startswith("_")}
            break
    cfg = validated(cfg, defaults, complete, say)
    # Standing rules only for the real repo: a test's temp repo must not change with the clock.
    cfg = campaign.apply(cfg, REVIEW, now_utc or campaign.utcnow(), log_fn, standing=aftercare_on())
    for k, v in list(cfg.items()):
        env = os.environ.get(f"ORCHESTRA_{k.upper()}")
        if env is not None:
            # ("{", "[") not the string "{[": "" is in every string, and ORCHESTRA_VAULT_DIR="" (vault
            # notes off) then crashed every tick at import with json.loads("") (soak test, 3 Nov 2026)
            # A switch reads its word: bool("false") is True, so ORCHESTRA_TOASTS=false used to turn it on.
            try:
                cfg[k] = (json.loads(env) if env[:1] in ("{", "[") else
                          env.strip().lower() in ("1", "true", "yes", "on") if isinstance(v, bool) else
                          type(v)(env) if not isinstance(v, (dict, list)) else v)
            except ValueError as e:
                say(f"config: ORCHESTRA_{k.upper()} ignored ({e})")
    return validated(cfg, defaults, complete, say)


C = load_config()

# The repo the task in hand works in (orchestra/repos.py; a Repo: header, config repos). None =
# this repo (REPO). A tick handles one task, so the tick sets it once it has picked
# (and reconcile() while it collects one), and resets it when done. git() runs there by default,
# worktrees go in its <name>-wt folder, and work branches from and lands on its land_ref.
TARGET: "repos.Target | None" = None



def lane_write_env() -> dict:
    """Extra places a lane may write (config lane_extra_write_roots; "{vault_dir}" means
    vault_dir), plus path parts it may never write inside them (lane_extra_write_deny)."""
    roots = []
    for raw in C.get("lane_extra_write_roots") or []:
        raw = str(raw).replace("{vault_dir}", C.get("vault_dir", "") or "")
        p = Path(os.path.expandvars(os.path.expanduser(raw))) if raw.strip() else None
        if p and p.is_dir():
            roots.append(str(p))
    return {"ORCHESTRA_WRITABLE": os.pathsep.join(roots),
            "ORCHESTRA_WRITABLE_DENY": os.pathsep.join(str(x) for x in C.get("lane_extra_write_deny") or [])}

def target() -> "repos.Target":
    return TARGET or repos.home(REPO, C)


def worktrees() -> Path:
    """The folder of the target's worktrees: WORKTREES for this repo."""
    return WORKTREES if target().home else target().worktrees


def task_target(task) -> tuple["repos.Target | None", str | None]:
    """(the repo `task` works in, None), or (None, why) for a Repo: name not in config repos."""
    return repos.resolve(task.fields, C, REPO)


def use_target(task) -> "repos.Target":
    """Make `task`'s repo the target (this repo if it names none or an unknown one)."""
    global TARGET
    t, _why = task_target(task)
    TARGET = None if t is None or t.home else t
    return target()

# Lanes: argv lists from config.json "lane_argv"; the prompt goes in on stdin. Override or add
# lanes in .review/lanes.json. The allow list is broad on purpose; the real limits are in
# hooks/guard.py, which the runner passes with --settings (Thomas: a prefix allow list mostly
# buys refusals). Placeholders are resolved at run time:
#   {npm:<package>:<bin>}  a global npm CLI's JS entry (run with node); the lane is left out
#                          when the package isn't installed.
#   {npm-shim:<name>}      the full path of npm's <name>.cmd shim if found, else <name>.
#   {repo-path:<relative>} a REPO-relative path resolved to its absolute target.
#   {prompt-file}          (anywhere inside an argument) the path of a file in <worktree>/.review/
#                          (config prompt_files: one name for a lane, one for a reviewer), which
#                          then holds the prompt, for a CLI that takes its prompt as an argument
#                          or reads no stdin: a long prompt must never go on a cmd.exe command line.
#                          Lanes and reviewers (reviewer_lanes) alike, through prompt_into_argv.
# claude: stream-json, so the lane log fills as the session works and orchestra/watch.py can
# show it live (Chuen, 2 Nov); the last line is still the result JSON lane_result reads.
# codex: Codex 0.162 dropped --full-auto. MCP servers off: with approval "never" Chuen's Desktop
# Commander etc. fail and the run dies. Full access because Codex's Windows sandbox can't start
# a shell when launched in the background ("setup refresh had errors"), so workspace-write
# could only read. Chuen chose this (2 Nov 2026). What still holds: the worktree, the runner's
# own gate re-run, PASS-only merge, the main-checkout dirty check, and .git/hooks/pre-push
# (orchestra/hooks/pre-push), which refuses any push while ORCHESTRA_WORKTREE is set or from a
# checkout under the worktrees folder.
# gemini: auto_edit = may edit files, may not run shell commands. The runner runs the gate itself.
# copilot: `-p` wants the prompt as an argument, so -p only points at {prompt-file}.
# --allow-all-tools (required for -p) without --allow-all-paths: file access stays inside the
# working directory (the worktree) plus the temp dir and the resolved venv directory
# granted by --add-dir (the worktree's venv junction points outside the worktree). No
# --allow-all-urls. Built-in GitHub MCP servers off, git push / gh denied, no ask_user: it can't
# post as Chuen and can't stall on a question. Copilot reports no cost (unpriced_lanes).
# qwen (Qwen Code) and deepseek (DeepSeek Harness, `dsh headless`): run
# with node from their npm package, so a CLI that isn't installed leaves its lane out. qwen
# reads the prompt from stdin; --approval-mode yolo so it can edit and run the gate without a
# prompt, with git push / gh excluded. dsh reads it from stdin (`-`), workspace-write sandbox,
# approval never, plus --add-dir for the repo's .git (a worktree commits into the main .git).
# Not signed in = auth_patterns (qwen "No auth type is selected", dsh MISSING_CREDENTIAL),
# which park the lane like a limit and show auth_fix_hints[lane]. The pre-push hook still
# refuses every push from a worktree.
PROMPT_FILE_PLACEHOLDER = "{prompt-file}"


def prompt_into_argv(argv: list, prompt: str, folder: Path, role: str) -> tuple[list, Path | None]:
    """(argv, file): when an argument holds {prompt-file}, `prompt` is written to
    folder/<config prompt_files[role]> and that path substituted; else argv unchanged and file
    None (the prompt then goes on stdin). One code path for lanes and reviewers."""
    if not any(PROMPT_FILE_PLACEHOLDER in str(a) for a in argv):
        return list(argv), None
    folder.mkdir(parents=True, exist_ok=True)
    prompt_file = folder / str(C["prompt_files"][role])
    prompt_file.write_text(prompt, encoding="utf-8")
    return [str(a).replace(PROMPT_FILE_PLACEHOLDER, str(prompt_file)) for a in argv], prompt_file


def npm_dirs(patterns: list | None = None) -> list[Path]:
    """The global npm folders to look in, in order: config.json "npm_dirs", each with %VAR%/~
    expanded and globs (e.g. Claude_*) matched. An entry whose %VAR% is unset is skipped.
    One resolver for the lanes, orchestra/exams and the agent hub (which reads the same key).
    The scheduled task's PATH has no %APPDATA%\\npm, and npm installs made from inside the
    Claude desktop app land in its packaged (virtualised) AppData, which only the app sees;
    outside it the real files are under %LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming
    (found 2 Nov 2026; on 3 Nov the daily exams logged "Copilot CLI not found" for this)."""
    out = []
    for pat in (C["npm_dirs"] if patterns is None else patterns):
        s = os.path.expanduser(os.path.expandvars(str(pat)))
        if "%" in s or "$" in s:  # a variable that isn't set: don't search a literal "%APPDATA%"
            continue
        hits = sorted(Path(p) for p in glob.glob(s)) if glob.has_magic(s) else [Path(s)]
        out += [p for p in hits if p.is_dir() and p not in out]
    return out


def npm_bin(pkg: str, name: str) -> str | None:
    """A global npm CLI's JS entry, run with node so long prompts never go through cmd.exe."""
    for d in npm_dirs():
        root = d / "node_modules" / pkg
        try:
            meta = json.loads((root / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rel = meta["bin"] if isinstance(meta.get("bin"), str) else (meta.get("bin") or {}).get(name)
        if rel:
            return str(root / rel)
    return None


def npm_shim(name: str) -> str:
    """The full path of npm's <name>.cmd (first of npm_dirs() that has it), else <name>.
    The prompt goes in on stdin, so running the .cmd shim is safe for long prompts.
    Always prefer the npm shim: under Task Scheduler `which("codex")` can find a Windows app
    alias that then fails to run."""
    for d in npm_dirs():
        cmd = d / f"{name}.cmd"
        if cmd.exists():
            return str(cmd)
    return name


_PLACEHOLDER = re.compile(r"\{(npm|npm-shim|repo-path):([^{}]+)\}")


def resolve_argv(argv: list) -> list | None:
    """Resolve npm entries/shims and repo paths; None if an npm CLI is missing."""
    out = []
    for arg in argv:
        m = _PLACEHOLDER.fullmatch(str(arg))
        if not m:
            out.append(arg)
        elif m.group(1) == "npm-shim":
            out.append(npm_shim(m.group(2)))
        elif m.group(1) == "repo-path":
            out.append(str((REPO / m.group(2)).resolve()))
        else:
            pkg, _, name = m.group(2).rpartition(":")
            found = npm_bin(pkg, name) if pkg else None
            if not found:
                return None
            out.append(found)
    return out


VALID = {"priority": ("urgent", "normal"), "weight": ("light", "heavy"), "kind": ("work", "maintenance")}


# ---------------------------------------------------------------- tasks

@dataclass
class Task:
    path: Path
    title: str
    fields: dict
    gate: str
    digest: str

    @property
    def slug(self) -> str:
        return self.path.stem

    @property
    def priority(self) -> str:
        return self.fields.get("priority", "normal").lower()

    @property
    def weight(self) -> str:
        return self.fields.get("weight", "light").lower()

    @property
    def kind(self) -> str:
        return self.fields.get("kind", "work").lower()

    @property
    def lane(self) -> str:
        return self.fields.get("lane", "claude").lower()

    @property
    def auto(self) -> bool:
        return self.fields.get("queue", "").lower() == "auto"

    @property
    def gate_commands(self) -> list[str]:
        """Commands in fenced code blocks under ## Gate: what the runner itself re-runs.
        With no fenced block, a line that is wholly one `inline code` span counts as a command:
        the usage pacer wrote gates that way and two PASSes were stranded unmerged (19 Dec 2026)."""
        cmds = []
        for block in re.findall(r"```[^\n]*\n(.*?)```", self.gate, re.S):
            cmds += [l.strip() for l in block.splitlines() if l.strip() and not l.strip().startswith("#")]
        if not cmds:
            cmds = [m.group(1).strip() for l in self.gate.splitlines()
                    if (m := re.fullmatch(r"\s*`([^`\n]+)`\s*", l))]
        return cmds


HEADER = re.compile(r"^([A-Za-z][A-Za-z-]*):\s*(.*?)\s*$")  # hyphen: Lane-Fixed:


def parse_task(path: Path) -> Task:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    title = next((l[2:].strip() for l in lines if l.startswith("# ")), path.stem)
    fields: dict = {}
    for line in lines[1:20]:
        m = HEADER.match(line)
        if m:
            fields.setdefault(m.group(1).lower(), m.group(2))
    m = re.search(r"^##\s*Gate\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S | re.I)
    gate = m.group(1).strip() if m else ""
    digest = hashlib.sha1(_without_pick_headers(text).replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()
    return Task(path, title, fields, gate, digest)


def _pick_header_names() -> list[str]:
    return [str(v) for v in (C.get("lane_pick_headers") or {}).values() if v]


def _without_pick_headers(text: str) -> str:
    """The task text minus the Lane-Picked / Pick-Why lines the runner writes at dispatch, so
    recording a pick doesn't change the task's content hash (done_window_days)."""
    names = _pick_header_names()
    if not names:
        return text
    pat = re.compile(r"^(?:" + "|".join(re.escape(n) for n in names) + r"):.*(?:\r?\n|$)", re.M | re.I)
    return pat.sub("", text)


def load_queue() -> list[Task]:
    QUEUE.mkdir(parents=True, exist_ok=True)
    tasks = []
    for p in sorted(QUEUE.glob("*.md")):
        try:
            tasks.append(parse_task(p))
        except OSError:  # another tick is parking or archiving it this instant (soak test, 3 Nov 2026)
            continue
    return tasks


# ---------------------------------------------------------------- state

def _io_retry(fn, tries: int = 40, pause: float = 0.05):
    """fn(), retried while Windows says the file is in use by another tick (PermissionError):
    os.replace onto a file someone is reading, or reading one mid-replace, fails for a moment
    (soak 6 Nov 2026: a tick crashed reading state.json). The last error is raised."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(pause)


def _keep_corrupt_state(err: Exception) -> Path | None:
    """state.json exists but isn't JSON. The tick carries on from an empty state, and
    its next save_state() replaces the file -- so copy the unreadable one aside first and say
    so: it holds today's spend (the daily cap), every attempt count and the done set, and
    without the copy nobody could tell they had been reset, or recover them. Never raises."""
    try:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        kept = STATE_FILE.with_name(f"{STATE_FILE.stem}.corrupt-{stamp}{STATE_FILE.suffix}")
        if not kept.exists():
            shutil.copyfile(STATE_FILE, kept)
        log(f"STATE UNREADABLE: {STATE_FILE.name} is not valid JSON ({err}); starting from an empty state "
            f"(spend, attempts and done set reset). The unreadable file is kept as {kept.name}")
        return kept
    except OSError as e:
        print(f"could not keep the unreadable {STATE_FILE.name}: {e!r}")
        return None


def load_state() -> dict:
    try:
        st = json.loads(_io_retry(lambda: STATE_FILE.read_text(encoding="utf-8")))
    except FileNotFoundError:
        st = {}
    except json.JSONDecodeError as e:
        st = {}
        _keep_corrupt_state(e)
    if not isinstance(st, dict):
        st = {}
    for k in ("tasks", "days", "done", "lanes"):
        st.setdefault(k, {})
    st.setdefault("durations", {"light": [], "heavy": []})
    return st


_BASE: dict | None = None  # state as this process loaded it; set by tick() when lanes run in parallel


def unlink_retry(path: Path, tries: int = 20, pause: float = 0.05) -> bool:
    """Delete a file another tick may be reading right now. On Windows a file open elsewhere
    can't be deleted (WinError 32), and a tick died of that in reconcile() during the soak test
    (3 Nov 2026): wait the read out instead. False, logged, if it never could."""
    for _ in range(tries):
        try:
            path.unlink(missing_ok=True)
            return True
        except PermissionError:
            time.sleep(pause)
    log(f"could not remove {path.name}: still open in another process")
    return False


class _FileLock:
    """Spin on an O_EXCL file holding the owner's pid + creation time. A lock whose owner is
    gone is taken over at once (a tick killed inside save_state or integrate used to stall every
    other tick for `stale` seconds, soak test 3 Nov 2026); an unreadable one after `stale` seconds."""
    def __init__(self, path: Path, wait: float = 300, stale: float = 900):
        self.path, self.wait, self.stale = path, wait, stale

    def __enter__(self):
        end = time.time() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(_my_lock(), f)
                return self
            except FileExistsError:
                info = read_lock(self.path)
                if lock_status(info) == "dead":
                    log(f"{self.path.name}: holder {info['pid']} is gone; taken over")
                    unlink_retry(self.path)
                    continue
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale:
                        unlink_retry(self.path)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() > end:
                    raise TimeoutError(f"{self.path.name} held too long")
                time.sleep(0.5)

    def __exit__(self, *exc):
        unlink_retry(self.path)


def _merge_into(fresh: dict, state: dict, base: dict) -> dict:
    """Apply what this process changed (state vs base) onto the state another runner saved."""
    for slug, ts in state["tasks"].items():
        bts = base["tasks"].get(slug)
        if bts == ts:
            continue
        fts = fresh["tasks"].get(slug)
        if fts is None or fts == bts:
            fresh["tasks"][slug] = ts
            continue
        # Both processes changed this task since we loaded (one merged it, the other reconciled it,
        # say). Field by field: a field we changed is ours, a field only they changed stays theirs
        # (taking our whole dict wiped their merge/integration record: a merge on master with no
        # gate record, soak 6 Nov). History is spliced: losing an entry left days[] charged for a run
        # the history no longer showed.
        bts = bts or {}
        merged = dict(fts)
        for k in set(ts) | set(bts):
            if k == "history":
                continue
            if ts.get(k) != bts.get(k):
                if k in ts:
                    merged[k] = ts[k]
                else:
                    merged.pop(k, None)
        b_hist, ours, theirs = bts.get("history", []), ts.get("history", []), fts.get("history", [])
        if len(ours) < len(b_hist) or len(theirs) < len(b_hist):
            merged["history"] = ours  # history was cut, not appended to: nothing safe to splice
        else:
            # Entries that were already there may have been edited (a review or "recovered" added
            # to the last one): per entry, our edit wins, else theirs. Dropping their whole list
            # here lost the entry they appended (soak state_sums, 1 s off, 6 Nov).
            prefix = [o if o != b else t for o, t, b in zip(ours, theirs, b_hist)]
            # No de-duplication: an entry both of us appended since `base` means both collected the
            # same run, and both charged days[] for it, so history must show both (state_sums).
            new = sorted(ours[len(b_hist):] + theirs[len(b_hist):], key=lambda e: str(e.get("end", "")))
            merged["history"] = prefix + new
        fresh["tasks"][slug] = merged
    for k, v in state["done"].items():
        if base["done"].get(k) != v:
            fresh["done"][k] = v
    # claude_models: a model tier out of allowance (claude_model.py); maintenance: the day each autopilot
    # maintenance job was last offered (atrium/autopilot.py), lost to a parallel save it would be offered twice.
    for key in ("lanes", "claude_models", "maintenance"):
        for k, v in state.get(key, {}).items():
            if base.get(key, {}).get(k) != v:
                fresh.setdefault(key, {})[k] = v
    for w, runs in state["durations"].items():
        fresh["durations"].setdefault(w, []).extend(runs[len(base["durations"].get(w, [])):])
    for day, u in state["days"].items():
        fu, bu = fresh["days"].setdefault(day, {}), base["days"].get(day, {})
        for k, v in u.items():
            if isinstance(v, (int, float)):
                fu[k] = fu.get(k, 0) + v - bu.get(k, 0)
            elif bu.get(k) != v:
                fu[k] = v
    return fresh


def save_state(state: dict) -> None:
    global _BASE
    if _BASE is not None:  # another lane's runner may have saved since we loaded
        with _FileLock(REVIEW / "state.lock", wait=60, stale=120):
            out = _merge_into(load_state(), state, _BASE)
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, indent=2), encoding="utf-8")
            _io_retry(lambda: os.replace(tmp, STATE_FILE))
            _BASE = json.loads(json.dumps(state))
        return
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    _io_retry(lambda: os.replace(tmp, STATE_FILE))


def today_usage(state: dict) -> dict:
    u = state["days"].setdefault(now().date().isoformat(), {})
    if not u:  # a new day also keeps reported cost apart from estimates (see charge)
        u["known_cost_usd"] = 0
    for k in ("work_s", "maint_s", "cost_usd", "known_cost_s"):
        u.setdefault(k, 0)
    u.setdefault("estimated_runs", 0)
    return u


def maintenance_allowed(state: dict) -> bool:
    u = today_usage(state)
    total = u["work_s"] + u["maint_s"]
    return u["maint_s"] < C["maint_floor_s"] or bool(total and u["maint_s"] / total < C["maint_share"])


def spend_left(state: dict) -> float:
    return C["daily_spend_cap_usd"] - today_usage(state)["cost_usd"]


def timeout_for(weight: str, state: dict) -> int:
    """Starting guess from config; from measured durations once there are enough. Never over
    timeout_ceiling_s (slow runs raised their own limit with no bound: 10,221 s heavy on 10 Nov
    2026, past the scheduler's own limit) and, from durations, never under timeout_floor_s."""
    runs = state["durations"].get(weight, [])[-200:]
    if len(runs) >= C["timeout_min_runs"]:
        p95 = statistics.quantiles(runs, n=20)[-1]
        t = max(C["timeout_floor_s"], C["timeout_p95_factor"] * p95)
    else:
        t = C["timeout_s"][weight]
    return int(min(C["timeout_ceiling_s"], t))


def task_state(state: dict, task: Task) -> dict:
    ts = state["tasks"].setdefault(task.slug, {"attempts": 0, "history": []})
    if ts.get("digest") != task.digest:  # edited (or new) task: a fresh start
        ts.update(digest=task.digest, attempts=0, last_result=None, last_end=None)
        ts.pop("lost_to_restart", None)
    return ts


# ---------------------------------------------------------------- lane limits

def _limit_text(lane_log: Path) -> str:
    """The tail of a lane log as plain text. In claude's stream-json only result/error events
    count, so a session that merely *read* about limits (a tool result) doesn't trip it."""
    try:
        lines = lane_log.read_text(encoding="utf-8", errors="replace").splitlines()[-int(C["limit_tail_lines"]):]
    except OSError:
        return ""
    out = []
    for line in lines:
        s = line.strip()
        if s.startswith("{"):
            try:
                data = json.loads(s)
            except ValueError:
                out.append(s)
                continue
            if isinstance(data, dict) and data.get("type") == "rate_limit_event":
                # stream-json says it directly (3 Nov 2026: the 5-hour window was hit and 7 tasks
                # were parked as NO_REPORT because only text messages were recognised)
                info = data.get("rate_limit_info") or {}
                if info.get("status") == "rejected" and info.get("resetsAt"):
                    out.append(f"Claude usage limit reached ({info.get('rateLimitType', '?')})|{int(info['resetsAt'])}")
                continue
            if isinstance(data, dict) and data.get("type") in ("result", "error"):
                said = str(data.get("result") or data.get("error") or data.get("message") or "")
                code = data.get("api_error")
                if isinstance(code, str) and code in C["limit_api_errors"]:
                    # claude -p says it in a field too (10 Nov 2026: api_error usage_limit_reached
                    # beside "You've hit your 5-hour limit", which no text pattern matched then)
                    said = f"Claude usage limit reached ({code}): {said}"
                out.append(said)
            continue
        out.append(s)
    return "\n".join(out)


def detect_limit(lane: str, lane_log: Path, any_lane: bool = False) -> str | None:
    """The matching line if the tail of the lane log shows a usage/rate limit, else None.
    any_lane: every lane's patterns, not just this lane's (the reviewer, which gave no verdict)."""
    table = C["limit_patterns"]
    pats = (not any_lane and table.get(lane)) or [p for ps in table.values() for p in ps]
    for line in reversed(_limit_text(lane_log).splitlines()):
        if any(re.search(p, line, re.I) for p in pats):
            return line.strip()
    return None


def detect_auth(lane: str, lane_log: Path) -> str | None:
    """The matching line if the lane log shows an expired/missing sign-in, else None. Patterns are
    data: config.json "auth_patterns" (3 Nov 2026: the Claude CLI's sign-in expired at 18:06,
    every run then died in 1 s as NO_REPORT and 9 tasks were parked within an hour)."""
    table = C["auth_patterns"]
    pats = table.get(lane) or [p for ps in table.values() for p in ps]
    for line in reversed(_limit_text(lane_log).splitlines()):
        if any(re.search(p, line, re.I) for p in pats):
            return line.strip()
    return None


def auth_hit(text: str, lane: str | None = None) -> str:
    """A sign-in failure as a limit message the LIMITED path understands: retry after
    auth_retry_min, with the fix spelled out for status, hot.md and the dashboard: the lane's
    own auth_fix_hints entry ("sign in to <agent>: <exact command>") if it has one, else
    auth_fix_hint."""
    mins = int(C["auth_retry_min"])
    hint = (C.get("auth_fix_hints") or {}).get(lane) or C["auth_fix_hint"]
    return f"{text[:200]} | {hint}; try again in {mins} minutes"


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
                                       "sep", "oct", "nov", "dec"), 1)}
_WHEN = r"(?:try again|resets?|available again)\s*(?:at|after|on)?\s*"
_DATE = r"(?:([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(?:(\d{4}),?)?\s*(?:at\s+)?)?"


def parse_limit_until(text: str, at: dt.datetime | None = None) -> dt.datetime | None:
    """Local time a limit message says to come back: 'try again at 10:55 PM', 'resets at 3am',
    'resets 3am (Europe/London)', 'try again in 20 minutes', 'Nov 3rd, 2026 10:55 PM', claude's
    old 'usage limit reached|<epoch>'. None if it names no usable time. A time zone in the
    message is ignored: the time is read as local."""
    at = at or now()
    m = re.search(r"\|(\d{10})\b", text)
    if m:
        return dt.datetime.fromtimestamp(int(m.group(1))).replace(microsecond=0)
    m = re.search(r"(?:try again|resets?|available again)\s+in\s+(\d+)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
                  text, re.I)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        return at + dt.timedelta(seconds=n * (3600 if unit[0] == "h" else 1 if unit[0] == "s" else 60))
    m = (re.search(_WHEN + _DATE + r"(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\b", text, re.I)
         or re.search(_WHEN + _DATE + r"(\d{1,2}):(\d{2})()", text, re.I))
    if not m:
        return None
    mon, day, year, hh, mm, ampm = m.groups()
    h, mi = int(hh), int(mm or 0)
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ampm.lower() == "p" else 0)
    if h > 23 or mi > 59:
        return None
    if mon and mon.lower() in _MONTHS:
        try:
            when = dt.datetime(int(year) if year else at.year, _MONTHS[mon.lower()], int(day), h, mi)
        except ValueError:
            return None
        return when if when > at else None
    when = at.replace(hour=h, minute=mi, second=0, microsecond=0)
    return when if when > at else when + dt.timedelta(days=1)


def period_until(text: str, at: dt.datetime | None = None) -> dt.datetime | None:
    """Local time an allowance that names no time comes back, by config limit_periods (the
    first rule whose pattern matches): the next month/week/day boundary at its 'at' time in
    the rule's zone. None when no rule matches."""
    at = at or now()
    for rule in C.get("limit_periods") or []:
        if not re.search(rule.get("pattern", "(?!)"), text, re.I):
            continue
        zone = dt.timezone(dt.timedelta(hours=float(rule.get("utc_offset_h", 0))))
        here = at.astimezone(zone) if at.tzinfo else at.astimezone().astimezone(zone)
        hh, mm = (int(x) for x in str(rule.get("at", "00:00")).split(":"))
        base = here.replace(hour=hh, minute=mm, second=0, microsecond=0)
        every = rule.get("every")
        if every == "month":
            y, m = (base.year + 1, 1) if base.month == 12 else (base.year, base.month + 1)
            when = base.replace(year=y, month=m, day=1)
            first = base.replace(day=1)
            if first > here:
                when = first
        elif every == "week":
            ahead = (int(rule.get("weekday", 0)) - base.weekday()) % 7
            when = base + dt.timedelta(days=ahead)
            if when <= here:
                when += dt.timedelta(days=7)
        elif every == "day":
            when = base if base > here else base + dt.timedelta(days=1)
        else:
            continue
        return when.astimezone().replace(tzinfo=None)
    return None


def lane_limited(state: dict, lane: str) -> dt.datetime | None:
    """When a limited lane may run again, or None if it isn't limited (any more)."""
    until = (state.get("lanes", {}).get(lane) or {}).get("limited_until")
    if not until:
        return None
    when = dt.datetime.fromisoformat(until)
    return when if now() < when else None


def allowance_path() -> Path:
    return REVIEW / str(C["allowance_file"])


def choose_model(task: Task, lane: str | None = None) -> tuple[str | None, str]:
    """(model for `claude --model`, why) from the task alone: the Model: header, else config
    claude_model_by_order's tables (kind, work, weight); None = the CLI's default. Chuen, 9 Nov
    2026: stretch the Max plan. What the allowance plan estimates a run with; the model a run
    really uses is model_choice()'s (an escalated retry, a tier out of allowance). Claude only."""
    if (lane or task.lane) != "claude":
        return None, ""
    c = claude_model.choose(C, task.fields, task.kind, task.weight, task.priority, {}, {}, now())
    return (c["model"] or None), c["why"]


def model_choice(task: Task, state: dict) -> dict:
    """{model, why, pinned, wait} for this task's next claude run (orchestra/claude_model.py):
    choose_model's pick, then the escalation its last attempt left (claude_model_escalate_*), then
    one tier down while that tier is out of allowance (claude_model_low_patterns)."""
    return claude_model.choose(C, task.fields, task.kind, task.weight, task.priority,
                               task_state(state, task), state, now())


def pick_model(task: Task, state: dict) -> str:
    """Fix this run's model at dispatch: in the task state (model_run, which finish() reads, also
    when reconcile collects the run) and on the task (model-chosen, for run_lane). Returns the
    START line's text for it ("" off the claude lane)."""
    ts = task_state(state, task)
    if task.lane != "claude":
        ts.pop("model_run", None)
        task.fields.pop("model-chosen", None)
        return ""
    c = model_choice(task, state)
    ts["model_run"] = {"model": c["model"], "why": c["why"], "pinned": c["pinned"]}
    task.fields["model-chosen"] = c["model"]
    return f" model={c['model'] or 'default'} ({c['why']})"


def allowance_hold(task: Task, state: dict, lane: str | None = None, data: dict | None = None) -> str | None:
    """Why the allowance plan keeps `lane` (default the task's) from this task now: conserved
    (low, reset far), or not enough left for its weight. A LIMITED wait is not checked here."""
    lane = lane or task.lane
    if not allowance.windows(C, lane):
        return None
    try:
        return allowance.hold(C, data if data is not None else allowance.load(allowance_path()), lane, now(),
                              priority=task.priority, weight=task.weight, model=choose_model(task, lane)[0])
    except Exception as e:  # noqa: BLE001 -- a bad allowance file must never stop dispatch
        log(f"allowance: {e!r}; not holding {lane}")
        return None


def allowance_rows(state: dict) -> list[dict]:
    """Every lane with an allowance model, estimated now, for status.py and STATE NOW."""
    names = [l for l in C["allowance"] if l in lanes()] or list(C["allowance"])
    try:
        return allowance.rows(C, allowance.load(allowance_path()), names, now(),
                              {l: lane_limited(state, l) for l in names})
    except Exception as e:  # noqa: BLE001
        return [{"lane": "?", "mode": "?", "why": f"allowance unreadable: {e!r}", "text": "", "windows": {},
                 "left_pct": None, "resets": None, "window": None}]


def allowance_note(task: Task) -> str:
    """The allowance plan's word on the lane a task starts on, for its START line."""
    if not allowance.windows(C, task.lane):
        return f"Lane: {task.lane}; no allowance model"
    try:
        est = allowance.estimate(C, allowance.load(allowance_path()), task.lane, now())
    except Exception as e:  # noqa: BLE001
        return f"Lane: {task.lane}; allowance unreadable ({e!r})"
    return f"Lane: {task.lane}; {est['why']}"


def lane_of_log(path: Path, text: str = "") -> str | None:
    """Which lane wrote <slug>.lane.log: the last run of that task in state.json, else claude if
    it is stream-json."""
    slug = Path(path).name.split(".lane.log")[0]
    hist = (load_state()["tasks"].get(slug) or {}).get("history") or []
    for h in reversed(hist):
        if h.get("lane"):
            return h["lane"]
    return "claude" if '"session_id"' in text or "rate_limit_event" in text else None


def fallback_lane(task: Task, state: dict, data: dict | None = None) -> str | None:
    """The lane to run on while the task's own lane is limited or held by the allowance plan,
    if config and header allow, and the fallback is neither limited nor held for this task."""
    if task.fields.get("lane-fixed", "").lower() in ("yes", "true", "1"):
        return None
    fb = (C.get("lane_fallback", {"codex": "claude"}) or {}).get(task.lane)
    if not fb or fb == task.lane or fb not in lanes() or lane_limited(state, fb):
        return None
    if allowance_hold(task, state, fb, data):
        return None
    return fb


def is_bugfix(task: Task) -> bool:
    """A bug or error fix by its Kind header (config bugfix_kinds, e.g. Kind: bugfix)."""
    return task.kind in [k.lower() for k in C["bugfix_kinds"]]


def lane_usage() -> dict:
    """.review/<lane_usage_file>: what is known of each lane's allowance ({lane: {used|left,
    reset, at}}). Missing or unreadable: {} = unknown, never 'used up'."""
    name = str(C.get("lane_usage_file") or "")
    if not name:
        return {}
    try:
        data = json.loads((REVIEW / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def lane_busy() -> dict[str, int]:
    """Running tasks per lane, from the slot locks that name a task."""
    out: dict[str, int] = {}
    for lf in REVIEW.glob("runner*.lock"):
        info = read_lock(lf)
        if info and info.get("task") and info.get("lane") and not info.get("merge_only"):  # a merge runs no lane
            out[info["lane"]] = out.get(info["lane"], 0) + 1
    return out


def lane_live(state: dict) -> "lane_pick.Live":
    names = list(lanes())
    return lane_pick.Live(now=now(), lanes=names,
                          limited={l: u for l in names if (u := lane_limited(state, l))},
                          busy=lane_busy(), slots=dict(C.get("lane_slots") or {}),
                          spend_left=spend_left(state) if isinstance(state.get("days"), dict) else None,
                          usage=lane_usage())


def _title_category():
    """exams' title -> work category rules (orchestra/exams/rules.json), or None if unavailable."""
    try:
        from exams.lane_for import category_for
    except Exception:
        return None
    return lambda title: category_for(None, title)


def lane_ask(task: Task) -> "lane_pick.Ask":
    asked = task.fields.get("lane-asked") or task.fields.get("lane", "") or task.lane
    return lane_pick.Ask(slug=task.slug, asked=asked.lower(),
                         work=lane_pick.work_kind(task.fields, task.title, task.kind, C, _title_category()),
                         bugfix=is_bugfix(task), fixed=lane_pick.is_yes(task.fields.get("lane-fixed"), C),
                         avoid=tuple(fix_avoid(task)))


def lane_pick_for(task: Task, state: dict, live=None) -> "lane_pick.Pick":
    """lane_pick's choice for this task, with the allowance plan's word on every lane for it
    (held: conserved or too little left for its weight/model; spend: spending down before a reset)."""
    live = live or lane_live(state)
    held, spend = {}, {}
    try:
        data = allowance.load(allowance_path())
        for lane in live.lanes:
            if not allowance.windows(C, lane) or live.limited.get(lane):
                continue
            why = allowance_hold(task, state, lane, data)
            if why:
                held[lane] = why
            else:
                est = allowance.estimate(C, data, lane, now())
                if est["mode"] == "spend":
                    spend[lane] = est["why"]
    except Exception as e:  # noqa: BLE001 -- a bad allowance file must never stop dispatch
        log(f"allowance: {e!r}; picking without the plan")
    return lane_pick.choose(lane_ask(task), C, dataclasses.replace(live, held=held, spend=spend))


def bugfix_exempt(task: Task) -> bool:
    """A bug fix on bugfix_lane is never held by the allowance plan, only by a LIMITED wait."""
    return is_bugfix(task) and bool(C["bugfix_lane"]) and task.lane == str(C["bugfix_lane"]).lower()


def route(tasks: list[Task], state: dict) -> list[Task]:
    """Each task's lane, picked now by orchestra/lane_pick.py from config and live state: Lane:
    auto is scored over every lane; an explicit Lane: is a strong preference that only leaves for
    the bug-fix lane (bugfix_lane_bonus) or, while it can't run, its lane_fallback hint;
    Lane-Fixed: yes never moves. The header lane is kept as lane-asked; a move off a limited lane
    as lane-from (fallback), any other move off an explicit lane as lane-routed + route-why."""
    live = None
    for t in tasks:
        if "lane-asked" in t.fields:
            continue
        if is_merge_only(t):  # runs no lane: never re-picked (keep_author_lane)
            keep_author_lane(t, state)
            continue
        live = live or lane_live(state)
        asked = t.fields.get("lane", t.lane).lower()
        p = lane_pick_for(t, state, live)
        t.fields["lane-asked"], t.fields["pick-why"] = asked, p.why
        t.pick = p  # the scores, for --dry-run and explain
        if not p.available and lane_pick.is_auto(asked, C):
            t.fields["pick-none"] = p.why
        if not p.lane or p.lane == asked:
            continue
        t.fields["lane"] = t.fields["lane-picked"] = p.lane
        if p.moved == "fallback":
            t.fields["lane-from"] = asked
            gone = next((r["unavailable"] for r in p.scores if r["lane"] == asked), "") or ""
            if gone.startswith(lane_pick.ALLOWANCE_PREFIX):  # held by the plan, not LIMITED
                t.fields["lane-from-why"] = gone[len(lane_pick.ALLOWANCE_PREFIX):]
        elif p.moved == "bugfix":
            t.fields["lane-routed"], t.fields["route-why"] = asked, C["bugfix_route_note"].format(lane=p.lane)
        elif not lane_pick.is_auto(asked, C):
            t.fields["lane-routed"], t.fields["route-why"] = asked, p.why
    return tasks


def author_lane(task: Task, state: dict) -> str | None:
    """The lane that wrote review/<slug>: the lane of the task's last PASS in the state (a
    fallback or re-pick is recorded there as it ran), else its last run on any lane, else its
    Lane-Picked: header (lane_pick_headers), else Lane:. Only configured lanes count, so a
    merge-only's own entries (lane 'runner') never do. None: nothing names one."""
    names = set(lanes())
    hist = ((state.get("tasks") or {}).get(task.slug) or {}).get("history") or []
    runs = [h for h in hist if isinstance(h, dict) and str(h.get("lane") or "").lower() in names]
    passed = [h for h in runs if h.get("result") == "PASS"]
    picked = str((C.get("lane_pick_headers") or {}).get("picked") or "").lower()
    for lane in ([h["lane"] for h in passed[-1:]] + [h["lane"] for h in runs[-1:]]
                 + [task.fields.get(picked) if picked else None, task.fields.get("lane")]):
        if lane and str(lane).lower() in names:
            return str(lane).lower()
    return None


def keep_author_lane(task: Task, state: dict) -> None:
    """A merge-only task in route(): its lane is its author's (author_lane), so the reviewer's
    independence rule excludes the lane that really wrote the change; no pick, so no PICK line
    and no header rewrite. With no author known its header lane stands (Lane: auto excludes none)."""
    picked = str((C.get("lane_pick_headers") or {}).get("picked") or "").lower()
    author = author_lane(task, state)
    task.fields["lane-asked"] = task.fields.get("lane", task.lane).lower()
    task.fields["pick-why"] = C["merge_only_author_why"].format(lane=author or task.lane)
    for k in {"lane-picked", picked} - {""}:  # read from the header; record_pick must not re-record it
        task.fields.pop(k, None)
    if author:
        task.fields["lane"] = author


def slot_lane(task: Task) -> str:
    """Whose slot locks a task dispatches through: its lane's, or merge_only_slot's for a
    merge-only task, which starts no lane and so holds none of a lane's lane_slots."""
    return str(C["merge_only_slot"]) if is_merge_only(task) else task.lane


def record_pick(task: Task) -> None:
    """A dispatched task whose lane was picked (Lane: auto, or moved off its header lane): the
    choice goes in the task file's header (lane_pick_headers), and a PICK line in runner.log."""
    if "lane-picked" not in task.fields:
        return
    why = " ".join(str(task.fields.get("pick-why", "")).split())
    log(f"PICK {task.slug} -> {task.lane}: {why}")
    names = C.get("lane_pick_headers") or {}
    picked, because = names.get("picked"), names.get("why")
    if not picked or not because:
        return
    try:
        with task.path.open(encoding="utf-8", newline="") as f:  # keep its line endings as they are
            text = _without_pick_headers(f.read())
        nl = "\r\n" if "\r\n" in text else "\n"
        lines = text.split(nl)
        at = next((i for i, l in enumerate(lines[:20]) if re.match(r"^Lane:", l, re.I)), None)
        at = at if at is not None else next((i for i, l in enumerate(lines[:20]) if HEADER.match(l)), 0)
        lines[at + 1:at + 1] = [f"{picked}: {task.lane}", f"{because}: {why}"]
        with task.path.open("w", encoding="utf-8", newline="") as f:
            f.write(nl.join(lines))
    except OSError as e:  # the pick still runs; only the record is lost
        log(f"PICK {task.slug}: could not write the header ({e.__class__.__name__})")


# ---------------------------------------------------------------- picking

def header_problem(task: Task) -> str | None:
    """Refuse, don't coerce (Thomas, 9 Oct: tasks with a date line first or no Queue line)."""
    try:
        first = task.path.read_text(encoding="utf-8").lstrip().splitlines()[:1]
    except OSError as e:  # being moved by another tick right now; it is not runnable *this* tick
        return f"file unreadable right now ({e.__class__.__name__}); another tick may be moving it"
    if not first or not first[0].startswith("# "):
        return "first line must be '# <title>'"
    if "queue" not in task.fields:
        return "no Queue: line"
    for key, allowed in VALID.items():
        if key == "kind":  # a bug fix is work, routed to bugfix_lane (config bugfix_kinds)
            allowed = (*allowed, *(k.lower() for k in C["bugfix_kinds"]))
        if key in task.fields and task.fields[key].lower() not in allowed:
            return f"{key.title()}: {task.fields[key]!r} is not one of {'/'.join(allowed)}"
    if task.lane not in lanes() and not lane_pick.is_auto(task.lane, C):
        return f"Lane: {task.lane!r} is not a configured lane"
    try:
        dt.datetime.fromisoformat(task.fields.get("written", ""))
    except ValueError:
        return "Written: is missing or not YYYY-MM-DDTHH:MM"
    return None


def premise_moved(task: Task) -> str | None:
    """A local-team task (one with an admission sidecar in .review/local_team/packets/) whose
    evidence file changed since admission. Each file's first `size` bytes must still hash the
    same (same rule as admission.file_print: appending to a log is fine, editing or truncating
    it is not). Tasks without a sidecar, or a sidecar without evidence_files, aren't checked."""
    side = REVIEW / "local_team" / "packets" / f"{task.slug}.json"
    try:
        files = json.loads(side.read_text(encoding="utf-8")).get("evidence_files") or {}
    except (OSError, ValueError, AttributeError):
        return None
    for rel, fp in sorted(files.items()):
        size, want = int(fp.get("size", 0)), fp.get("sha1")
        try:
            with open(REPO / rel, "rb") as f:
                data = f.read(size)
        except OSError:
            return f"premise moved, re-check: evidence {rel} is gone since admission"
        if len(data) < size or want is None or hashlib.sha1(data).hexdigest() != want:
            return (f"premise moved, re-check: evidence {rel} changed since admission "
                    f"(then delete {side.relative_to(REPO).as_posix()} to release it)")
    return None


def outside_problem(task: Task) -> str | None:
    """Why a task can't run as written: its text asks to write outside the worktree (or the repo
    checkout and lane_extra_write_roots) or names a command guard.py always denies. Those ended
    PARTIAL after a lane had spent allowance. None for a clean task, or with outside_check off."""
    if not C.get("outside_check"):
        return None
    try:
        text = task.path.read_text(encoding="utf-8")
    except OSError:
        return None
    where, _unknown = task_target(task)
    repo = str(where.path) if where is not None else str(REPO)
    allowed = [repo, repo + "-wt", *lane_write_env()["ORCHESTRA_WRITABLE"].split(os.pathsep)]
    bad = outside.outside_problems(text, allowed, C)
    return ("needs Chuen: " + "; ".join(bad) + ". Rewrite it as 'produce a script or list for Chuen to run'.") if bad else None


def unattended_problem(task: Task) -> str | None:
    """A queued task from a non-human source (its From:/Source: header, config
    unattended_source_headers) on a lane that isn't guarded, or with a gate command not of a
    known shape: why it may not run unattended. new_task.create() writes such a task as a
    draft; this catches a file written some other way. None for anyone else's task."""
    source = unattended.task_source(task.fields, C)
    why = unattended.problem(source, task.lane, task.gate_commands, C) if source else None
    return f"not run unattended: {why}. {C.get('unattended_draft_note') or ''}".strip() if why else None


def why_not_runnable(task: Task, state: dict) -> str | None:
    bad = header_problem(task)
    if bad:
        return f"bad header: {bad}"
    block = campaign.dispatch_block(REVIEW)  # Chuen's pause / stop / schedule-off, before anything else
    if block:
        return block
    if not task.auto:
        return "Queue is not auto"
    where, unknown = task_target(task)
    if unknown:  # the tick parks it (park_unknown_repos); never run in the wrong repo
        return unknown
    # This repo's master is red: only bug fixes run. A task in another repo doesn't touch it.
    held = master_health.hold(sys.modules[__name__], task) if where.home else None
    if held:
        return held
    moved = premise_moved(task)
    if moved:
        return moved
    stuck = outside_problem(task)
    if stuck:
        return stuck
    age = now() - dt.datetime.fromisoformat(task.fields["written"])
    if age.days > C["stale_days"]:
        return f"stale: written {age.days} days ago (limit {C['stale_days']}); re-date it if it still holds"
    if not task.gate:
        return "no ## Gate section"
    if task.gate.startswith("<"):
        return "gate is still the template placeholder"
    if not task.gate_commands and not is_merge_only(task):
        # refused before a lane spends allowance: the runner could not check the result anyway
        return "## Gate has no command the runner can run (a ``` block, or a line that is all `inline code`)"
    done = state["done"].get(task.digest)
    if done and now() - dt.datetime.fromisoformat(done) < dt.timedelta(days=C["done_window_days"]):
        return f"this exact task already PASSed on {done}"
    ts = task_state(state, task)
    if ts["attempts"] > C["infra_retries"]:
        return "retry limit reached"
    if ts.get("last_end") and ts.get("last_result") in INFRA:
        if now() < dt.datetime.fromisoformat(ts["last_end"]) + dt.timedelta(minutes=C["backoff_min"]):
            return "waiting before its retry"
    merge = is_merge_only(task)
    if (merge or lane_pick.is_auto(task.lane, C)) and "lane-asked" not in task.fields:
        route([task], state)  # Lane: auto (or merge-only), not routed by the caller: route it now
    if merge:  # starts no lane: no lane's limit or spend cap applies; the reviewer's own do (pick_reviewer)
        if task.kind == "maintenance" and not maintenance_allowed(state):
            return f"maintenance cap ({int(C['maint_share'] * 100)}%) reached today"
        return None
    if task.fields.get("pick-none"):
        return task.fields["pick-none"]
    refused = unattended_problem(task)  # after the pick: the lane it would run on now
    if refused:
        return refused
    avoid = fix_avoid(task)
    if task.lane in avoid:  # a fix round never runs on a lane whose review blocked it
        return C["auto_fix_wait"].format(avoid=", ".join(avoid))
    until = lane_limited(state, task.lane)
    # A routed task already had its fallback considered by the scorer (lane_pick).
    if until and ("lane-asked" in task.fields or not fallback_lane(task, state)):
        return f"lane {task.lane} limited until {until:%H:%M}"
    if not until and "lane-from" not in task.fields and not bugfix_exempt(task):
        held = allowance_hold(task, state)
        # A routed task already had the plan's holds considered by the scorer (lane_pick):
        # fallback_lane() may name a lane lane_pick found unavailable (e.g. over the spend cap).
        if held and ("lane-asked" in task.fields or not fallback_lane(task, state)):
            return held
    if task.lane == "claude":  # its model tier is out of allowance and it may not step down
        wait = model_choice(task, state)["wait"]
        if wait:
            return wait
    if task.kind == "maintenance" and not maintenance_allowed(state):
        return f"maintenance cap ({int(C['maint_share'] * 100)}%) reached today"
    # The cap is Claude Code's cost figure; Codex/Gemini runs aren't priced, so it never blocks them.
    if task.lane not in C["unpriced_lanes"] and spend_left(state) <= 0:
        return f"daily spend cap ${C['daily_spend_cap_usd']:.2f} reached"
    return None


def pick(tasks: list[Task], state: dict, dry_run: bool = False) -> Task | None:
    runnable = [t for t in tasks if why_not_runnable(t, state) is None]
    runnable.sort(key=lambda t: (t.priority != "urgent", t.kind == "maintenance", t.slug))
    if not runnable:
        return None
    try:
        # conflicts.py: hold a candidate whose predicted files overlap a running task's on a hot
        # file (conflict_hot_files) while another candidate exists (2 Nov 2026: six PASSes failed
        # to merge). With nothing running it returns runnable[0] unchanged.
        import conflicts
        return conflicts.pick(runnable, state, quiet=dry_run)
    except Exception as e:  # the predictor must never stop dispatch
        if not dry_run:
            log(f"conflicts: {e!r}; picking in plain order")
        return runnable[0]


# ---------------------------------------------------------------- lock + watchdog

ALIVE_UNVERIFIED = 0  # proc_created(): the process exists but its creation time can't be read


def proc_created(pid: int) -> int | None:
    """The process's creation time (Windows FILETIME ticks; Linux start time in clock ticks),
    ALIVE_UNVERIFIED if it exists but we can't read that, None if no such process is running.
    Never signals it (os.kill would terminate on Windows)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)  # own instance: argtypes stay local
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ALIVE_UNVERIFIED if ctypes.get_last_error() == 5 else None  # 5: exists, not ours
        try:
            code = wintypes.DWORD()
            if k.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
                return None
            t = [wintypes.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
                return ALIVE_UNVERIFIED
            return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
        finally:
            k.CloseHandle(h)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[19])  # field 22: starttime
    except (OSError, IndexError, ValueError):
        pass
    try:
        os.kill(pid, 0)
        return ALIVE_UNVERIFIED
    except ProcessLookupError:
        return None
    except PermissionError:
        return ALIVE_UNVERIFIED


def _alive(pid, created) -> bool:
    """The liveness check: a process with this pid exists AND it is the one the lock names.
    A reused pid (same number, different creation time) is not the old worker. A lock written
    before creation times were recorded (created missing) is judged by the pid alone."""
    got = proc_created(pid)
    if got is None:
        return False
    if not created or got == ALIVE_UNVERIFIED:
        return True
    return got == created


def read_lock(path: Path, tries: int | None = None) -> dict | None:
    """The lock's JSON, or None if it can't be read or parsed (then only the age rule applies).
    A lock being rewritten by its owner is empty or partial for an instant (write_text truncates
    first); a tick scanning the slots at that instant saw no task and dispatched the running task
    again (soak test, seed 1, 3 Nov 2026). So an unreadable lock is re-read a few times, 20 ms
    apart, before it counts as unreadable. (An atomic rename is no better here: on Windows the
    target vanishes for a moment and readers get FileNotFoundError.) Tries and wait: config
    lock_read_tries / lock_read_wait_s (17 Dec 2026: 5 x 20 ms was too short on a busy CI runner,
    test_lock_rewrites_are_never_seen_half_written saw 2 of 51 reads miss the task)."""
    tries = int(tries or C.get("lock_read_tries", 25))
    missing_tries = min(tries, int(C.get("lock_read_missing_tries", 5)))  # a slot with no lock stays cheap
    wait = float(C.get("lock_read_wait_s", 0.02))
    missing = 0
    for i in range(tries):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
            return info if isinstance(info, dict) else None
        except FileNotFoundError:
            missing += 1
            if missing >= missing_tries:
                return None
        except (OSError, ValueError):
            pass
        if i < tries - 1:
            time.sleep(wait)
    return None


def lock_status(info: dict | None) -> str:
    """'unknown' (unparseable / no pid / ours: age rule only), 'live' (owner running),
    'orphan' (owner gone, its lane child still running) or 'dead' (both gone)."""
    if not info or not info.get("pid") or info.get("pid") == os.getpid():
        return "unknown"
    if _alive(info["pid"], info.get("created")):
        return "live"
    if info.get("lane_pid") and _alive(info["lane_pid"], info.get("lane_created")):
        return "orphan"
    return "dead"


def _my_lock(**extra) -> dict:
    return {"pid": os.getpid(), "created": proc_created(os.getpid()), "since": now().isoformat(), **extra}


def take_lock(state: dict) -> bool:
    """Atomic create. A lock whose owner (pid + creation time) is gone is stale at once, unless
    its lane child is still running; an unreadable lock is stale only once it is older than
    the longest possible run."""
    max_age = max(timeout_for(w, state) for w in ("light", "heavy")) + C["tick_watchdog_extra_s"]
    for _ in range(2):
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(_my_lock(), f)
            return True
        except FileExistsError:
            info = read_lock(LOCK_FILE)
            status = lock_status(info)
            if status in ("live", "orphan"):
                return False
            if status == "dead":
                # e.g. Task Scheduler killed the tick when the laptop went onto battery (2 Nov).
                if info.get("task"):
                    # The lock is the only record of that run (its run id, lane, what the main
                    # checkout looked like before). This tick's reconcile() collected every dead
                    # lock it saw; this owner died after that. Deleting the lock here stranded
                    # the task: a PASS merged but never archived stayed in the queue for good, and
                    # a finished lane not yet merged was run again from scratch (soak, 10 Nov 2026:
                    # "worktree soak-2-03 for a queued task that won't run again"). The slot stays
                    # taken until the next tick's reconcile() collects it.
                    log(C["dead_lock_task_log"].format(pid=info["pid"], task=info["task"], lock=LOCK_FILE.name))
                    return False
                log(f"RECONCILE dead owner {info['pid']} for - ({LOCK_FILE.name})")
                unlink_retry(LOCK_FILE)
                continue
            try:
                age = time.time() - LOCK_FILE.stat().st_mtime
            except FileNotFoundError:
                continue
            if age < max_age:
                return False
            log(f"stale lock ({int(age)}s old) removed")
            unlink_retry(LOCK_FILE)
    return False


def write_lock(path: Path, info: dict) -> None:
    """Rewrite a lock in place, in one write. The empty-then-full instant this leaves is covered
    by read_lock()'s re-read; a temp file + os.replace was tried and is worse on Windows (the
    target is briefly absent, and the rename fails outright while a reader has the file open)."""
    path.write_text(json.dumps(info), encoding="utf-8")


def run_id(info: dict | None) -> str:
    """One lane start, named by the slot lock that dispatched it: the dispatching tick's pid and
    the moment it claimed the task. finish() writes it into the history entry, and _collect()
    skips a run whose id is already there, so a finished lane is charged and recorded once."""
    info = info or {}
    if info.get("run"):
        return str(info["run"])
    return f"{info['pid']}@{info['since']}" if info.get("pid") and info.get("since") else ""


def set_lock_task(slug: str, lane: str = "", **extra) -> str:
    """Name the task in this tick's slot lock; returns the run's id (see run_id). `extra`: e.g.
    the lane's timeout, so reconcile() caps a dead lane's charge at it."""
    info = _my_lock(task=slug, lane=lane, **extra)
    info["run"] = run_id(info)
    write_lock(LOCK_FILE, info)
    return info["run"]


def update_lock(**extra) -> None:
    """Add fields (the lane child's pid and creation time) to this tick's lock."""
    info = read_lock(LOCK_FILE)
    if info is not None and info.get("pid") == os.getpid():
        info.update(extra)
        write_lock(LOCK_FILE, info)


def release_lock() -> None:
    unlink_retry(LOCK_FILE)


def start_watchdog(seconds: int) -> threading.Timer:
    def fire():
        log(f"WATCHDOG: tick still running after {seconds}s; exiting so the next tick can run")
        close_all_jobs()  # the lane tree goes with us (os._exit would close the handles anyway)
        release_lock()
        os._exit(3)
    t = threading.Timer(seconds, fire)
    t.daemon = True
    t.start()
    return t


# ---------------------------------------------------------------- git + worktrees

def git(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    # git's output is UTF-8; without saying so, text=True decodes it as the console code page
    # (cp1252 here). A diff with a curly quote (byte 0x9d) then blew up subprocess's reader
    # thread, .stdout came back None, run_reviewer() crashed on len(None) and the tick died
    # silently -- the 2 Nov 2026 incident (reproduced by the soak test on 3 Nov).
    # No cwd: the target repo's main checkout (this repo unless the task names another).
    return subprocess.run(["git", *args], cwd=cwd or target().path, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=C["git_timeout_s"], check=check)


_DIFF_FILES: dict = {}  # (repo, range) -> files; see changed_files()


def forget_changed_files() -> None:
    """Drop changed_files()'s memory: call where a branch or the landing ref may have moved."""
    _DIFF_FILES.clear()


def changed_files(rng: str) -> list[str]:
    """`git diff --name-only <rng>` in the target's main checkout, asked once per range until
    forget_changed_files(): one PASS asked the same `master...branch` four times (risk, the
    touched-files note, the clash check before testing and again under the merge lock). Cleared
    at the start of every tick and of every PASS's after-work, and before integrate() redoes."""
    key = (str(TARGET.path) if TARGET else "", rng)  # TARGET: another repo while its task runs; else the home repo
    if key not in _DIFF_FILES:
        _DIFF_FILES[key] = git("diff", "--name-only", rng, check=False).stdout.split()
    return list(_DIFF_FILES[key])


def is_link(p: Path) -> bool:
    return p.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(p))


def unlink_link(p: Path) -> None:
    """Remove a symlink/junction itself, never what it points at."""
    if is_link(p):
        try:
            os.unlink(p)
        except OSError:
            os.rmdir(p)


def linked_names() -> list[str]:
    """The git-ignored folders linked into a worktree: the venv, plus the repo's config link_dirs."""
    t = target()
    names = [t.venv_dir or str(C["repo_default_venv_dir"]), *getattr(t, "link_dirs", ())]
    return [n for i, n in enumerate(names) if n and n not in names[:i]]


def link_venv(wt: Path) -> None:
    """The venv is git-ignored, so a worktree has none; link the main one in so the
    session and the gate can run .venv\\Scripts\\python.exe. Another repo's: its config venv_dir.
    Its config link_dirs (data a run needs, e.g. scans) are linked the same way (16 Dec 2026:
    MMIA real-scan runs parked because worktrees had no samples/ or .ts-env/)."""
    t = target()
    for name in linked_names():
        src, dst = t.path / name, wt / name
        if not src.exists() or dst.exists():
            continue
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True,
                           timeout=C["git_timeout_s"])
        else:
            os.symlink(src, dst, target_is_directory=True)


def keep_unmerged(branch: str, slug: str, why: str) -> str | None:
    """Before `branch` is deleted or reset: if it has commits not on master, point a ref under
    C["keep_ref_prefix"] at its tip and log it. Returns that ref, or None (no branch, nothing
    unmerged). Raises if the ref can't be written, so the caller never deletes the commits.
    Twice in the week of 2 Nov 2026 a merge-only requeue fell into a fresh worktree whose
    `branch -D` threw away reviewed, unmerged work (time-tasks-2 came back via git fsck)."""
    if not branch or git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode:
        return None
    r = git("rev-list", "--count", f"{target().land_ref}..refs/heads/{branch}", check=False)
    count = r.stdout.strip() if r.returncode == 0 else "?"  # can't tell: keep it anyway
    if count == "0":
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ref, n = f"{C['keep_ref_prefix']}{slug}-{stamp}", 2
    while git("rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0:
        ref, n = f"{C['keep_ref_prefix']}{slug}-{stamp}-{n}", n + 1
    git("update-ref", ref, f"refs/heads/{branch}")
    log(C["keep_ref_log"].format(branch=branch, count=count, ref=ref, why=why))
    return ref


def remove_worktree(wt: Path, branch: str, delete_branch: bool) -> None:
    for name in {str(C["repo_default_venv_dir"]), target().venv_dir, *linked_names()} - {""}:
        unlink_link(wt / name)  # first, so nothing can recurse into the real venv
    r = git("worktree", "remove", "--force", str(wt), check=False)
    if r.returncode != 0:  # not fatal (cleanup), but no longer silent
        log(f"worktree remove failed for {wt} (exit {r.returncode}): {(r.stderr or r.stdout or '').strip()[:300]}")
    if delete_branch:
        keep_unmerged(branch, wt.name, "deleting the branch")
        git("branch", "-D", branch, check=False)


# slug -> the keep ref fresh_worktree saved for this run's old branch; run_lane names it in the
# prompt (C["rerun_keep_note"]) and drops it.
RERUN_KEPT: dict[str, str] = {}


def fresh_worktree(task: Task) -> tuple[Path, str]:
    """Always a clean start: a retry must not build on the failed attempt's mess. Commits on the
    old branch that aren't on master are kept under C["keep_ref_prefix"] first, never deleted,
    and the new branch starts from current master (C["rerun_from_master"]; 13 Nov 2026 six
    re-runs were blocked for unrequested changes their stacked old branches carried). With the
    switch off the lane works on the old branch as it is (still kept first)."""
    branch = f"review/{task.slug}"
    wt = worktrees() / task.slug
    if wt.exists():
        remove_worktree(wt, branch, delete_branch=False)
    git("worktree", "prune", check=False)
    kept = keep_unmerged(branch, task.slug, "a fresh worktree")
    RERUN_KEPT.pop(task.slug, None)
    worktrees().mkdir(parents=True, exist_ok=True)
    exists = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0
    if exists and not C["rerun_from_master"]:
        git("worktree", "add", str(wt), branch)
    else:
        git("branch", "-D", branch, check=False)
        git("worktree", "add", "-b", branch, str(wt), target().land_ref)  # another repo: its landing branch
        if kept:
            RERUN_KEPT[task.slug] = kept
    link_venv(wt)
    return wt, branch


def main_checkout_status() -> set[str]:
    r = git("status", "--porcelain", check=False)
    return {l for l in r.stdout.splitlines() if l.strip() and ".review/" not in l}


# ---------------------------------------------------------------- combined-tree integration
# Two branches can each pass their own gate and still break master together (3 Claude slots
# + Codex at once, 2 Nov 2026). So the runner merges the branch onto *current* master in a
# separate integration worktree, re-runs the gate there, and only then fast-forwards master
# to that exact tested commit (master prompt section 14).

def dirty_clash(branch: str) -> list[str]:
    """Files with uncommitted changes in the main checkout that the branch also touches.
    Chuen's own unrelated edits (e.g. eval/dataset.jsonl) don't block a merge. Another repo
    whose main checkout is not on the landing branch: nothing there is touched by the landing."""
    t = target()
    if t.land_on and default_branch.current_branch(t.path) != t.land_on:
        return []
    dirty = {l[3:].strip().strip('"') for l in
             git("status", "--porcelain", "--untracked-files=no").stdout.splitlines() if l.strip()}
    touched = set(changed_files(f"{t.land_ref}...{branch}"))
    return sorted(dirty & touched)


def run_gated(cmd, wt: Path, log: Path, timeout):
    """run_bounded for a test gate, holding one gate slot (orchestra/gateslots.py): parallel lanes
    finishing together ran six test suites at once and all timed out (17 Dec 2026)."""
    try:
        from orchestra import gateslots
    except ImportError:  # run as a script with orchestra/ on sys.path
        import gateslots
    for k, v in C.get("gate_env", {}).items():  # config "gate_env": e.g. retry a module that failed only under load
        os.environ.setdefault(k, str(v))
    with gateslots.slot(log=lambda m: print(f"{now()} {m}", flush=True)):
        return run_bounded(cmd, wt, log, timeout)


def repo_checks(wt: Path, log_name: str) -> tuple[str, str]:
    """Another repo's own gate (config repos <name>.gate) in the integration tree: what
    run_checks --fast is for this repo. (verdict, detail) like run_gate; 'skipped' if it has none."""
    cmds = target().gate_commands(str(C["repo_python_placeholder"]))
    if not cmds:
        return "skipped", f"repo {target().name} has no gate in config repos"
    gate_log = REPORTS / f"{log_name}.repo.log"
    gate_log.parent.mkdir(parents=True, exist_ok=True)
    gate_log.write_text("", encoding="utf-8")
    for cmd in cmds:
        code, output = run_gated(cmd, wt, gate_log, C["gate_timeout_s"])
        if code is None:
            return "broken", f"`{cmd}` timed out after {C['gate_timeout_s']}s"
        if code in C["broken_gate_codes"]:
            return "broken", f"`{cmd}` exited {code} (no tests found / command not found)"
        if code != 0:
            tail = output.strip().splitlines()[-3:]
            return "fail", f"`{cmd}` exited {code}: {' | '.join(tail)} (full output: {gate_log.name})"
    return "pass", f"repo {target().name} gate: {len(cmds)} command(s) exited 0"


def fast_checks(wt: Path, log_name: str = "fast_checks") -> tuple[str, str]:
    """scripts/run_checks.py --fast in the integration tree, if the script supports it.
    Returns (verdict, detail) like run_gate; 'skipped' when there is nothing to run.
    Output goes to REPORTS/<log_name>.fast.log (run_bounded: the timeout holds).
    Another repo (config repos): its own gate instead (repo_checks)."""
    if not target().home:
        return repo_checks(wt, log_name)
    script = wt / "scripts" / "run_checks.py"
    if not script.exists():
        return "skipped", "no scripts/run_checks.py"
    if "--fast" not in script.read_text(encoding="utf-8", errors="replace"):
        return "skipped", "scripts/run_checks.py has no --fast option"
    venv_py = wt / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    py = str(venv_py) if venv_py.exists() else sys.executable
    fast_log = REPORTS / f"{log_name}.fast.log"
    fast_log.parent.mkdir(parents=True, exist_ok=True)
    fast_log.write_text("", encoding="utf-8")
    code, output = run_gated([py, str(script), "--fast"], wt, fast_log, C["gate_timeout_s"])
    if code is None:
        return "broken", f"run_checks.py --fast timed out after {C['gate_timeout_s']}s"
    if code != 0:
        tail = output.strip().splitlines()[-3:]
        return "fail", f"run_checks.py --fast exited {code}: {' | '.join(tail)} (full output: {fast_log.name})"
    return "pass", "run_checks.py --fast exited 0"


def check_combined(task: Task, wt: Path) -> tuple[bool, list[str]]:
    """The task's gate plus run_checks --fast, in the integration tree. (ok, checks run)."""
    verdict, detail = run_gate(task, wt)
    checks = [f"gate: {verdict}: {detail}"]
    if verdict != "pass":
        return False, checks
    verdict, detail = fast_checks(wt, task.slug)
    checks.append(f"{'run_checks --fast' if target().home else 'repo gate'}: {verdict}: {detail}")
    return verdict in ("pass", "skipped"), checks


def integration_tree(task: Task, base: str, branch: str) -> tuple[Path, str | None, str]:
    """A fresh detached worktree at `base` with `branch` merged in (--no-ff).
    Returns (path, merge commit or None, detail)."""
    wt = worktrees() / f"{task.slug}--integration"
    if wt.exists():
        remove_worktree(wt, "", delete_branch=False)
    git("worktree", "prune", check=False)
    worktrees().mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--detach", str(wt), base)
    link_venv(wt)
    r = git("merge", "--no-ff", "-m", f"orchestra: merge {branch}", branch, cwd=wt, check=False)
    if r.returncode != 0:
        git("merge", "--abort", cwd=wt, check=False)
        return wt, None, "merge conflict; merge by hand"
    return wt, git("rev-parse", "HEAD", cwd=wt).stdout.strip(), "merged in the integration tree"


def merged_already(branch: str) -> str | None:
    """The merge commit of `branch`'s current tip on master's first-parent line, if it is there."""
    for sha in git("rev-list", "--first-parent", "--merges", f"--grep=^orchestra: merge {re.escape(branch)}$",
                   target().land_ref, check=False).stdout.split():
        if git("rev-parse", f"{sha}^2", check=False).stdout.strip() == git("rev-parse", branch, check=False).stdout.strip():
            return sha
    return None


def merge_diff_digest(base: str, commit: str) -> str:
    """A fingerprint of what landing `commit` on `base` changes: equal digests, equal diffs."""
    return hashlib.sha256(git("diff", "--binary", base, commit).stdout.encode("utf-8")).hexdigest()


def _recover_merged(task: Task, branch: str, rec: dict, on_merged) -> str:
    """integrate() when the branch has nothing ahead of master: 'no commits', or, when its merge is
    already on master, record that merge and run `on_merged` (push) -> 'merged'."""
    found = merged_already(branch)
    if not found:
        return "no commits"
    # A tick killed between its fast-forward and its state save (soak test, seed 2, 3 Nov 2026)
    # left the tested merge on master with nothing in state and no push; the recovered run then
    # saw "no commits". Carry on from that merge: record it and push it.
    rec.update(base=git("rev-parse", f"{found}^1").stdout.strip(), commit=found, tries=0,
               checks=["recovered: this merge was already on master (a tick died after its fast-forward); "
                       "its combined-tree checks ran before that fast-forward"])
    log(f"integration {task.slug}: merge {found[:8]} already on master; recovering")
    with _FileLock(REVIEW / "merge.lock", wait=600, stale=900):
        if on_merged:
            on_merged()
    return "merged"


def _off_default_park(task: Task, t) -> str | None:
    """The park outcome when the main checkout is off the default branch (home repo only), else None.
    Another repo names its landing branch, so which branch its checkout is on can't misdirect it."""
    off = default_branch.off_default(REPO, C) if t.home else None
    return default_branch.park_reason(off, task.slug) if off else None


def _clash_outcome(branch: str) -> str | None:
    """The merge-by-hand outcome when the main checkout has uncommitted changes the merge touches."""
    clash = dirty_clash(branch)
    return f"main checkout has uncommitted changes to {', '.join(clash)}; merge by hand" if clash else None


def _never_commit_park(branch: str, t) -> str | None:
    """The park outcome when the branch touches a file its repo never commits (config repos
    never_commit: scan data and the like), refused whatever the gate says; else None."""
    if not t.never_commit:
        return None
    banned = repos.never_commit_hits(changed_files(f"{t.land_ref}...{branch}"),
                                     t.never_commit)
    if not banned:
        return None
    return C["repo_never_commit_park"].format(repo=t.name, files=", ".join(banned[:10]), land_on=t.land_on)


def _refusal_before_testing(task: Task, branch: str, t) -> str | None:
    """Why integrate() must not even build the combined tree, or None. Checked in this order."""
    return _off_default_park(task, t) or _never_commit_park(branch, t) or _clash_outcome(branch)


def _test_and_judge(task: Task, wt: Path, base: str, commit: str | None, detail: str, rec: dict,
                    before_land, judged: str | None) -> tuple[str | None, str | None]:
    """Run the combined-tree checks, then `before_land` unless it already cleared this very diff:
    an approval covers a diff, not a branch (12 Nov 2026 review: a stacked change already on
    master can be reverted there meanwhile, and the rebuilt merge would quietly restore it).
    Returns (stop outcome or None, the diff before_land has cleared)."""
    if commit is None:
        return detail, judged
    ok, rec["checks"] = check_combined(task, wt)
    log(f"integration {task.slug} on {base[:8]}: {'pass' if ok else 'FAIL'}: {'; '.join(rec['checks'])}")
    if not ok:
        return ("parked: the combined tree (this branch merged onto current master "
                f"{base[:8]}) fails: {rec['checks'][-1]}"), judged  # the failing check is the last
    if before_land is None:
        return None, judged
    digest = merge_diff_digest(base, commit)
    if digest == judged:
        return None, judged
    if judged is not None:
        log(f"integration {task.slug}: the rebuilt merge on {base[:8]} changes master "
            f"differently from the one reviewed; judging it again")
    stop = before_land(wt, base, commit)
    return (stop, judged) if stop is not None else (None, digest)


def _land_if_unmoved(task: Task, branch: str, t, base: str, commit: str, rec: dict, on_merged) -> str | None:
    """Under the merge lock (two lanes may finish together), fast-forward master to the tested
    `commit`. None when master moved since `base` (the caller redoes the merge); else the outcome."""
    with _FileLock(REVIEW / "merge.lock", wait=600, stale=900):
        if git("rev-parse", t.land_ref).stdout.strip() != base:
            log(f"integration {task.slug}: {t.land_on or 'master'} moved while testing (was {base[:8]})")
            return None
        # a clash or a branch switch while it was tested
        stop = _clash_outcome(branch) or _off_default_park(task, t)
        if stop:
            return stop
        how = land(commit, base)
        if how is not None:
            return how
        if t.home:
            master_health.after_merge(sys.modules[__name__], commit, rec["checks"])  # tested: no second run
        if on_merged:
            on_merged()
        return "merged"


def integrate(task: Task, branch: str, rec: dict, on_merged=None, before_land=None) -> str:
    """Test branch + current master together, then fast-forward master to that tested commit.
    Fills `rec` (stored in state) with base, commit, checks and tries. Returns the merge
    outcome: 'merged', 'no commits', a merge-by-hand note, or one starting with 'parked:'.
    `on_merged` runs inside the merge lock right after a fast-forward (the aftercare push).
    `before_land(wt, base, commit)` (a merge-only run's reviewer) runs once, in the integration
    tree, only after the merge was clean and its checks passed; a non-None return stops here,
    nothing lands, and that is integrate's outcome (a redo's re-judging: see _test_and_judge)."""
    t = target()  # another repo (config repos): its land_on, not the main checkout's HEAD
    ahead = git("rev-list", "--count", f"{t.land_ref}..{branch}", check=False).stdout.strip()
    if ahead in ("", "0"):
        return _recover_merged(task, branch, rec, on_merged)
    stop = _refusal_before_testing(task, branch, t)
    if stop:
        return stop
    rec["tries"] = 0
    if not t.home:
        rec["repo"] = t.name
        rec["land_on"] = t.land_on
    judged = None  # the diff before_land last cleared, as merge_diff_digest
    for _ in range(2):  # master moved while testing -> redo once, then park
        rec["tries"] += 1
        if rec["tries"] > 1:
            forget_changed_files()  # master moved while testing
        base = git("rev-parse", t.land_ref).stdout.strip()
        rec.update(base=base, commit=None, checks=[])
        try:
            wt, commit, detail = integration_tree(task, base, branch)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            return f"parked: could not build the integration tree: {(getattr(e, 'stderr', '') or str(e)).strip()[:200]}"
        rec["commit"] = commit
        try:
            stop, judged = _test_and_judge(task, wt, base, commit, detail, rec, before_land, judged)
        finally:
            remove_worktree(wt, "", delete_branch=False)
        if stop is not None:
            return stop
        outcome = _land_if_unmoved(task, branch, t, base, commit, rec, on_merged)
        if outcome is not None:
            return outcome
    return "parked: master moved twice, retry" if t.home else C["repo_landing_moved"].format(land_on=t.land_on)


def _same_path(a, b) -> bool:
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return False


def branch_holder(branch: str) -> Path | None:
    """The checkout (main or a worktree) that has `branch` checked out, or None."""
    want, here = f"branch refs/heads/{branch}", None
    for line in git("worktree", "list", "--porcelain", check=False).stdout.splitlines():
        if line.startswith("worktree "):
            here = Path(line[len("worktree "):].strip())
        elif line.strip() == want:
            return here
    return None


def land(commit: str, base: str) -> str | None:
    """Move the target's landing branch from `base` to the tested `commit` (a fast-forward);
    None when done, else the merge outcome to return. This repo: `merge --ff-only` in the main
    checkout. Another repo: the same when its main checkout is on land_on (its files
    follow); if land_on is checked out nowhere, the branch ref is moved only if it still points
    at `base`; checked out in some other worktree, it is left for Chuen."""
    t = target()
    holder = branch_holder(t.land_on) if t.land_on else t.path
    if holder is not None and not _same_path(holder, t.path):
        return C["repo_landing_elsewhere"].format(land_on=t.land_on, where=holder)
    if holder is None:
        r = git("update-ref", "-m", f"orchestra: land {commit[:12]}", t.land_ref, commit, base, check=False)
    else:
        r = git("merge", "--ff-only", commit, check=False)
    if r.returncode != 0:
        return f"fast-forward to the tested merge failed: {(r.stderr or r.stdout).strip()[:200]}; merge by hand"
    return None


# ---------------------------------------------------------------- reviewer lane
# The session that wrote a diff must not be its only reviewer. Risky diffs get a fresh, read-only
# reviewer lane (pick_reviewer, never the author's lane) before integration, or for a merge-only
# run before the fast-forward; its `VERDICT: block` parks the task or starts a fix round.

REVIEW_DIFF_PROMPT = HERE / "review_diff_prompt.md"


def risk(branch: str, rng: str | None = None) -> str | None:
    """Why this branch's diff (vs master) needs a reviewer, or None if it doesn't. `rng` is the
    diff to judge instead of HEAD...branch (a merge-only run: <master>..<tested merge commit>)."""
    rng = rng or f"{target().land_ref}...{branch}"
    files = changed_files(rng)
    pats = C["review_risky_patterns"]
    hits = [f for f in files if any(re.search(p, f) for p in pats)]
    lines = 0
    for row in git("diff", "--numstat", rng, check=False).stdout.splitlines():
        a, d, *_ = row.split("\t") + ["", ""]
        lines += (int(a) if a.isdigit() else 0) + (int(d) if d.isdigit() else 0)
    why = []
    if hits:
        why.append("touches " + ", ".join(hits[:8]) + (" ..." if len(hits) > 8 else ""))
    if lines > int(C["review_max_lines"]):
        why.append(f"{lines} changed lines (over {int(C['review_max_lines'])})")
    return "; ".join(why) or None


def parse_verdict(text: str, *, prompt_bounds: tuple[str, str] | None = None,
                  full: bool = False) -> tuple[str | None, str]:
    """('ok'|'block'|None, reasons) from the reviewer's answer (JSON or plain text). The reasons
    are cut at review_findings_max_chars unless `full` (the automatic fix round reads them all).

    When parsing a process log, pass the invocation's prompt boundaries: echoed input is
    never an answer, even if it contains VERDICT lines or JSON result objects.
    """
    s = text.strip()
    if prompt_bounds:
        begin, end = prompt_bounds
        # Discard the entire echo BEFORE looking for JSON or VERDICT. The last boundary
        # also handles repeated echoes. An echo cut short cannot supply a verdict.
        _echo, ended, answer = s.rpartition(end)
        if begin in answer:
            return None, "incomplete echoed review prompt"
        if ended:
            s = answer.strip()
    # The JSON result can be followed (or preceded) by stray lines, e.g. a failing hook's message
    # (10 Nov: a Coucou SessionEnd error after the JSON made a reviewer "ok" park as "block").
    # Decode the first JSON object that starts a line and ignore whatever trails it.
    starts = ([0] if s.startswith("{") else []) + [i + 1 for i in range(len(s)) if s.startswith("\n{", i)]
    for i in starts:
        try:
            data, _end = json.JSONDecoder().raw_decode(s[i:])
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("result"), str):
            s = data["result"]
            break
    m = re.search(r"^\W*VERDICT:\W*(ok|block)\b(.*)", s, re.I | re.M | re.S)
    if not m:
        return None, s[-500:]
    found = m.group(2).strip()
    return m.group(1).lower(), found if full else found[:int(C["review_findings_max_chars"])]


def author_models(task: Task, state: dict | None) -> list[str]:
    """The models the author lane wrote this change with, as far as known: the task's Model:
    header (else reviewer_model_author_default for the lane: the CLI's own default, when set)
    and the models recorded in its history for that lane."""
    header = task.fields.get("model", "").strip()
    out = [header or str((C.get("reviewer_model_author_default") or {}).get(task.lane) or "")]
    ts = ((state or {}).get("tasks") or {}).get(task.slug) or {}
    out += [str(h.get("model") or "") for h in ts.get("history") or []
            if isinstance(h, dict) and h.get("lane") == task.lane]
    return list(dict.fromkeys(m for m in out if m))


def pick_reviewer(task: Task, state: dict | None = None) -> dict:
    """{lane, argv, why} of the reviewer for this task's change: .review/lanes.json's
    reviewer_override_lane entry if there is one, else the best lane of reviewer_lanes by
    orchestra/lane_pick.py (strengths for reviewer_work, pacing, cost, limits), never the lane
    that wrote the change. An empty argv in reviewer_lanes means reviewer_argv. lane None: no
    independent reviewer can run now (why says which and why not)."""
    name = str(C.get("reviewer_override_lane") or "")
    custom = lanes().get(name) if name else None
    if custom:
        return {"lane": name, "argv": list(custom), "why": f".review/lanes.json {name!r}"}
    table = C.get("reviewer_lanes") or {}
    state = state if state is not None else load_state()
    live = lane_live(state)
    ask = lane_pick.Ask(slug=task.slug, asked="", work=str(C.get("reviewer_work") or ""),
                        author=task.lane)
    pool = [l for l in table if l in live.lanes]
    p = lane_pick.choose(ask, C, live, pool=pool)
    if not p.lane or not p.available:
        # No other lane can review: the author's lane with a model the author didn't run with
        # (reviewer_model_fallback; 13-15 Nov 2026 PASSes parked for hours with codex limited and
        # copilot out of quota until a hand-written lanes.json reviewer unblocked them).
        model, mwhy = lane_pick.model_fallback(task.lane, author_models(task, state), C, live, pool)
        if model is None:
            return {"lane": None, "argv": None, "why": f"{p.why}; {mwhy}"}
        argv = resolve_argv(table[task.lane] or C["reviewer_argv"])
        if not argv:
            return {"lane": None, "argv": None, "why": f"{p.why}; {task.lane} reviewer argv unresolved"}
        extra = (C.get("reviewer_model_argv") or {}).get(task.lane) or []
        argv = list(argv) + [str(a).replace("{model}", model) for a in extra]
        why = f"reviewer: {task.lane} {' '.join(str(a).replace('{model}', model) for a in extra)} ({mwhy}; {p.why})"
        return {"lane": task.lane, "argv": argv, "why": why, "model": model}
    argv = resolve_argv(table[p.lane] or C["reviewer_argv"])
    return {"lane": p.lane, "argv": list(argv) if argv else None, "why": p.why}


def _reviewer_diff(branch: str, base: str | None, head: str | None) -> tuple[str, str]:
    """(base, diff) for the reviewer: base..head for a merge-only run, else the branch from its merge-base."""
    if head:
        base = base or git("rev-parse", target().land_ref, check=False).stdout.strip() or target().land_ref
        diff = git("diff", f"{base}..{head}", check=False).stdout
    else:
        base = git("merge-base", target().land_ref, branch, check=False).stdout.strip() or target().land_ref
        diff = git("diff", f"{base}...{branch}", check=False).stdout
    cut = int(C["review_diff_max_chars"])
    if len(diff) > cut:
        diff = diff[:cut] + f"\n[... diff cut at {cut} chars; run `git diff {base[:12]}...HEAD` for the rest]\n"
    return base, diff


def _reviewer_prompt(task: Task, wt: Path, branch: str, report: Path, why: str,
                     base: str, diff: str) -> tuple[str, tuple[str, str]]:
    """(prompt, the two boundary markers around it)."""
    read = lambda p: p.read_text(encoding="utf-8", errors="replace") if p.exists() else "(none)"
    prompt = REVIEW_DIFF_PROMPT.read_text(encoding="utf-8")
    for k, v in (("TASK", read(task.path)), ("REPORT", read(report)), ("BRANCH", branch),
                 ("BASE", base), ("WHY", why), ("DON", consult.reviewer_section(wt)),
                 ("DIFF", diff)):  # DIFF last: it may contain {{...}}
        prompt = prompt.replace("{{" + k + "}}", v)
    # Fresh boundaries cannot occur in the supplied task/report/Don/diff. Keep the closing
    # boundary AFTER all substitutions so every byte of echoed input stays outside the answer.
    prompt_bounds = (f"<!-- {uuid.uuid4().hex} -->", f"<!-- {uuid.uuid4().hex} -->")
    return f"{prompt_bounds[0]}\n{prompt}\n{prompt_bounds[1]}\n", prompt_bounds


def _run_reviewer_lane(exe: str, argv: list, prompt: str, wt: Path, log_path: Path,
                       timeout: int) -> tuple[bool, int]:
    """Start the reviewer lane on `prompt`, wait up to `timeout`s, kill it if it overruns.
    Returns (timed_out, seconds)."""
    if Path(argv[0]).stem.lower() == "claude":
        (wt / ".review").mkdir(exist_ok=True)
        argv += ["--settings", str(hook_settings(wt))]
    # A reviewer CLI that reads no stdin (agy) gets the prompt as a file in the worktree's .review/
    # (git-ignored, so never part of the diff it reviews); the others keep stdin.
    argv, prompt_file = prompt_into_argv(argv, prompt, wt / ".review", "reviewer")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE" and not k.startswith("CLAUDE_CODE_")
           and k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
    env.update(ORCHESTRA_WORKTREE=str(wt), ORCHESTRA_MAIN=str(target().path), ORCHESTRA_REVIEW="1")
    start = time.time()
    with log_path.open("w", encoding="utf-8") as out:
        proc, _job = spawn_lane([exe, *argv[1:]], cwd=wt, env=env,
                                stdin=subprocess.DEVNULL if prompt_file else subprocess.PIPE, stdout=out,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        if prompt_file is None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            timed_out = True
        close_job(proc)
    return timed_out, int(time.time() - start)


def _reviewer_verdict(meta: dict, log_path: Path, prompt_bounds: tuple, timed_out: bool,
                      timeout: int) -> dict:
    """Turn the reviewer's finished log into the result dict; `meta` (seconds, cost_usd, lane,
    pick) is merged into whichever result is returned."""
    rlane = meta["lane"]
    if timed_out:  # not a judgement on the diff; waits for a --merge-only re-run (another
        # review_timeout_s now would not fit the tick's time budget, see _timeout_ceiling_s)
        return {"verdict": "unavailable", "reasons": f"reviewer timed out after {timeout}s", **meta}
    text = log_path.read_text(encoding="utf-8", errors="replace")
    verdict, findings = parse_verdict(text, prompt_bounds=prompt_bounds, full=True)
    reasons = findings if verdict is None else findings[:int(C["review_findings_max_chars"])]
    if verdict is None and detect_auth(rlane, log_path):
        return {"verdict": "unavailable", "reasons": auth_hit(detect_auth(rlane, log_path), rlane), **meta}
    # The lane's own patterns, then every lane's: on 10 Nov 01:53 claude's "You've hit your 5-hour
    # limit" matched none of claude's, and the PASS was parked as "no VERDICT line".
    hit = verdict is None and (detect_limit(rlane, log_path) or detect_limit(rlane, log_path, any_lane=True))
    if hit:
        # 4 Nov 00:30: the reviewer hit the 5-hour limit and a good PASS was parked as "blocked".
        # 10 Nov 01:53: the reset time was not kept, so nothing waited for it. limited_until is
        # when the message says to come back, else limit_default_min, as for a limited lane.
        until = (parse_limit_until(hit) or period_until(hit)
                 or now() + dt.timedelta(minutes=C["limit_default_min"]))
        return {"verdict": "unavailable", "reasons": f"reviewer {rlane} limited until {until:%Y-%m-%d %H:%M}: {hit}"[:300],
                "limited_until": until.isoformat(), "message": hit[:300], **meta}
    if verdict is None and not reasons.strip():  # no output at all: the review didn't happen
        return {"verdict": "retry", "reasons": "reviewer gave no output", **meta}
    if verdict is None:
        return {"verdict": "block", "reasons": "reviewer gave no VERDICT line: " + reasons[-300:], **meta}
    # answered: the reviewer itself gave this verdict and its findings (not a timeout or a missing
    # VERDICT line); only such a block can get an automatic fix round (auto_fix_round_max).
    # findings: the whole review, uncut, for the fix round's refusal checks and note (12 Nov 2026:
    # a forbidden-area finding past the 2,000-character cut of `reasons` went unseen).
    return {"verdict": verdict, "reasons": reasons, **meta, "answered": True, "findings": findings}


def run_reviewer(task: Task, wt: Path, branch: str, report: Path, why: str, state: dict | None = None,
                 base: str | None = None, head: str | None = None) -> dict:
    """A fresh read-only reviewer lane on the actual diff. Returns {verdict, reasons, seconds,
    cost_usd, lane, pick}. Fails closed: an answer with no verdict or a missing lane is a block.
    The review not happening is not a block: no output at all is 'retry' (_after_pass runs it
    again, review_infra_retries times); no independent reviewer now, a sign-in failure, a usage
    limit (with limited_until, the reset) or a timeout is 'unavailable' (the PASS is kept for
    --merge-only). `base` + `head` (a merge-only run): review exactly base..head, the tested merge
    commit against the master it was built on, instead of the branch against its merge-base."""
    rp = pick_reviewer(task, state)
    rlane = rp["lane"]
    if rp.get("model"):
        log(f"{task.slug}: {rp['why']}"[:500])
    if rlane is None:
        return {"verdict": "unavailable", "reasons": f"no reviewer lane available: {rp['why']}"[:300],
                "seconds": 0, "cost_usd": None, "lane": None, "pick": rp["why"]}
    argv = rp["argv"] or [f"(reviewer {rlane} argv unresolved)"]
    exe = shutil.which(argv[0]) or argv[0]
    if not Path(exe).exists() and not shutil.which(exe):
        return {"verdict": "block", "reasons": f"reviewer lane missing: {argv[0]} not on PATH",
                "seconds": 0, "cost_usd": None, "lane": rlane, "pick": rp["why"]}
    base, diff = _reviewer_diff(branch, base, head)
    prompt, prompt_bounds = _reviewer_prompt(task, wt, branch, report, why, base, diff)
    log_path = REPORTS / f"{task.slug}.review.log"
    timeout = int(C["review_timeout_s"])
    timed_out, seconds = _run_reviewer_lane(exe, argv, prompt, wt, log_path, timeout)
    meta = {"seconds": seconds, "cost_usd": lane_result(log_path).get("cost_usd"), "lane": rlane,
            "pick": rp["why"]}
    return _reviewer_verdict(meta, log_path, prompt_bounds, timed_out, timeout)


# ---------------------------------------------------------------- automatic fix round
# A reviewer block re-queues itself (auto_fix_round_max times) with the findings as the note,
# from the blocked branch's tip, on another lane (11 Nov 2026: every block was being re-queued
# by hand with `requeue.py <slug> --note "<the reviewer's points>"`). The round, the lanes to avoid and
# the base commit travel in the task's own header (auto_fix_*_header), so the count survives
# requeues and only real blocks use a round.

def _field(task: Task, key: str) -> str:
    return str(task.fields.get(str(C[key]).lower(), "") or "").strip()


def fix_round(task: Task) -> int:
    """Which automatic fix round this task is (0: not one)."""
    try:
        return max(0, int(_field(task, "auto_fix_round_header") or 0))
    except ValueError:
        return 0


def fix_avoid(task: Task) -> list[str]:
    """The lanes whose review blocked this task: never its fix round's lane."""
    return [l.strip().lower() for l in _field(task, "auto_fix_avoid_header").split(",") if l.strip()]


def fix_base(task: Task) -> str:
    """The commit a fix round starts from ("" if none)."""
    return _field(task, "auto_fix_base_header")


def _word_start(words) -> re.Pattern:
    """Any of `words` at the start of a word (push matches pushes)."""
    alts = "|".join(re.escape(str(w).lower()) for w in words if str(w).strip())
    return re.compile(r"(?<!\w)(?:" + (alts or r"(?!)") + ")")


def word_hit(text: str, words: list[str]) -> str | None:
    """The first of `words` (config) in `text`, at the start of a word, that its clause doesn't
    negate (clauses by auto_fix_clause_split). A negation (auto_fix_negation_words) excuses a word
    only when it stands at most auto_fix_negation_window words before it and nothing from there to
    the word's end is a safeguard (auto_fix_safeguard_words): "doesn't touch hooks" is a clean
    diff, "does not prevent uploads of vault contents" and "no guard" are findings. Every
    occurrence is checked, so one excused mention doesn't hide another. None: no hit."""
    neg = [re.compile(r"(?<!\w)" + re.escape(str(n).lower()) + r"(?!\w)") for n in C["auto_fix_negation_words"]]
    guard = _word_start(C["auto_fix_safeguard_words"])
    window = int(C["auto_fix_negation_window"])
    for clause in re.split(C["auto_fix_clause_split"], text or "", flags=re.I):
        low = clause.lower()
        for w in words:
            for m in re.finditer(r"(?<!\w)" + re.escape(str(w).lower()) + r"\w*", low):
                ends = [x.end() for n in neg for x in n.finditer(low, 0, m.start())]
                if not ends:
                    return str(w)
                gap = low[max(ends):m.start()]
                if len(re.findall(r"[\w'’-]+", gap)) > window or guard.search(low[max(ends):m.end()]):
                    return str(w)
    return None


def review_findings(rv: dict) -> str:
    """The reviewer's whole findings (run_reviewer's uncut `findings`), else its `reasons`."""
    return str(rv.get("findings") or rv.get("reasons") or "")


def auto_fix_refusal(task: Task, rv: dict, merge_only_run: bool = False) -> str | None:
    """Why this reviewer block gets no automatic fix round (an auto_fix_why_* line), or None."""
    cap, n = int(C["auto_fix_round_max"]), fix_round(task)
    if n >= cap:
        return C["auto_fix_why_cap"].format(n=n, max=cap)
    review = review_findings(rv)
    if not rv.get("answered") or not review.strip():
        return C["auto_fix_why_no_findings"]
    if merge_only_run or is_merge_only(task):
        return C["auto_fix_why_merge_only"]
    # Only the review's own text, all of it: a worker's report correcting its premise is normal work.
    hit = word_hit(review, C["auto_fix_premise_words"])
    if hit:
        return C["auto_fix_why_premise"].format(word=hit)
    hit = word_hit(review, C["auto_fix_forbidden_words"])
    if hit:
        return C["auto_fix_why_forbidden"].format(word=hit)
    avoid = list(dict.fromkeys(fix_avoid(task) + [str(rv.get("lane") or "").lower()]))
    if lane_pick.is_yes(task.fields.get("lane-fixed"), C) and task.lane in avoid:
        return C["auto_fix_why_fixed"].format(lane=task.lane)
    override = str(C.get("reviewer_override_lane") or "")
    if not [l for l in lanes() if l not in avoid and l != override]:
        return C["auto_fix_why_no_lane"].format(avoid=", ".join(a for a in avoid if a))
    return None


def _set_headers(text: str, values: dict[str, str]) -> str:
    """Replace (or add, just under the title) these header lines; parse_task reads lines 1..19."""
    lines = text.replace("\r\n", "\n").rstrip("\n").split("\n")
    at = next((i + 1 for i, l in enumerate(lines) if l.startswith("# ")), 0)
    for name, value in values.items():
        for i, line in enumerate(lines[1:20], start=1):
            m = HEADER.match(line)
            if m and m.group(1).lower() == name.lower():
                lines[i] = f"{name}: {value}"
                break
        else:
            lines.insert(at, f"{name}: {value}")
    return "\n".join(lines) + "\n"


def drop_fix_base(path: Path) -> None:
    """A parked fix round loses its base header, so a manual requeue.py starts fresh."""
    name = str(C["auto_fix_base_header"])
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    pat = re.compile(r"^" + re.escape(name) + r":.*(?:\r?\n|$)", re.M | re.I)
    if pat.search(text):
        path.write_text(pat.sub("", text, count=1), encoding="utf-8")


def auto_fix_requeue(task: Task, ts: dict, entry: dict, rv: dict, branch: str, report: Path,
                     review_text: str) -> None:
    """Rewrite the queued task as fix round n+1 (headers + the findings before ## Gate), keep the
    review and the session's report under .review/reports/, and log one AUTO-FIX line. The task
    stays in the queue; its new text is a new digest, so its attempts start again."""
    n = fix_round(task) + 1
    lane = str(rv.get("lane") or "").lower()
    avoid = list(dict.fromkeys(fix_avoid(task) + ([lane] if lane else [])))
    base = git("rev-parse", f"refs/heads/{branch}", check=False).stdout.strip()
    findings = review_findings(rv).strip()
    first = next((l.strip().lstrip("-*• ").strip() for l in findings.splitlines() if l.strip()), "")
    # Quoted: a finding line can't become a header, a merge-only mark, a ## Gate or a gate command.
    quoted = "\n".join("> " + l for l in findings.replace("\r\n", "\n").split("\n"))
    para = C["auto_fix_paragraph"].format(
        when=now().isoformat(timespec="minutes"), n=n, max=int(C["auto_fix_round_max"]), lane=lane or "?",
        avoid=", ".join(avoid) or "?", branch=branch, base=base[:12] or "?", findings=quoted)
    text = task.path.read_text(encoding="utf-8")
    text = _set_headers(text, {str(C["auto_fix_round_header"]): str(n),
                               str(C["auto_fix_avoid_header"]): ",".join(avoid),
                               str(C["auto_fix_base_header"]): base})
    m = re.search(r"^##\s*Gate\s*$", text, re.M | re.I)
    text = (text[:m.start()] + para + "\n\n" + text[m.start():]) if m else text + "\n" + para + "\n"
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / C["auto_fix_review_name"].format(slug=task.slug, n=n)).write_text(review_text, encoding="utf-8")
    if report.exists():
        os.replace(report, REPORTS / C["auto_fix_report_name"].format(slug=task.slug, n=n))
    tmp = task.path.with_suffix(".autofix.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, task.path)  # the next tick never sees a half-written task
    entry["auto_fix"] = ts["auto_fix"] = {"round": n, "reviewer": lane, "avoid": avoid, "base": base,
                                          "first": first[:300]}
    ts["last_result"] = "AUTO_FIX"
    log(C["auto_fix_log"].format(slug=task.slug, n=n, first=first[:200]))


def fix_round_worktree(task: Task) -> tuple[Path, str]:
    """A fix round's worktree: review/<slug> reset to the task's base commit (the blocked work),
    so a retry of the round starts there too. Newer commits on the branch are kept under
    keep_ref_prefix first. A base that is gone: a fresh worktree, logged."""
    base = fix_base(task)
    if not base or git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}", check=False).returncode:
        log(C["auto_fix_no_base_log"].format(slug=task.slug, base=base or "?"))
        return fresh_worktree(task)
    branch = f"review/{task.slug}"
    wt = worktrees() / task.slug
    if wt.exists():
        remove_worktree(wt, branch, delete_branch=False)
    git("worktree", "prune", check=False)
    tip = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).stdout.strip()
    if tip and tip != git("rev-parse", f"{base}^{{commit}}", check=False).stdout.strip():
        keep_unmerged(branch, task.slug, "a fix round's worktree")
    worktrees().mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "-B", branch, str(wt), base)
    link_venv(wt)
    return wt, branch


# ---------------------------------------------------------------- lanes

def lanes() -> dict:
    cfg = {}
    for name, argv in C["lane_argv"].items():
        argv = resolve_argv(argv)
        if argv:
            cfg[name] = argv
    custom = REVIEW / "lanes.json"
    if custom.exists():
        cfg.update(json.loads(custom.read_text(encoding="utf-8")))
    return cfg


def build_prompt(task_rel: str, report_rel: str) -> str:
    template = PROMPT_FILE.read_text(encoding="utf-8")
    template = re.sub(r"\A---.*?---\s*", "", template, flags=re.S)
    return template.replace("$ARGUMENTS", f"{task_rel} {report_rel}")


def repo_note(task: Task) -> str:
    """For a task in another repo (config repos): which repo, its landing branch, its python and
    what it must never commit (config repo_prompt_note). "" for this repo."""
    t = target()
    if t.home:
        return ""
    return C["repo_prompt_note"].format(
        repo=t.name, about=t.about or t.name, path=t.path, branch=f"review/{task.slug}", land_on=t.land_on,
        python=t.python or "-", never=", ".join(t.never_commit) or "-",
        push=C["repo_prompt_push_on"] if t.push else "")


# ---------------------------------------------------------------- provenance
# Master prompt section 10: prompt templates are versioned assets, so record which version
# produced each result. Every history entry carries prompt_sha (the rendered text actually
# sent), prompt_file_sha (review_prompt.md as committed), base_commit, model, tokens and
# session_id, so "did the new prompt make workers better?" is answerable from state.json
# (status.py --by-prompt). Tokens are telemetry only, never an allowance.

PROVENANCE_KEYS = ("prompt_sha", "prompt_file_sha", "base_commit")


def short_sha(text: str) -> str:
    """First 12 hex of SHA-256 of text, line endings normalised (a CRLF checkout is the same prompt)."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()[:12]


def prompt_file_sha() -> str | None:
    try:
        return short_sha(PROMPT_FILE.read_text(encoding="utf-8"))
    except OSError:
        return None


def run_provenance(wt: Path, prompt: str) -> dict:
    """What a run starts from: the prompt sent, the template it came from, the worktree's commit."""
    r = git("rev-parse", "HEAD", cwd=wt, check=False)
    return {"prompt_sha": short_sha(prompt), "prompt_file_sha": prompt_file_sha(),
            "base_commit": (r.stdout.strip() or None) if r.returncode == 0 else None}


def fmt_tokens(tokens: dict | None) -> str:
    """'tokens in 32 out 32565 cache-read 881350 cache-write 64060', or 'tokens n/a'."""
    if not tokens:
        return "tokens n/a"
    names = (("in", "in"), ("out", "out"), ("cache_read", "cache-read"), ("cache_write", "cache-write"))
    return "tokens " + " ".join(f"{label} {tokens[k] if tokens.get(k) is not None else '?'}" for k, label in names)


def hook_settings(wt: Path) -> Path:
    py = sys.executable.replace("pythonw.exe", "python.exe")
    cmd = f'"{py}" "{GUARD}"'
    settings = {"hooks": {"PreToolUse": [{"matcher": "Write|Edit|MultiEdit|NotebookEdit|Bash",
                                          "hooks": [{"type": "command", "command": cmd, "timeout": 10}]}]}}
    path = wt / ".review" / "settings.json"
    path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    return path


# ---------------------------------------------------------------- process supervision
# Every lane (and reviewer) process runs in a Windows Job Object with KILL_ON_JOB_CLOSE. Only
# this runner holds the job handle (not inheritable), so closing it -- on a timeout, on the
# watchdog's exit, or by Windows when the runner itself dies -- kills every process the lane
# started, including grandchildren whose parent already exited (taskkill /T can't find those:
# it walks parent pids). The child is created suspended, put in the job, then resumed, so it
# can't start anything before it is inside. If the job can't be made, the lane still runs and
# kill_tree() falls back to taskkill /T /F; the lock then has lane_job: null.

CREATE_SUSPENDED = 0x00000004
_JOB_KILL_ON_CLOSE = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
_JOBS: dict[int, tuple[int, str]] = {}  # lane pid -> (job handle, job name), all open jobs
_JOB_SEQ = iter(range(1, 1 << 30))


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # own instance: argtypes stay local
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k


def _job_create(name: str) -> int | None:
    """A new kill-on-close job, or None (logged) if Windows wouldn't make one."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = _kernel32()
    h = k.CreateJobObjectW(None, name)  # default security: the handle is NOT inherited by the lane
    if not h:
        log(f"job object {name}: CreateJobObject failed ({ctypes.get_last_error()}); taskkill fallback")
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: someone else's job, don't use it
        k.CloseHandle(h)
        log(f"job object {name} already exists; taskkill fallback")
        return None
    info = Extended()
    info.BasicLimitInformation.LimitFlags = _JOB_KILL_ON_CLOSE
    if not k.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):  # ExtendedLimitInformation
        log(f"job object {name}: SetInformationJobObject failed ({ctypes.get_last_error()}); taskkill fallback")
        k.CloseHandle(h)
        return None
    return h


def _resume(proc: subprocess.Popen) -> bool:
    """Resume a CREATE_SUSPENDED child. Popen closes the main-thread handle, so this resumes
    the whole process through ntdll's NtResumeProcess (present since XP)."""
    import ctypes
    from ctypes import wintypes
    nt = ctypes.WinDLL("ntdll")
    nt.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    nt.NtResumeProcess.restype = ctypes.c_long
    return nt.NtResumeProcess(int(proc._handle)) == 0


def spawn_lane(argv: list[str], **kw) -> tuple[subprocess.Popen, str | None]:
    """Popen for a lane: its own process group/session and, on Windows, a kill-on-close job.
    Returns (proc, job name or None when there is no job)."""
    if os.name != "nt":
        return subprocess.Popen(argv, start_new_session=True, **kw), None
    name = f"orchestra-lane-{os.getpid()}-{next(_JOB_SEQ)}"
    job = _job_create(name)
    if job is None:
        return subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **kw), None
    k = _kernel32()
    proc = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED, **kw)
    assigned = bool(k.AssignProcessToJobObject(job, int(proc._handle)))
    if not assigned:
        import ctypes
        log(f"job object {name}: AssignProcessToJobObject failed ({ctypes.get_last_error()}); taskkill fallback")
        k.CloseHandle(job)
    if not _resume(proc):
        # A child left suspended would sit there until the timeout; kill it and run it plainly.
        log(f"job object {name}: could not resume the suspended lane; restarting it without a job")
        proc.kill()
        proc.wait()
        if assigned:
            k.CloseHandle(job)
        return subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **kw), None
    if not assigned:
        return proc, None
    _JOBS[proc.pid] = (job, name)
    return proc, name


def close_job(proc: subprocess.Popen) -> bool:
    """Kill everything in proc's job and close it. False if proc has no job."""
    entry = _JOBS.pop(proc.pid, None)
    if entry is None:
        return False
    k = _kernel32()
    k.TerminateJobObject(entry[0], 1)
    k.CloseHandle(entry[0])  # KILL_ON_JOB_CLOSE: this alone would do it too
    return True


def close_all_jobs() -> None:
    """The watchdog's last act before os._exit: take every lane tree this runner owns with it."""
    for pid in list(_JOBS):
        entry = _JOBS.pop(pid, None)
        if entry:
            k = _kernel32()
            k.TerminateJobObject(entry[0], 1)
            k.CloseHandle(entry[0])


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        if close_job(proc):
            return
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                       timeout=C["taskkill_timeout_s"])
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def lane_exe(task: Task) -> tuple[list[str], str, str | None]:
    """(argv, executable, None) for the task's lane, or ([], "", 'LANE_MISSING: ...')."""
    argv = lanes().get(task.lane)
    if not argv:
        return [], "", f"LANE_MISSING: no lane called {task.lane!r}"
    exe = shutil.which(argv[0]) or argv[0]
    if not Path(exe).exists() and not shutil.which(exe):
        return [], "", (f"LANE_MISSING: {argv[0]} not on PATH (which={shutil.which(argv[0])!r}, "
                        f"npm dirs searched={[str(d) for d in npm_dirs()]}, file={__file__})")
    return list(argv), exe, None


def stage_lane_files(task: Task, wt: Path, report: Path) -> Path:
    """Copy the task into <wt>/.review/task.md and clear both report copies; returns the worktree's."""
    local = wt / ".review"
    local.mkdir(exist_ok=True)
    shutil.copyfile(task.path, local / "task.md")
    local_report = local / "report.md"
    local_report.unlink(missing_ok=True)
    # And the main copy: an earlier attempt whose tick died after PASS left its report here
    # (never archived, parked or renamed), and finish() reads whatever is there. On 3 Nov 2026 a
    # session that wrote nothing was logged PASS on the previous attempt's report, then failed
    # the gate in its bare worktree (docs/orchestra_soak.md, bug 10). A lane that writes nothing
    # must be NO_REPORT.
    unlink_retry(report)
    return local_report


def lane_extra_argv(task: Task, wt: Path) -> list[str]:
    """Arguments added after the lane's own argv: the claude lane's hook settings and model."""
    if task.lane != "claude":
        return []
    extra = ["--settings", str(hook_settings(wt))]
    # "Model: fable" (or any alias/id `claude --model` takes) in a task header picks the
    # model for that one task. Chuen, 2 Nov 2026: Fable for really hard tasks, Claude decides.
    # Without one, config claude_model_by_* (9-10 Nov 2026), fixed at dispatch (pick_model).
    model = task.fields["model-chosen"] if "model-chosen" in task.fields else choose_model(task)[0]
    return extra + claude_model.argv(C, model or "")


def lane_env(wt: Path, local: Path) -> dict:
    """The lane's environment: ours minus nested-claude markers and API keys, plus ORCHESTRA_*."""
    # claude -p started from inside another Claude Code session returns nothing unless these
    # are stripped (Thomas's notes); harmless when they aren't set.
    # ANTHROPIC_API_KEY / AUTH_TOKEN would make claude bill the API instead of Chuen's Max plan
    # (his .env holds a key for Denisse's own code); never pass them to a lane (2 Nov 2026).
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE" and not k.startswith("CLAUDE_CODE_")
           and k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
    env.update(ORCHESTRA_TASK=str(local / "task.md"), ORCHESTRA_REPORT=str(local / "report.md"),
               ORCHESTRA_WORKTREE=str(wt), ORCHESTRA_MAIN=str(target().path))
    env.update(lane_write_env())  # extra write roots for the worker only (guard.py)
    return env


def lane_prompt(task: Task, wt: Path) -> str:
    """The prompt sent to the lane: the review prompt, repo note, rerun note and the tutor's opinion."""
    prompt = build_prompt(".review/task.md", ".review/report.md") + repo_note(task)
    kept = RERUN_KEPT.pop(task.slug, None)  # fresh_worktree saved the old branch: say where
    if kept:
        prompt += C["rerun_keep_note"].format(ref=kept)
    # The study tutor's opinion (consult.py): which tasks is config consult_applies (default every
    # task, any lane); the tutor is asked first, `.review/don.md` written in the worktree and named
    # in the prompt; a busy GPU means the notes-only path, and the log line says which. Advisory:
    # a tutor that can't answer is a log line, and the prompt is exactly the one above.
    return prompt + consult.before_lane(task, wt, REPO, log, rule=C)


def feed_and_wait(proc: subprocess.Popen, prompt: str, timeout: int) -> str:
    """Send the prompt on stdin and wait: 'ran', or 'TIMEOUT' after killing the lane's tree."""
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=timeout)
        return "ran"
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.wait(timeout=C["process_exit_wait_timeout_s"])
        except subprocess.TimeoutExpired:
            pass
        return "TIMEOUT"


def run_lane(task: Task, wt: Path, report: Path, timeout: int, prov: dict | None = None) -> tuple[str, int]:
    """Run the lane inside the worktree: the task is copied to <wt>/.review/task.md and the
    lane writes <wt>/.review/report.md, which is then copied to `report`.
    Returns (outcome, seconds); outcome is 'ran', 'TIMEOUT' or 'LANE_MISSING: ...'.
    `prov`, if given, is filled with run_provenance() (also put in the lock for reconcile())."""
    argv, exe, missing = lane_exe(task)
    if missing:
        return missing, 0
    local_report = stage_lane_files(task, wt, report)
    argv += lane_extra_argv(task, wt)
    env = lane_env(wt, local_report.parent)
    prompt = lane_prompt(task, wt)
    argv, _prompt_file = prompt_into_argv(argv, prompt, local_report.parent, "lane")
    p = run_provenance(wt, prompt)
    if prov is not None:
        prov.update(p)
    lane_log = REPORTS / f"{task.slug}.lane.log"
    done_file = REPORTS / f"{task.slug}.lane.done"
    out = lane_log.open("w", encoding="utf-8")
    # Its own Windows Terminal tab (config lane_tabs): a reader of this log, nothing more. The
    # lane itself stays headless below, so the report, timeout, job, cost and hooks are unchanged.
    tab = visible.lane_tab(task, C, log_path=lane_log, done_path=done_file, timeout=timeout,
                           log=log) if tabs_enabled() else "off"
    start = time.time()
    proc, job = spawn_lane([exe, *argv[1:]], cwd=wt, env=env, stdin=subprocess.PIPE,
                           stdout=out, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    # So a later tick can tell an orphaned lane (this runner killed, the child not) from a dead one.
    # lane_job names the kill-on-close job (null: no job, taskkill fallback; orphans then possible).
    update_lock(lane_pid=proc.pid, lane_created=proc_created(proc.pid), lane_since=now().isoformat(),
                lane_job=job, **p)
    outcome = feed_and_wait(proc, prompt, timeout)
    close_job(proc)  # a lane that exited normally may still have left background children in its job
    out.close()
    if local_report.exists():
        shutil.copyfile(local_report, report)
    if tab == "opened":
        visible.lane_tab_done(done_file, outcome, report, log)
    return outcome, int(time.time() - start)


def run_bounded(cmd, cwd: Path, log_path: Path, timeout: float) -> tuple[int | None, str]:
    """Run one check command with a timeout that holds: inside a kill-on-close job
    (spawn_lane), output appended to `log_path`, never a pipe. Returns (exit code, or None if it
    timed out and its whole tree was killed; this command's output, as written to the log).
    subprocess.run(shell=True, capture_output=True, timeout=...) killed only cmd.exe on Windows,
    then waited on pipes the gate's children still held: a 2 s timeout on a 20 s child returned
    after 20.1 s, and runner.log has a gate that ran 30 minutes (audit 10 Nov 2026, O2).
    A str `cmd` runs through the shell, a list without one. The job is in _JOBS while it runs,
    so the tick watchdog's close_all_jobs() takes the gate's tree with it too."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(f"$ {cmd if isinstance(cmd, str) else subprocess.list2cmdline(cmd)}\n")
    start = log_path.stat().st_size
    with log_path.open("ab") as out:
        proc, _job = spawn_lane(cmd, cwd=cwd, shell=isinstance(cmd, str), stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            try:
                proc.wait(timeout=C["process_exit_wait_timeout_s"])
            except subprocess.TimeoutExpired:
                pass
            code = None
        close_job(proc)  # an exited command's background children go too
    with log_path.open("rb") as f:
        f.seek(start)
        output = f.read().decode("utf-8", errors="replace")
    with log_path.open("a", encoding="utf-8") as f:
        f.write(("" if output.endswith("\n") or not output else "\n")
                + (f"(timed out after {timeout}s; process tree killed)\n" if code is None else f"(exit {code})\n")
                + "\n")
    return code, output


def run_gate(task: Task, wt: Path) -> tuple[str, str]:
    """The runner's own check before any merge. Returns (verdict, detail);
    verdict is 'pass', 'fail', 'broken' or 'none'."""
    cmds = task.gate_commands
    if not cmds:
        return "none", "the ## Gate has no ``` command block the runner can run"
    # The whole output is kept: a 3-line tail named the summary, never the module that failed
    # (6 Nov 2026: a merge-only parked twice on "1 fail" with nothing to say which).
    gate_log = REPORTS / f"{task.slug}.gate.log"
    gate_log.parent.mkdir(parents=True, exist_ok=True)
    gate_log.write_text("", encoding="utf-8")
    for cmd in cmds:
        code, output = run_gated(cmd, wt, gate_log, C["gate_timeout_s"])
        if code is None:
            return "broken", f"`{cmd}` timed out after {C['gate_timeout_s']}s"
        if code in C["broken_gate_codes"]:
            return "broken", f"`{cmd}` exited {code} (no tests found / command not found)"
        if code != 0:
            tail = output.strip().splitlines()[-3:]
            return "fail", f"`{cmd}` exited {code}: {' | '.join(tail)} (full output: {gate_log.name})"
    return "pass", f"{len(cmds)} command(s) exited 0"


# ---------------------------------------------------------------- reports

def read_report(report: Path) -> dict:
    if not report.exists():
        return {"result": "NO_REPORT", "human": "none", "note": "no report written", "premise": "not stated"}
    text = report.read_text(encoding="utf-8")
    first = text.lstrip().splitlines()[0] if text.strip() else ""
    m = re.match(r"RESULT:\s*(PASS|PARTIAL|FAIL)\b", first, re.I)
    h = re.search(r"^HUMAN:\s*(.+)$", text, re.M)
    p = re.search(r"^PREMISE:\s*(.+)$", text, re.M)
    return {"result": m.group(1).upper() if m else "FAIL",
            "human": h.group(1).strip() if h else "none",
            "note": "" if m else "first line is not RESULT: PASS|PARTIAL|FAIL",
            "premise": p.group(1).strip() if p else "not stated"}


def lane_tokens(usage) -> dict | None:
    """{in, out, cache_read, cache_write} from claude's `usage`; None when the lane reports
    none (Codex, Gemini, a killed run). A key the usage lacks is None, never 0."""
    if not isinstance(usage, dict) or not usage:
        return None
    pick = lambda k: usage[k] if isinstance(usage.get(k), int) else None
    return {"in": pick("input_tokens"), "out": pick("output_tokens"),
            "cache_read": pick("cache_read_input_tokens"), "cache_write": pick("cache_creation_input_tokens")}


def lane_model(model_usage) -> str | None:
    """The model that did the work: modelUsage's key with the highest cost (then output tokens)."""
    if not isinstance(model_usage, dict) or not model_usage:
        return None
    score = lambda k: ((model_usage[k] or {}).get("costUSD") or 0, (model_usage[k] or {}).get("outputTokens") or 0) \
        if isinstance(model_usage[k], dict) else (0, 0)
    return max(model_usage, key=score)


def lane_result(lane_log: Path) -> dict:
    """claude's --output-format json result: cost, refused tools, model, tokens, session id.
    A run killed by the timeout writes none, so its cost is estimated and the rest is lost."""
    try:
        text = lane_log.read_text(encoding="utf-8", errors="replace").strip()
        # stream-json: one event per line, the result is the last line that parses as JSON with a
        # cost (2 Nov: reading the whole log as one document failed and runs were "estimated" at
        # $289 instead of their real $1.48, which tripped the daily cap).
        data = None
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    cand = json.loads(line)
                except ValueError:
                    continue
                if "total_cost_usd" in cand or cand.get("type") == "result":
                    data = cand
                    break
        if data is None:
            data = json.loads(text if text.startswith("{") else text[text.rfind("\n{") + 1:])
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    denied = []
    for d in data.get("permission_denials") or []:
        name = d.get("tool_name", "?")
        cmd = (d.get("tool_input") or {}).get("command")
        denied.append(f"{name}({cmd.split()[0]})" if name == "Bash" and cmd else name)
    return {"cost_usd": data.get("total_cost_usd"), "denied": denied,
            "model": lane_model(data.get("modelUsage")), "tokens": lane_tokens(data.get("usage")),
            "turns": data.get("num_turns") if isinstance(data.get("num_turns"), int) else None,
            "session_id": data.get("session_id") if isinstance(data.get("session_id"), str) else None}


def provenance_fields(lane: str, prov: dict | None, lane_info: dict) -> dict:
    """The provenance part of a history entry; every key present, null when unknown."""
    prov = prov or {}
    return {**{k: prov.get(k) for k in PROVENANCE_KEYS}, "lane": lane,
            "model": lane_info.get("model"), "tokens": lane_info.get("tokens"),
            "session_id": lane_info.get("session_id")}


def needs_human(human: str) -> bool:
    return human.strip().strip(".").lower() not in ("none", "nothing", "-", "n/a", "")


def move(src: Path, dest_dir: Path, name: str | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / (name or src.name)
    for i in range(20):  # a tick listing the queue may have the file open: Windows then refuses the rename
        if not src.exists():
            break
        try:
            os.replace(src, dest)
            break
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.05)
    return dest


def park(task: Task, reason: str, report: Path | None) -> None:
    if target().home:  # this repo's master record says nothing about another repo's base
        reason += master_health.park_note(sys.modules[__name__], task, report)  # "" unless the base was red
    move(task.path, PARKED)
    if report and report.exists():
        move(report, PARKED, f"{task.slug}.report.md")
    (PARKED / f"{task.slug}.why.txt").write_text(
        f"{now().isoformat()} {reason}\nTo run it again: edit the task, then move it back to .review/queue/.\n",
        encoding="utf-8")
    log(f"PARKED {task.slug}: {reason}")


def charge(state: dict, task: Task, seconds: int, cost: float | None, lane: str | None = None) -> str:
    """Add a lane run's time and cost to today's usage. `lane` overrides task.lane (the reviewer)."""
    u = today_usage(state)
    u["maint_s" if task.kind == "maintenance" else "work_s"] += seconds
    if cost is not None:
        u["cost_usd"] += cost
        u["known_cost_s"] += seconds
        if "known_cost_usd" in u:
            u["known_cost_usd"] += cost
        return f"${cost:.2f}"
    # Unpriced lanes (codex, gemini, copilot) report no cost and run on their own plans: no estimate.
    if (lane or task.lane) not in C["unpriced_lanes"] and seconds:
        # The rate is reported cost over reported minutes. cost_usd also holds earlier estimates, and
        # using it let one estimate inflate the next (11 Nov 2026: ~$98, then ~$558 at 6x the rate).
        # A day recorded before known_cost_usd existed falls back to cost_usd.
        known = u.get("known_cost_usd", u["cost_usd"])
        rate = (known / (u["known_cost_s"] / 60)) if u["known_cost_s"] >= 60 else C["unknown_cost_per_min_usd"]
        est = rate * seconds / 60
        u["cost_usd"] += est
        u["estimated_runs"] += 1
        return f"~${est:.2f} (estimated)"
    return "unknown"


# ---------------------------------------------------------------- tick

def _read_outcome(task: Task, state: dict, report: Path, outcome: str, seconds: int, ran: int, cut) -> dict:
    """The report's verdict (or a synthetic TIMEOUT), with the charge note; a real report's chargeable
    time is recorded as a duration for its weight."""
    if outcome == "TIMEOUT":
        info = {"result": "TIMEOUT", "human": "none", "premise": "not stated", "note": f"killed after {seconds}s"}
    else:
        info = read_report(report)
        if info["result"] != "NO_REPORT":
            state["durations"].setdefault(task.weight, []).append(ran)
    if cut:
        info["note"] = f"{info['note']} (charged {ran}s of {seconds}s: {cut})".lstrip()
    return info


def _no_report_exit(task: Task, state: dict, ts: dict, info: dict, seconds: int, ran: int, spent: str,
                    provenance: dict, run: str, booted: dt.datetime | None) -> str | None:
    """The early return for a lane with no report: lost to a restart, or stopped by a usage limit
    or sign-in problem. None when neither applies and the run is judged normally."""
    if info["result"] == "NO_REPORT" and booted and ts.get("lost_to_restart", 0) < C["lost_to_restart_retries"]:
        return _lost_to_restart(task, ts, booted, seconds, ran, spent, info["note"], provenance, run)
    if info["result"] in ("NO_REPORT", "TIMEOUT"):
        hit = detect_limit(task.lane, REPORTS / f"{task.slug}.lane.log")
        auth = None if hit else detect_auth(task.lane, REPORTS / f"{task.slug}.lane.log")
        if auth:
            hit = auth_hit(auth, task.lane)
        if hit:
            return _limited(task, state, ts, hit, seconds, spent, provenance, run)
    return None


def _history_entry(task: Task, info: dict, seconds: int, spent: str, lane_info: dict, provenance: dict,
                   stray: list, hooks_loaded: bool, left: dict | None, cut, ran: int, run: str) -> dict:
    entry = {"end": now().isoformat(), "result": info["result"], "seconds": seconds, "lane": task.lane,
             "weight": task.weight, "note": info["note"], "premise": info["premise"], "spent": spent,
             "denied": lane_info.get("denied", []), "main_checkout_changed": stray,
             "hooks_loaded": hooks_loaded, **provenance}
    if cut:
        entry["charged_s"] = ran
    if left:
        entry["leftovers"] = left
    if task.fields.get("lane-from"):
        entry["fallback_from"] = task.fields["lane-from"]
    if task.fields.get("lane-picked"):  # lane_pick chose it (Lane: auto, or moved off the header lane)
        entry["lane_asked"], entry["pick_why"] = task.fields.get("lane-asked", ""), task.fields.get("pick-why", "")
    if run:
        entry["run"] = run
    return entry


def _guarded_after_pass(task: Task, state: dict, ts: dict, entry: dict, wt: Path, branch: str, report: Path,
                        stray: list, hooks_loaded: bool) -> str:
    # Everything after the session's PASS runs inside one try, so a runner bug here parks the task
    # with the branch kept and the traceback in runner.log. Uncaught (2 Nov 2026, run_reviewer) it
    # killed the tick with no log line and no state change, so the task was dispatched again while
    # its finished branch still stood -- then hit the retry limit with its PASS never merged.
    progress = {"stage": "gate"}
    forget_changed_files()  # this PASS's branch is final now; earlier answers were about older commits
    try:
        return _after_pass(task, state, ts, entry, wt, branch, report, stray, hooks_loaded, progress)
    except Exception as e:
        stage = progress["stage"]
        log(f"RUNNER CRASHED {task.slug}: {type(e).__name__} during {stage} after the session's PASS: {e}\n"
            + indent(traceback.format_exc()))
        entry["crash"] = f"{stage}: {e!r}"
        ts["last_result"] = "RUNNER_CRASH"
        park(task, f"the runner itself crashed during {stage} after the session's PASS ({e!r}; traceback in "
                   f"runner.log). Branch {branch} kept: fix the runner, then requeue.py {task.slug} --merge-only", report)
        return "RUNNER-CRASHED"


def _guard_refusals(wt: Path) -> list[str]:
    """The reasons the guard hook (orchestra/hooks/guard.py) refused this session's calls, read from
    its <worktree>/.review/hook.log ('<tool> DENY <reason>' lines; config guard_log_deny): distinct,
    in order, at most guard_refusals_max. Empty when there were none or the log can't be read."""
    mark = C.get("guard_log_deny") or ""
    try:
        text = (wt / ".review" / "hook.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found: list[str] = []
    for line in text.splitlines():
        if mark and mark in line:
            tool, why = line.split(mark, 1)
            item = f"{tool.strip()}: {why.strip()}"
            if item not in found:
                found.append(item)
    return found[:max(0, int(C.get("guard_refusals_max", 5)))]


def _manual_followups(task: Task, report: Path, info: dict, entry: dict) -> dict | None:
    """The steps a guard-hook refusal left for Chuen, from the report's marked NOT DONE lines
    (aftercare.refused_followups; config followup_refused_mark), kept in .review/<followups_file>
    for status.py (a later run without any drops the task's entry). Returns aftercare.guard_blocked:
    a PARTIAL whose only blockers were such refusals, unless HUMAN asks Chuen something. Printed,
    never run. Best-effort: a failure here is logged and changes nothing about the result."""
    mark, name = C.get("followup_refused_mark"), C.get("followups_file")
    if not mark or not report.exists():
        return None
    try:
        import aftercare
        text = report.read_text(encoding="utf-8", errors="replace")
        commands = aftercare.refused_followups(text, mark)
        blocked = None if needs_human(info["human"]) else aftercare.guard_blocked(text, mark)
        if name:
            aftercare.write_followups(REVIEW / name, task.slug, commands, now().isoformat(), bool(blocked))
    except Exception as e:  # never let the follow-up list break finish()
        log(f"manual follow-ups failed for {task.slug}: {e!r}")
        return None
    if commands:
        entry["manual_followups"] = commands
        log(f"MANUAL FOLLOW-UP {task.slug}: {' | '.join(commands)}")
    if blocked:
        entry["blocked"] = blocked["message"]
    return blocked


def _record_not_done(task: Task, report: Path, info: dict) -> None:
    """A PARTIAL or TIMEOUT report's NOT DONE items, added to the tracked list (leftovers.record_not_done;
    config not_done_*) from this report's text, before it is parked or set aside. Only records:
    park/retry is decided as before. Best-effort: a failure is logged and changes nothing else."""
    if info["result"] not in (C.get("not_done_results") or ()) or not report.exists():
        return
    try:
        text = report.read_text(encoding="utf-8", errors="replace")
        added = leftovers.record_not_done(REPO, C, task.slug, text, info["result"])
    except Exception as e:  # never let the NOT DONE list break finish()
        log(f"NOT DONE list failed for {task.slug}: {e!r}")
        return
    if added:
        log(f"NOT DONE {task.slug}: {len(added)} item(s) added to {C['not_done_file']}")


def _park_or_retry(task: Task, ts: dict, info: dict, esc, report: Path, refused: list[str] = (),
                   blocked: dict | None = None) -> None:
    """A session that did not PASS: park it (needs Chuen, a re-run won't help, too many attempts)
    or set the report aside as this attempt's and let it be tried again. `refused`: the guard
    hook's refusals (_guard_refusals), named in the park reason so the stop says why. `blocked`
    (_manual_followups): its message, with the exact commands, is the park reason instead."""
    guard = f"; the guard hook refused: {' | '.join(refused)}" if refused else ""
    if needs_human(info["human"]):
        park(task, f"waiting on Chuen: {info['human']}{guard}", report)
    elif blocked and info["result"] == "PARTIAL":
        park(task, f"{blocked['message']}{guard}", report)
    elif info["result"] in ("PARTIAL", "FAIL") and not esc:
        park(task, f"{info['result']}: a blind re-run won't change it (see report){guard}", report)
    elif ts["attempts"] > C["infra_retries"]:
        park(task, f"{info['result']} again after {ts['attempts']} attempts", report)
    elif report.exists():
        os.replace(report, REPORTS / f"{task.slug}.attempt{ts['attempts']}.md")


def finish(task: Task, state: dict, wt: Path, branch: str, outcome: str, seconds: int,
           before_status: set[str] = frozenset(), prov: dict | None = None, run: str = "",
           timeout: int | None = None, booted: dt.datetime | None = None) -> str:
    """`seconds` is wall time since the lane started; only the part it could have run (see
    chargeable_seconds) is charged. `booted`: Windows booted after the lane started (reconcile),
    so a lane with no report died with the restart (lost_to_restart_status)."""
    report = REPORTS / f"{task.slug}.md"
    ts = task_state(state, task)
    lane_info = lane_result(REPORTS / f"{task.slug}.lane.log")
    end = now()
    ran, cut = chargeable_seconds(end - dt.timedelta(seconds=seconds), end,
                                  timeout or timeout_for(task.weight, state), booted)
    spent = charge(state, task, ran, lane_info.get("cost_usd"))
    provenance = provenance_fields(task.lane, prov, lane_info)
    record_allowance_run(task, seconds, lane_info)
    info = _read_outcome(task, state, report, outcome, seconds, ran, cut)
    early = _no_report_exit(task, state, ts, info, seconds, ran, spent, provenance, run, booted)
    if early is not None:
        return early
    left = commit_leftovers(task, wt, report) if info["result"] not in ("NO_REPORT", "TIMEOUT") else None
    stray = sorted(main_checkout_status() - before_status)
    hooks_loaded = task.lane != "claude" or (wt / ".review" / "hook.log").exists()
    entry = _history_entry(task, info, seconds, spent, lane_info, provenance, stray, hooks_loaded, left, cut, ran, run)
    esc = _model_outcome(task, ts, entry, info, report)
    ts["history"].append(entry)
    ts.update(last_end=entry["end"], last_result=info["result"])
    log(f"{info['result']} {task.slug} after {seconds}s (attempt {ts['attempts']}, {spent}) "
        f"prompt {entry['prompt_sha'] or '?'} {fmt_tokens(entry['tokens'])} {info['note']}".rstrip())
    append_ledger_entry(task.slug, task.lane, seconds, ts.get("attempts"),
                       lane_info.get("model"), lane_info.get("tokens"), lane_info.get("cost_usd"))
    refused = _guard_refusals(wt)
    if refused:
        entry["guard_refused"] = refused
        log(f"GUARD REFUSED {task.slug} ({info['result']}): {' | '.join(refused)}")
    blocked = _manual_followups(task, report, info, entry)
    _record_not_done(task, report, info)
    if info["result"] == "PASS":
        return _guarded_after_pass(task, state, ts, entry, wt, branch, report, stray, hooks_loaded)
    _park_or_retry(task, ts, info, esc, report, refused, blocked)
    return info["result"]


def commit_leftovers(task: Task, wt: Path, report: Path) -> dict | None:
    """The lane's uncommitted work, committed on its branch by the runner (orchestra/leftovers.py;
    config leftover_*), before the gate. Logged, noted under ODD in the report, and returned for
    the state entry; None when switched off or there was nothing to commit or skip."""
    if not C["leftover_commit"] or not wt.exists():
        return None
    extra = [*target().never_commit, *(f"{n}/" for n in linked_names())]
    left = leftovers.commit(wt, task.slug, C, extra, C["git_timeout_s"])
    line = leftovers.odd_line(left)
    if not line:
        return None
    log(f"leftovers {task.slug}: {line}")
    leftovers.note_in_report(report, line)
    return left


def _model_outcome(task: Task, ts: dict, entry: dict, info: dict, report: Path) -> str | None:
    """Record the model this run was dispatched with (history model_chosen / model_why), and if
    the result escalates (claude_model_escalate_*), the model the retry runs on, one tier up
    (returned; kept as model_next for model_choice). None off the claude lane or no escalation."""
    run = ts.get("model_run")
    if task.lane != "claude" or not isinstance(run, dict):
        return None
    model = str(run.get("model") or "")
    entry.update(model_chosen=model, model_why=str(run.get("why") or ""))
    if ts["attempts"] > C["infra_retries"] or needs_human(info["human"]):
        return None
    try:
        text = report.read_text(encoding="utf-8", errors="replace") if report.exists() else ""
    except OSError:
        text = ""
    esc = claude_model.escalation(C, model, bool(run.get("pinned")), info["result"], text)
    if esc:
        ts.update(model_next=esc, model_next_why=f"escalated from {model} after {info['result']}")
        entry["escalated_to"] = esc
        log(f"ESCALATE {task.slug}: {model} -> {esc} for the retry (after {info['result']})")
    return esc


def record_allowance_run(task: Task, seconds: int, lane_info: dict) -> None:
    """The run's real usage (tokens, cost, turns where the lane reports them) and any window
    readings its log carries, into the allowance history. Never raises."""
    try:
        text = (REPORTS / f"{task.slug}.lane.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    try:
        allowance.record_run(allowance_path(), C, task.lane, now(), slug=task.slug, weight=task.weight,
                             model=lane_info.get("model") or task.fields.get("model-chosen") or choose_model(task)[0],
                             tokens=lane_info.get("tokens"), cost=lane_info.get("cost_usd"),
                             turns=lane_info.get("turns"), seconds=seconds, log_text=text)
    except Exception as e:  # noqa: BLE001
        log(f"allowance: could not record the run of {task.slug}: {e!r}")


def indent(text: str) -> str:
    """Traceback lines under a log event, indented so line-based readers of runner.log skip them."""
    return "\n".join("    " + l for l in text.rstrip().splitlines())


def _gate_stage(task: Task, entry: dict, wt: Path, branch: str, report: Path, stray: list[str],
                hooks_loaded: bool, park_unmerged: bool) -> str | None:
    """The runner's own gate re-run plus the stray-file and guard-hook checks (all skipped for a
    merge-only run, where integration's combined-tree gate counts). Parks and returns
    "PASS-REJECTED" on any problem; None to carry on."""
    if park_unmerged:
        entry["runner_gate"] = C["merge_only_gate_skipped"].format(branch=branch)
        log(f"runner gate {task.slug}: {entry['runner_gate']}")
        return None
    problems = []
    if stray:
        problems.append(f"files changed in the main checkout during the run: {', '.join(stray)}")
    if not hooks_loaded:
        problems.append("the guard hook never fired, so its limits weren't enforced")
    verdict, detail = run_gate(task, wt)
    entry["runner_gate"] = f"{verdict}: {detail}"
    log(f"runner gate {task.slug}: {verdict}: {detail}")
    if verdict != "pass":
        problems.append(f"runner's own gate check: {verdict}: {detail}")
    if problems:
        park(task, "session said PASS, but " + "; ".join(problems) + f". Branch {branch} kept.", report)
        return "PASS-REJECTED"
    return None


def _run_review(task: Task, state: dict, branch: str, report: Path, rwt: Path, why_risky: str,
                base: str | None, head: str | None) -> dict:
    """Run the reviewer (again on "retry", up to review_infra_retries times) and charge for it."""
    # "retry" (the reviewer printed nothing) is not a verdict: run the reviewer again up to
    # review_infra_retries times, then wait like a reviewer that couldn't run.
    for tries_left in range(int(C["review_infra_retries"]), -1, -1):
        rv = run_reviewer(task, rwt, branch, report, why_risky, state, base=base, head=head)
        rv["spent"] = charge(state, task, rv["seconds"], rv.pop("cost_usd", None), lane=rv.get("lane") or task.lane)
        rv["why"] = why_risky
        log(f"review {task.slug}: {rv['verdict']} by {rv.get('lane') or 'no lane'} after {rv['seconds']}s "
            f"({rv['spent']}); reviewer pick: {rv.get('pick', '')}")
        if rv["verdict"] != "retry" or not tries_left:
            break
        log(f"review {task.slug}: no verdict ({rv['reasons']}); trying again")
    if rv["verdict"] == "retry":
        rv["verdict"] = "unavailable"
    if rv.get("limited_until") and rv.get("lane"):
        # The reviewer lane waits for its reset like a limited task lane: the auto re-queue
        # (and any task routed to that lane) holds off until then.
        state.setdefault("lanes", {})[rv["lane"]] = {"limited_until": rv["limited_until"],
                                                    "since": now().isoformat(), "message": rv.get("message", "")}
    return rv


def _review_diff(task: Task, state: dict, ts: dict, entry: dict, branch: str, report: Path, rwt: Path,
                 rng: str | None = None, base: str | None = None, head: str | None = None) -> dict:
    """Risky diffs get a fresh read-only reviewer; the verdict goes into state."""
    why_risky = risk(branch, rng) if C.get("review_risky", True) else None
    if not why_risky and fix_round(task):
        # A fix round is always reviewed again: a fix that shrinks the diff under the risky line
        # count must not merge the work a reviewer blocked unreviewed (12 Nov 2026 review).
        why_risky = C["auto_fix_review_why"].format(n=fix_round(task))
    if why_risky:
        log(f"review {task.slug}: {why_risky}")
        rv = _run_review(task, state, branch, report, rwt, why_risky, base, head)
    else:
        rv = {"verdict": "skipped", "why": "review_risky is off" if not C.get("review_risky", True)
              else "not risky"}
    # The uncut findings stay out of state (they can be long); _review_stops reads rv.
    ts["review"] = entry["review"] = {k: v for k, v in rv.items() if k != "findings"}
    return rv


def _review_stops(task: Task, ts: dict, entry: dict, rv: dict, branch: str, report: Path,
                  park_unmerged: bool) -> str | None:
    """Park for a reviewer that couldn't run or blocked; the result, or None to carry on."""
    if rv["verdict"] == "unavailable":
        # Not a judgement on the diff: no reviewer could run (none free, sign-in, usage limit,
        # timeout). Keep the PASS for a merge-only re-run once one can.
        # The park text carries review_unavailable_mark: auto_requeue_review_step finds it by that.
        park(task, C["review_unavailable_park"].format(reasons=rv["reasons"][:200], mark=C["review_unavailable_mark"],
                                                       slug=task.slug, branch=branch), report)
        return "REVIEW-UNAVAILABLE"
    if rv["verdict"] == "block":
        review_text = f"# Reviewer: VERDICT: block\nWhy reviewed: {rv['why']}\n\n{review_findings(rv)}\n"
        # An automatic fix round with the findings as the note (up to auto_fix_round_max); a
        # merge-only run, a forbidden area or a wrong premise parks instead (auto_fix_refusal).
        no_fix = auto_fix_refusal(task, rv, park_unmerged)
        if no_fix is None:
            auto_fix_requeue(task, ts, entry, rv, branch, report, review_text)
            return "AUTO-FIX"
        PARKED.mkdir(parents=True, exist_ok=True)
        (PARKED / f"{task.slug}.review.md").write_text(review_text, encoding="utf-8")
        park(task, f"reviewer blocked it ({rv['reasons'].splitlines()[0][:200] if rv['reasons'] else 'no reason'});"
                   f" review in {task.slug}.review.md. Branch {branch} kept."
                   + C["auto_fix_park_note"].format(why=no_fix), report)
        drop_fix_base(PARKED / task.path.name)
        return "REVIEW-BLOCKED"
    return None


def _push_merged(task: Task, state: dict, ts: dict, entry: dict, report: Path, integ: dict,
                 progress: dict) -> None:
    """Runs once master has been fast-forwarded: record the merge, then push (if configured)."""
    # Write the merge down before the push, the archive moves and the worktree removal, which
    # take seconds together. (Mini soak, seed 2, 3 Nov 2026: a tick killed in that window left a
    # merge on master that state never recorded, and with the task already archived the next
    # tick's reconcile had nothing to collect.)
    progress["stage"] = "record"
    ts["merge"] = "merged"
    ts["integration"] = entry["integration"] = integ
    state["done"][task.digest] = now().isoformat()
    save_state(state)
    progress["stage"] = "push"
    refused = push_refused()
    if refused:  # another repo with push off (config repos): never pushed, and said so
        ts["push"] = refused
        log(f"push {task.slug}: {refused}")
    elif C.get("auto_push") and aftercare_on():
        try:
            import aftercare
            pr: dict = {}
            try:
                rep = report.relative_to(REPO).as_posix()
            except ValueError:  # a report outside the repo: name only, never a local path
                rep = f".review/reports/{report.name}"
            ts["push"] = aftercare.push(  # the target repo (aftercare: only its default branch)
                target().path, C, {"slug": task.slug, "title": task.title, "gate": entry.get("runner_gate", ""),
                          "report": rep}, pr)
            if pr:
                ts["pr"] = entry["pr"] = pr
        except Exception as e:  # a push problem must never lose the merge
            ts["push"] = f"push step crashed: {e}"
        log(f"push {task.slug}: {ts['push']}")
    progress["stage"] = "archive"


def _after_integrate(task: Task, state: dict, branch: str, merge: str, touched: set) -> str:
    """conflicts.py: learn title words -> files from a merge; after a merge conflict (or a red
    combined tree where both sides changed the same files) queue one <slug>-merge follow-up.
    This repo only: its file map and follow-up tasks are this repo's (another repo's conflict
    stays a merge by hand). Never loses the merge outcome."""
    try:
        if target().home:
            import conflicts
            merge = conflicts.after_integrate(task, branch, merge, state, touched)
    except Exception as e:  # recovery must never lose the merge outcome
        log(f"conflicts: {e!r}")
    return merge


def _after_pass(task: Task, state: dict, ts: dict, entry: dict, wt: Path, branch: str, report: Path,
                stray: list[str], hooks_loaded: bool, progress: dict, park_unmerged: bool = False) -> str:
    """Gate re-run, reviewer, combined-tree integration, archive (a merge-only run: integration's
    merge and gate, then the reviewer, then the fast-forward). `progress["stage"]` names the
    step under way, for the crash log if one of them raises. `park_unmerged` (a merge-only run):
    a merge that needs doing by hand parks the task instead of archiving it, and the gate is not
    re-run on the branch alone -- it can be days behind master (9 Nov 2026: four re-queues failed a
    test master had fixed), so only integration's combined-tree gate (branch + current master) counts.
    No lane ran, so the stray-file and guard-hook checks don't apply either."""
    rejected = _gate_stage(task, entry, wt, branch, report, stray, hooks_loaded, park_unmerged)
    if rejected:
        return rejected

    # A lane run: the reviewer reads the branch before integration. A merge-only
    # run: integration first, and the reviewer only once the merge is clean and its combined-tree
    # gate passes, on that merge commit against master (11 Nov 2026 18:17: a $1.64 review passed,
    # then the merge conflicted two seconds later). Nothing lands until the reviewer says ok.
    before_land, held = None, {}
    if park_unmerged:
        ts.pop("review", None)  # an older run's verdict is not this one's

        def before_land(iwt: Path, base: str, commit: str) -> str | None:
            progress["stage"] = "review"
            rv = _review_diff(task, state, ts, entry, branch, report, iwt, f"{base}..{commit}", base, commit)
            held["stop"] = _review_stops(task, ts, entry, rv, branch, report, park_unmerged)
            progress["stage"] = "integration"
            return held["stop"]
    else:
        progress["stage"] = "review"
        stopped = _review_stops(task, ts, entry, _review_diff(task, state, ts, entry, branch, report, wt),
                                branch, report, park_unmerged)
        if stopped:
            return stopped

    progress["stage"] = "integration"
    ts.pop("push", None)
    integ: dict = {}
    touched = set(changed_files(f"{target().land_ref}...{branch}"))
    merge = integrate(task, branch, integ, on_merged=lambda: _push_merged(task, state, ts, entry, report, integ, progress),
                      before_land=before_land)
    ts["integration"] = entry["integration"] = integ
    if held.get("stop"):  # the reviewer stopped a clean, green merge: parked already
        log(f"merge {branch}: not landed: {held['stop']}")
        return held["stop"]
    merge = _after_integrate(task, state, branch, merge, touched)
    log(f"merge {branch}: {merge}")
    if merge.startswith("parked:"):
        ts.pop("merge", None)  # the park reason already says it; STATE NOW would list it twice
        park(task, f"integration: {merge[len('parked:'):].strip()}. Master untouched; branch {branch} kept.", report)
        return "INTEGRATION-REJECTED"
    if park_unmerged and merge not in ("merged", "no commits"):
        ts.pop("merge", None)
        park(task, C["merge_only_park"].format(why=f"integration: {merge}", branch=branch), report)
        return "INTEGRATION-REJECTED"
    progress["stage"] = "archive"
    ts["merge"] = merge
    state["done"][task.digest] = now().isoformat()
    _archive_pass(task, wt, branch, report, merge)
    return "PASS"


def push_refused() -> str | None:
    """Why the target's landing branch is never pushed by the runner (another repo with push off
    in config repos: pushing it needs Chuen's explicit yes every time), or None."""
    t = target()
    if t.home or t.push:
        return None
    return C["repo_push_off"].format(repo=t.name, land_on=t.land_on)


def merge_waiting(merge: str) -> bool:
    """Is this state `merge` note a PASS still waiting to be merged (by hand)? "merged by <slug>"
    (conflicts.close_original: a follow-up merged its work) is settled too, and is left as it is."""
    return (bool(merge) and merge not in ("merged", "no commits", C["merge_landed"])
            and not merge.startswith("merged by "))


def branch_landed(branch: str, repo: str = "") -> bool:
    """The branch is gone, or its tip is on the main checkout's HEAD (another repo, `repo` as
    named in config repos: on its land_on): nothing left to merge. A repo no longer in config:
    unknown, so not landed."""
    global TARGET
    other = repos.named(repo, C) if repo else None
    if repo and other is None:
        return False
    if TARGET != other:  # judged in the task's own repo, whichever task this tick is running
        was, TARGET = TARGET, other
        try:
            return branch_landed(branch, repo)
        finally:
            TARGET = was
    if git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode:
        return True
    return git("merge-base", "--is-ancestor", branch, target().land_ref, check=False).returncode == 0


def drop_landed(state: dict) -> list[str]:
    """Every 'PASS not merged' task whose review/<slug> has landed (branch_landed) gets the merge
    note C["merge_landed"], in `state` and in the state file, so the waiting lists (STATE_NOW,
    hot.md) stop listing it. 10 Nov 2026: five branches all on master were still listed as
    "merge conflict; merge by hand". Returns the slugs changed. Deletes no branch or worktree.
    The file is updated under the state lock for just these fields, never by saving `state`
    (a copy a tick may hold, whose save would undo another runner's changes)."""
    found = [slug for slug, ts in sorted((state.get("tasks") or {}).items())
             if merge_waiting(ts.get("merge", "")) and branch_landed(f"review/{slug}", ts.get("repo") or "")]
    if not found:
        return []
    for slug in found:
        state["tasks"][slug]["merge"] = C["merge_landed"]
        log(f"landed {slug}: review/{slug} {C['merge_landed']}; off the waiting list")
    try:
        with _FileLock(REVIEW / "state.lock", wait=60, stale=120):
            fresh = load_state()
            changed = False
            for slug in found:
                fts = fresh["tasks"].get(slug)
                if fts and merge_waiting(fts.get("merge", "")):
                    fts["merge"] = C["merge_landed"]
                    changed = True
            if changed:
                tmp = STATE_FILE.with_suffix(".landed.tmp")
                tmp.write_text(json.dumps(fresh, indent=2), encoding="utf-8")
                _io_retry(lambda: os.replace(tmp, STATE_FILE))
    except Exception as e:  # the list still drops them; the note is written next time
        log(f"landed: state not updated ({e!r})")
    return found


def _archive_pass(task: Task, wt: Path, branch: str, report: Path, merge: str) -> None:
    """A passed task's last step: task file and report to today's archive, worktree removed if merged."""
    day = ARCHIVE / now().date().isoformat()
    move(task.path, day)
    move(report, day, f"{task.slug}.report.md")
    if merge in ("merged", "no commits"):
        remove_worktree(wt, branch, delete_branch=True)


def is_merge_only(task: Task) -> bool:
    """A requeue.py --merge-only task: its body has a line starting with C["merge_only_mark"]."""
    mark = C["merge_only_mark"]
    try:
        text = task.path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(mark) and any(l.lstrip().startswith(mark) for l in text.splitlines())


def merge_only(task: Task, state: dict, ts: dict) -> str:
    """Merge the existing review/<slug> branch -- combined-tree integration, then the reviewer on
    that tested merge, then the fast-forward --
    with no lane run. The branch missing, or a merge that can't run, parks the task: it never
    falls through to a fresh worktree, whose new branch would replace the one to be merged."""
    branch = f"review/{task.slug}"
    report = REPORTS / f"{task.slug}.md"
    entry = {"end": now().isoformat(), "result": "PASS", "seconds": 0, "weight": task.weight,
             "note": "merge-only", "premise": "not stated", "spent": "none", "denied": [],
             "main_checkout_changed": [], "hooks_loaded": True,
             **provenance_fields("runner", None, {})}

    def stop(why: str) -> str:
        entry.update(result="MERGE_ONLY_PARKED", note=why)
        ts["history"].append(entry)
        ts.update(last_end=entry["end"], last_result="MERGE_ONLY_PARKED")
        park(task, C["merge_only_park"].format(why=why, branch=branch), report if report.exists() else None)
        return "MERGE-ONLY-PARKED"

    log(f"MERGE-ONLY {task.slug}: merging the existing {branch}; no lane run")
    if git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode:
        return stop(f"branch {branch} does not exist, so there is nothing to merge; "
                    f"a plain requeue.py {task.slug} redoes the work")
    # Every commit already on master (the work landed another way): nothing to gate or merge.
    # 9 Nov 2026 two such branches were gated anyway, failed on a stale test and were parked.
    # Not when the runner's own merge of this tip is on master: that is a tick killed after its
    # fast-forward, and integrate() records and pushes it.
    if (git("merge-base", "--is-ancestor", branch, target().land_ref, check=False).returncode == 0
            and not merged_already(branch)):
        note = C["merge_only_on_master"].format(branch=branch)
        entry.update(note=note, runner_gate=note)
        ts["history"].append(entry)
        ts.update(last_end=entry["end"], last_result="PASS", merge=C["merge_landed"])
        state["done"][task.digest] = now().isoformat()
        log(f"MERGE-ONLY {task.slug}: {note}; archived")
        REPORTS.mkdir(parents=True, exist_ok=True)
        if not report.exists():
            report.write_text(C["merge_only_report"].format(branch=branch) + f"- {note}\n", encoding="utf-8")
        day = ARCHIVE / now().date().isoformat()
        move(task.path, day)
        move(report, day, f"{task.slug}.report.md")
        return "PASS"
    wt = worktrees() / task.slug
    try:
        if wt.exists():
            remove_worktree(wt, branch, delete_branch=False)
        git("worktree", "prune", check=False)
        worktrees().mkdir(parents=True, exist_ok=True)
        git("worktree", "add", str(wt), branch)  # the branch as it is: no -b, nothing reset
        link_venv(wt)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        return stop(f"could not check out {branch}: {(getattr(e, 'stderr', '') or str(e)).strip()[:200]}")
    REPORTS.mkdir(parents=True, exist_ok=True)
    report.write_text(C["merge_only_report"].format(branch=branch), encoding="utf-8")
    ts["history"].append(entry)
    ts.update(last_end=entry["end"], last_result="PASS")
    progress = {"stage": "gate"}
    forget_changed_files()  # this PASS's branch is final now; earlier answers were about older commits
    try:
        return _after_pass(task, state, ts, entry, wt, branch, report, [], True, progress, park_unmerged=True)
    except Exception as e:
        stage = progress["stage"]
        log(f"RUNNER CRASHED {task.slug}: {type(e).__name__} during merge-only {stage}: {e}\n"
            + indent(traceback.format_exc()))
        entry["crash"] = f"{stage}: {e!r}"
        ts["last_result"] = "RUNNER_CRASH"
        park(task, C["merge_only_park"].format(why=f"the runner crashed during {stage} ({e!r}; traceback in "
                                                   f"runner.log)", branch=branch), report)
        return "RUNNER-CRASHED"


def _dispatch_lock() -> "_FileLock":
    """The one lock under which a tick picks and claims work (dispatch, auto-requeue)."""
    return _FileLock(REVIEW / "dispatch.lock", wait=60, stale=120)


def reviewer_slot_free(lane: str) -> bool:
    """A slot of `lane` (lane_slots, slot locks runner.<lane>[.<n>].lock) that no live or orphaned
    owner holds. An unreadable lock counts as held: take_lock's age rule decides those."""
    for slot in range(1, int((C.get("lane_slots") or {}).get(lane, 1)) + 1):
        lf = REVIEW / (f"runner.{lane}.lock" if slot == 1 else f"runner.{lane}.{slot}.lock")
        if not lf.exists() or lock_status(read_lock(lf)) == "dead":
            return True
    return False


def _parked_at(why_file: Path) -> dt.datetime | None:
    """When park() wrote the why file: its first word."""
    try:
        first = (why_file.read_text(encoding="utf-8", errors="replace").splitlines() or [""])[0]
        return dt.datetime.fromisoformat(first.split(" ", 1)[0])
    except (OSError, ValueError):
        return None


def _find_header(lines: list[str], name: str) -> tuple[int | None, int]:
    """(index of header `name` or None, index of the last header) in the task's whole header block:
    the header/blank lines after the title, up to the first other line. Not capped at parse_task's
    window: the auto-requeue counter is written and read through this one scan, so a task with a
    full window (parse_task reads lines[1:20]) still has its count seen (Codex review, 12 Nov 2026)."""
    last = 0
    for i, line in enumerate(lines[1:], start=1):
        m = HEADER.match(line)
        if m and m.group(1).lower() == name.lower():
            return i, last
        if m:
            last = i
        elif line.strip():
            break
    return None, last


def _header_value(path: Path, name: str) -> str:
    """Header `name` of the task file, read by the same scan _set_header writes with ("" if none)."""
    lines = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").split("\n")
    i, _ = _find_header(lines, name)
    return HEADER.match(lines[i]).group(2) if i is not None else ""


def _set_header(path: Path, name: str, value: str) -> None:
    """Set header `name` in the task's header block (replace it, or add it after the last header)."""
    lines = path.read_text(encoding="utf-8").replace("\r\n", "\n").rstrip("\n").split("\n")
    i, last = _find_header(lines, name)
    if i is not None:
        lines[i] = f"{name}: {value}"
    else:
        lines.insert(last + 1, f"{name}: {value}")
    tmp = path.with_suffix(".header.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def auto_requeue_review_step(state: dict | None = None) -> list[str]:
    """Re-queue merge-only the parked PASSes that parked only because no reviewer could run
    (why file carries review_unavailable_mark, and the state's last review, if recorded, was
    'unavailable'), oldest first, at most auto_requeue_review_max_per_tick, when a reviewer lane
    for that task can run now (pick_reviewer: not limited, has allowance) and has a free slot.
    Never one a reviewer blocked or parked for a gate, integration or merge failure (those park
    texts carry no mark), one parked more than auto_requeue_review_max_age_days ago, or one
    already re-queued auto_requeue_review_max_attempts times (counted in the task's
    auto_requeue_review_header); the last stays parked with auto_requeue_review_gave_up added to
    its reason, which hot.md "Waiting on Chuen" lists. requeue.py's own requeue_merge_only does
    the move. Returns the slugs re-queued. Never raises."""
    try:
        # Under the dispatch lock, like a pick: eligibility (state, slot locks), the attempt count and
        # the move are one step, so two overlapping ticks can't both re-queue a task off the same
        # count, nor re-queue one the other is dispatching (Codex review, 12 Nov 2026).
        with _dispatch_lock():
            return _auto_requeue_review(state)
    except Exception as e:  # noqa: BLE001 -- the auto-requeue must never stop a tick
        log(f"AUTO-REQUEUE failed: {type(e).__name__}: {e}")
        return []


def _auto_requeue_review(state: dict | None) -> list[str]:
    cap = int(C["auto_requeue_review_max_per_tick"])
    mark = str(C["review_unavailable_mark"])
    if cap <= 0 or not mark or not PARKED.is_dir():
        return []
    state = state if state is not None else load_state()
    max_age = dt.timedelta(days=float(C["auto_requeue_review_max_age_days"]))
    max_tries = int(C["auto_requeue_review_max_attempts"])
    header = str(C["auto_requeue_review_header"])
    at = now()
    candidates = []
    for why in PARKED.glob("*.why.txt"):
        slug = why.name[: -len(".why.txt")]
        task_file = PARKED / f"{slug}.md"
        try:
            first = (why.read_text(encoding="utf-8", errors="replace").splitlines() or [""])[0]
        except OSError:
            continue
        if mark not in first or not task_file.exists() or (QUEUE / f"{slug}.md").exists():
            continue
        review = ((state.get("tasks") or {}).get(slug) or {}).get("review") or {}
        if review.get("verdict") not in (None, "unavailable"):
            continue
        when = _parked_at(why)
        if when is None:
            continue
        candidates.append((when, slug, why, task_file, first))
    if not candidates:
        return []
    candidates.sort(key=lambda c: (c[0].replace(tzinfo=None), c[1]))
    done: list[str] = []
    gave_up = False
    running = running_tasks()
    for when, slug, why, task_file, first in candidates:
        if len(done) >= cap:
            break
        if slug in running:
            continue
        try:
            age = at.replace(tzinfo=None) - when.replace(tzinfo=None)
        except (TypeError, ValueError):
            continue
        if age > max_age:
            continue
        task = parse_task(task_file)
        try:
            tries = int(_header_value(task_file, header) or 0)
        except ValueError:
            tries = 0
        if tries >= max_tries:
            note = C["auto_requeue_review_gave_up"].format(n=tries, slug=slug)
            if note not in first:
                lines = why.read_text(encoding="utf-8", errors="replace").splitlines()
                lines[0] = first + note
                why.write_text("\n".join(lines) + "\n", encoding="utf-8")
                log(C["auto_requeue_review_gave_up_log"].format(slug=slug, n=tries))
                gave_up = True
            continue
        task.fields["lane"] = author_lane(task, state) or task.lane  # the reviewer excludes the real author
        rp = pick_reviewer(task, state)
        lane = rp.get("lane")
        if not lane or lane_limited(state, lane) or not reviewer_slot_free(lane):
            continue  # a limited reviewer (even an override one) is waited for, not retried
        _set_header(task_file, header, str(tries + 1))  # count before the move: a refusal still counts
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        sys.modules.setdefault("runner", sys.modules[__name__])  # requeue uses this runner, not a copy
        import requeue
        try:
            requeue.requeue_merge_only(slug, C["auto_requeue_review_note"].format(
                lane=lane, n=tries + 1, max=max_tries))
        except requeue.RequeueError as e:
            log(f"AUTO-REQUEUE {slug}: not re-queued: {e}")
            continue
        log(C["auto_requeue_review_log"].format(slug=slug, lane=lane))
        done.append(slug)
    if gave_up:
        refresh_waiting()
    return done


def refresh_waiting() -> None:
    """hot.md "Waiting on Chuen" regenerated now (the real repo with a vault only). Never raises."""
    vault = Path(os.path.expandvars(os.path.expanduser(C.get("vault_dir", "") or "")))
    if not C.get("vault_dir") or not aftercare_on() or not vault.is_dir():
        return
    try:
        import aftercare
        lines = aftercare.waiting_lines(queue_dir=QUEUE, parked_dir=PARKED, state=load_state(), now=now(),
                                         drop_landed=drop_landed, merge_waiting=merge_waiting) + watchdog_alerts()
        if aftercare.update_waiting(vault, lines):
            log(f"hot.md waiting list updated ({len(lines)} item(s))")
    except Exception as e:  # noqa: BLE001
        log(f"hot.md waiting list failed: {e}")


def _limited(task: Task, state: dict, ts: dict, hit: str, seconds: int, spent: str,
             provenance: dict | None = None, run: str = "") -> str:
    """The lane hit its usage limit: not an attempt. Record when the lane may run again."""
    parsed = parse_limit_until(hit)
    until = (parsed or period_until(hit)
             or now() + dt.timedelta(minutes=C["limit_default_min"]))
    low = claude_model.low_tier(C, hit) if task.lane == "claude" else None
    rec = {"since": now().isoformat(), "message": hit[:300]}
    if low:  # one model tier's allowance (e.g. Opus's weekly limit), not the lane's: the others still run
        state.setdefault("claude_models", {})[claude_model.tier_key(C, low)] = {"low_until": until.isoformat(), **rec}
    else:
        state.setdefault("lanes", {})[task.lane] = {"limited_until": until.isoformat(), **rec}
    # A real reset time, not a sign-in retry guess: learn it. Not for one tier's limit (low): the
    # lane's own windows are untouched by it, and learning it would hold the whole lane.
    if parsed and not low and C["auth_fix_hint"] not in hit:
        try:
            allowance.record_limit(allowance_path(), C, task.lane, now(), parsed, hit)
        except Exception as e:  # noqa: BLE001 -- learning must never cost the LIMITED record
            log(f"allowance: could not record the limit for {task.lane}: {e!r}")
    ts["attempts"] = max(0, ts["attempts"] - 1)
    what = f"model {low} on lane {task.lane}" if low else f"lane {task.lane}"
    note = f"{what} limited until {until:%Y-%m-%d %H:%M}: {hit[:200]}"
    entry = {"end": now().isoformat(), "result": "LIMITED", "seconds": seconds, "lane": task.lane,
             "weight": task.weight, "note": note, "premise": "not stated", "spent": spent,
             **(provenance or provenance_fields(task.lane, None, {}))}
    if run:
        entry["run"] = run
    ts["history"].append(entry)
    ts.update(last_end=entry["end"], last_result="LIMITED")
    log(f"LIMITED {task.slug} lane={task.lane}{f' model={low}' if low else ''} until {until.isoformat(sep=' ', timespec='minutes')}"
        f" (attempt not counted): {hit[:200]}")
    return "LIMITED"


def _lost_to_restart(task: Task, ts: dict, booted: dt.datetime, seconds: int, ran: int, spent: str,
                     note: str, provenance: dict, run: str = "") -> str:
    """The lane died with a Windows restart and left no report: not an attempt, re-run (config
    lost_to_restart_retries times; a further loss is NO_REPORT as usual). No backoff: the
    status is not in INFRA."""
    status = C["lost_to_restart_status"]
    ts["attempts"] = max(0, ts["attempts"] - 1)
    ts["lost_to_restart"] = ts.get("lost_to_restart", 0) + 1
    note = f"lane died with the restart (Windows booted {booted:%Y-%m-%d %H:%M}); {note}".rstrip("; ")
    entry = {"end": now().isoformat(), "result": status, "seconds": seconds, "charged_s": ran,
             "lane": task.lane, "weight": task.weight, "note": note, "premise": "not stated",
             "spent": spent, **provenance}
    if run:
        entry["run"] = run
    ts["history"].append(entry)
    ts.update(last_end=entry["end"], last_result=status)
    log(f"{status} {task.slug} after {seconds}s ({spent}, attempt not counted, re-run "
        f"{ts['lost_to_restart']} of {C['lost_to_restart_retries']}) {note}")
    return status


def tabs_enabled() -> bool:
    """Lane tabs open for the real repo only (tests patch this): a test's temp repo never
    opens a Windows Terminal tab. The switch itself is config lane_tabs."""
    return aftercare_on()


def autopilot_enabled() -> bool:
    """The planner writes tasks for the real repo only (tests patch this). The switch itself
    is config autopilot."""
    return aftercare_on()


def lane_availability(state: dict) -> dict:
    """lane -> None if the planner may give it work now, else why not: limited (LIMITED wait
    or a sign-in failure) or, for a priced lane, the day's spend cap reached."""
    out = {}
    have = lanes()
    for lane in C["autopilot_lanes"]:
        until = lane_limited(state, lane)
        if lane not in have:
            out[lane] = "not configured or not installed"
        elif until:
            out[lane] = f"limited until {until:%H:%M}"
        elif lane not in C["unpriced_lanes"] and spend_left(state) <= 0:
            out[lane] = f"daily spend cap ${C['daily_spend_cap_usd']:.2f} reached"
        else:
            # the allowance plan for a typical planner task (normal priority, light): conserved or too low
            probe = Task(Path(f"{lane}.md"), "", {"lane": lane}, "", "")
            out[lane] = allowance_hold(probe, state, lane)
    return out


def spend_down_lanes(state: dict) -> dict:
    """lane -> (hours to its reset, why) for every planner lane the allowance plan is spending
    down before a reset, so the autopilot gives it the next task."""
    out = {}
    try:
        data = allowance.load(allowance_path())
        for lane in C["autopilot_lanes"]:
            est = allowance.estimate(C, data, lane, now(), lane_limited(state, lane))
            if est["mode"] == "spend":
                out[lane] = ((est["spend_resets"] - now()).total_seconds() / 3600, est["why"])
    except Exception as e:  # noqa: BLE001
        log(f"allowance: {e!r}; the autopilot spreads evenly")
    return out


def busy_files() -> tuple[dict, object]:
    """({slug: files it is predicted to edit}, files_of(text)) from conflicts.py's predictor, so the
    planner never queues two tasks on the same files. Every queued or running task is a key (the
    planner dedupes against the slugs), but only a task that can run (Queue value in config
    autopilot_claiming_queues) or is running claims files: a draft waiting on Chuen has an empty set."""
    import conflicts
    known, m = conflicts.known_files(), conflicts.load_map()
    out = {}
    claiming = {str(q).lower() for q in C.get("autopilot_claiming_queues") or []}
    for t in load_queue():
        try:
            out[t.slug] = conflicts.predict(t, known, m) if t.fields.get("queue", "").lower() in claiming else set()
        except Exception:  # noqa: BLE001 -- one unreadable task must not stop the planner
            continue
    for slug in running_tasks():
        out[slug] = out.get(slug, set()) | conflicts.worktree_files(slug)
    return out, (lambda text: conflicts.paths_in_text(text, known))


def autopilot_step(state: dict, classify=None, power_status=None) -> list:
    """When the queue has had no runnable Queue: auto task for config autopilot_empty_ticks
    ticks in a row (queue_idle), let the planner (atrium/autopilot.py) write the next ones.
    Every decision it takes is one runner.log line; a refill that wrote tasks is one REFILL
    line (autopilot_refill_log). Never raises."""
    try:
        with _FileLock(REVIEW / "autopilot.lock", wait=0, stale=int(C["autopilot_lock_stale_s"])):
            return _autopilot_step(state, classify, power_status)
    except TimeoutError:
        return []  # another tick is planning right now
    except Exception as e:  # noqa: BLE001 -- the planner must never stop a tick
        log(f"AUTOPILOT failed: {type(e).__name__}: {e}")
        return []


def watchdog_alerts() -> list:
    """The watchdog's current alert lines, for hot.md "Waiting on Chuen" (orchestra/watchdog.py)."""
    try:
        import watchdog
        return watchdog.current(REVIEW, C["watchdog"])
    except Exception:  # noqa: BLE001 -- never break the waiting list
        return []


def watchdog_step(state: dict | None) -> list:
    """Record this tick for the watchdog (orchestra/watchdog.py). state None = game mode: the queue is not
    read. When a condition starts or ends outside game mode, hot.md "Waiting on Chuen" is regenerated at once
    (not every tick: the hours in the text change, the vault commit should not). Never raises."""
    try:
        import watchdog
        cfg = C["watchdog"]
        before = watchdog.load(REVIEW, cfg).get("alert_keys")
        gm = gamemode.status(REVIEW)
        ctl = campaign.load_control(REVIEW)
        lines = watchdog.step(REVIEW, cfg, dt.datetime.now(dt.timezone.utc),
                              no_work=None if state is None else queue_idle(state),
                              paused_since=ctl.get("paused_at") if ctl.get("paused") else None,
                              game_mode_since=gm.get("since") if gm.get("on") else None, log=log)
        if state is not None and watchdog.load(REVIEW, cfg).get("alert_keys") != before:  # a condition began or ended
            update_waiting_now()
        return lines
    except Exception as e:  # noqa: BLE001
        log(f"WATCHDOG step failed: {type(e).__name__}: {e}")
        return []


def update_waiting_now() -> None:
    """Regenerate hot.md "Waiting on Chuen" outside a task's end (the watchdog's alerts changed)."""
    vault = Path(os.path.expandvars(os.path.expanduser(C.get("vault_dir", "") or "")))
    if not C.get("vault_dir") or not aftercare_on() or not vault.is_dir():
        return
    try:
        import aftercare
        lines = aftercare.waiting_lines(queue_dir=QUEUE, parked_dir=PARKED, state=load_state(), now=now(),
                                         drop_landed=drop_landed, merge_waiting=merge_waiting) + watchdog_alerts()
        if aftercare.update_waiting(vault, lines):
            log(f"hot.md waiting list updated ({len(lines)} item(s))")
    except Exception as e:  # noqa: BLE001
        log(f"hot.md waiting list failed: {e}")


def queue_idle(state: dict) -> bool:
    """No queued Queue: auto task can run now and none is running: what the planner waits for
    (config autopilot_empty_ticks ticks of it). A queued auto task that can't run (stale, at its
    retry limit, lane limited, ...) doesn't count, so it can't keep the planner off for good."""
    running = running_tasks()
    for t in route(load_queue(), state):
        if t.auto and (t.slug in running or why_not_runnable(t, state) is None):
            return False
    return not running


def planner_idle(state: dict, available: dict) -> bool:
    """A tick the planner counts as idle. With config autopilot_idle_when_slot_free (task
    2026-12-16T0001; 15 Dec 23:00-23:58 every slot sat idle with allowance left): no queued
    Queue: auto task can run now and a planner lane with allowance (`available` None) has a free
    slot (lane_slots), whatever else runs. Off: queue_idle (nothing runnable, nothing running)."""
    if not C["autopilot_idle_when_slot_free"]:
        return queue_idle(state)
    running = running_tasks()
    for t in route(load_queue(), state):
        if t.auto and t.slug not in running and why_not_runnable(t, state) is None:
            return False
    free = [l for l in C["autopilot_lanes"] if available.get(l, "unknown") is None]
    if not free:  # no lane with allowance: same as queue_idle, so the refill logs that reason once
        return not running
    busy, slots = lane_busy(), dict(C.get("lane_slots") or {})
    return any(busy.get(l, 0) < int(slots.get(l, 1)) for l in free)


def _autopilot_step(state: dict, classify=None, power_status=None) -> list:
    if str(HERE.parent) not in sys.path:
        sys.path.insert(0, str(HERE.parent))
    from atrium import autopilot
    available = lane_availability(state)
    idle = planner_idle(state, available)
    ticks = autopilot.idle_ticks(REVIEW, idle)
    since = autopilot.idle_since(REVIEW, idle, now())
    if not idle or ticks < int(C["autopilot_empty_ticks"]):
        return []
    # Idle with allowance for autopilot_idle_minutes: the refill must give runnable work or say why per source.
    must = since is not None and now() - since >= dt.timedelta(minutes=float(C["autopilot_idle_minutes"]))
    import power
    vault = Path(os.path.expandvars(os.path.expanduser(C.get("vault_dir", "") or "")))
    vault = vault if C.get("vault_dir") and vault.is_dir() else None
    files, files_of = busy_files()
    made = autopilot.refill(
        cfg=C, review=REVIEW, repo=REPO, vault=vault, state=state, available=available,
        power=(power_status or power.power_status)(), busy=files, files_of=files_of, log=log,
        classify=classify, at=now(), prefer=spend_down_lanes(state), must=must)
    if made:  # the next refill waits for autopilot_empty_ticks idle ticks again
        autopilot.idle_ticks(REVIEW, True, reset=True)
        save_state(state)  # the maintenance source's day marks must survive a tick that dispatches nothing
    if made and vault and aftercare_on():  # a new draft is listed in hot.md "Waiting on Chuen"
        import aftercare
        lines = aftercare.waiting_lines(queue_dir=QUEUE, parked_dir=PARKED, state=load_state(), now=now(),
                                         drop_landed=drop_landed, merge_waiting=merge_waiting) + watchdog_alerts()
        if aftercare.update_waiting(vault, lines):
            log(f"hot.md waiting list updated ({len(lines)} item(s))")
    return made


def plan_item_line(task: Task, ts: dict, result: str) -> str:
    """For a merged PASS of a task made from a project-plan item (its plan_item_header line):
    config plan_item_vault_line naming the item, so the next tidy ticks it. The runner never
    writes the plan note itself (vault writes are Chuen's and aftercare's). Else ""."""
    item = task.fields.get(str(C.get("plan_item_header") or "").lower(), "").strip() if C.get("plan_item_header") else ""
    if not item or result != "PASS" or ts.get("merge") != "merged":
        return ""
    integ = ts.get("integration") or {}
    return C["plan_item_vault_line"].format(item=item, land_on=integ.get("land_on") or C.get("default_branch") or "")


def idea_tick(vault: Path, task: Task, ts: dict, result: str) -> bool:
    """A merged PASS: tick its line under "Turned into tasks" in the ideas note, if the autopilot moved
    one there when it picked the idea (atrium/autopilot_ideas.py tick, config autopilot_ideas_home).
    Under the vault lock. Never raises; True when a line was ticked."""
    if result != "PASS" or ts.get("merge") != "merged" or not (C.get("autopilot_ideas_home") or {}).get("on"):
        return False
    try:
        if str(HERE.parent) not in sys.path:
            sys.path.insert(0, str(HERE.parent))
        from atrium import autopilot_ideas
        if autopilot_ideas.tick(vault, task.slug, C, review=REVIEW):
            log(f"ticked {task.slug} in {C['autopilot_inbox_note']}")
            return True
    except Exception as e:  # noqa: BLE001 -- the ideas note must never break the runner
        log(f"idea tick failed for {task.slug}: {e}")
    return False


def write_vault_note(task: Task, ts: dict, result: str) -> None:
    """One section per finished task in <vault>/Calendar/Orchestra/<date>.md (Chuen, 2 Nov 2026)."""
    vault = Path(os.path.expandvars(os.path.expanduser(C.get("vault_dir", ""))))
    if not C.get("vault_dir") or not aftercare_on() or not vault.is_dir():
        return
    try:
        import aftercare
        h = ts["history"][-1] if ts.get("history") else {}
        day = ARCHIVE / now().date().isoformat()
        where = day if result == "PASS" else PARKED
        task_file = where / f"{task.slug}.md"
        report_file = where / f"{task.slug}.report.md"
        why_file = PARKED / f"{task.slug}.why.txt"
        why = ""
        if result == "LIMITED":
            why = h.get("note", "")
        elif result != "PASS" and why_file.exists():
            why = why_file.read_text(encoding="utf-8").splitlines()[0].split(" ", 1)[-1]
        lane = task.lane
        if task.fields.get("lane-from"):
            lane += f" (fallback: lane {task.fields['lane-from']} was limited)"
        read = lambda p: p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
        task_text = read(task_file) or read(task.path)
        title = (task_text.splitlines() or [task.slug])[0].lstrip("# ").strip() or task.slug
        aftercare.vault_note(
            vault, slug=task.slug, title=title, result=result, lane=lane,
            seconds=h.get("seconds", 0), spent=h.get("spent", "?"), merge=ts.get("merge", "") if result == "PASS" else "",
            pushed=ts.get("push", "") if result == "PASS" else "", why=why, task_text=task_text,
            report_text=read(report_file),
            report_path=str(report_file.relative_to(REPO)) if report_file.exists() else "",
            prompt=h.get("prompt_sha") or "", tokens=h.get("tokens"), plan_item=plan_item_line(task, ts, result))
    except Exception as e:  # the vault note must never break the runner
        log(f"vault note failed for {task.slug}: {e}")
    idea_tick(vault, task, ts, result)
    try:  # hot.md "Waiting on Chuen": Orchestra's own block, regenerated after every task
        import aftercare
        lines = aftercare.waiting_lines(queue_dir=QUEUE, parked_dir=PARKED, state=load_state(), now=now(),
                                         drop_landed=drop_landed, merge_waiting=merge_waiting) + watchdog_alerts()
        if aftercare.update_waiting(vault, lines):
            log(f"hot.md waiting list updated ({len(lines)} item(s))")
    except Exception as e:  # nor must the waiting list
        log(f"hot.md waiting list failed after {task.slug}: {e}")


def park_unknown_repos(skip=()) -> list[str]:
    """Park every queued Queue: auto task whose Repo: header names no repo in config repos, with
    the reason (config repo_unknown_why): it must never run in this repo instead. Returns the
    slugs parked. Under the dispatch lock, so two ticks don't both park one task."""
    out = []
    try:
        if not any(t.auto and task_target(t)[1] for t in load_queue()):
            return out  # the usual case: no lock taken
        with _dispatch_lock():
            running = running_tasks()
            for task in load_queue():
                if not task.auto or task.slug in running or task.slug in skip:
                    continue
                _t, why = task_target(task)
                if why:
                    park(task, f"not run: {why}", None)
                    out.append(task.slug)
    except TimeoutError:
        pass
    except Exception as e:  # noqa: BLE001 -- never stop a tick
        log(f"unknown-repo check failed: {e!r}")
    return out


def reconcile(state: dict) -> dict:
    """Before dispatching: collect what a killed tick left behind (2 Nov 2026: on battery, Task
    Scheduler ended both runner ticks but not their claude -p children). For each slot lock whose
    owner is gone and which names a task:
      * its lane child still runs -> leave the slot occupied; the task isn't dispatched again
      * child gone, worktree has .review/report.md -> finish() it as if the lane had exited
      * child gone, no report -> finish() records NO_REPORT under the INFRA retry rule
    Worktrees are kept; unreadable locks are left to take_lock's age rule.
    Returns {slug: outcome}."""
    out: dict = {}
    # The brief locks (state, merge, reconcile, dispatch) name their holder too. One left by a dead
    # process is swept here rather than waiting for the next contender (soak test, seed 2: a tick
    # killed inside the merge lock left merge.lock behind for good).
    for lf in sorted(REVIEW.glob("*.lock")):
        if lf.name.startswith("runner"):
            continue
        info = read_lock(lf)
        if lock_status(info) == "dead":
            log(f"RECONCILE {lf.name}: holder {info['pid']} is gone; removed")
            unlink_retry(lf)
    for lf in sorted(REVIEW.glob("runner*.lock")):
        info = read_lock(lf)
        status = lock_status(info)
        slug = (info or {}).get("task")
        if status == "orphan":
            log(f"RECONCILE orphan lane {info['lane_pid']} still running {slug or '-'}")
            out[slug or lf.name] = "orphan running"
            continue
        if status != "dead" or not slug:
            continue  # live, unreadable, or no task named (take_lock just removes those)
        try:  # claim it: one reconciler per lock; our live pid then keeps other ticks off the slot
            with _FileLock(REVIEW / "reconcile.lock", wait=30, stale=120):
                if read_lock(lf) != info:
                    continue
                log(f"RECONCILE dead owner {info['pid']} for {slug}")
                # Keep what the dead owner recorded (its run id, lane start, provenance): if this
                # tick dies mid-collect too, the next reconciler still knows which run it is.
                write_lock(lf, {**info, **_my_lock(task=slug, lane=info.get("lane", ""), reconciling=True),
                                "run": run_id(info)})
        except TimeoutError:
            continue
        try:
            out[slug] = _collect(state, info, slug)
        except Exception as e:  # never let one bad leftover stop the tick
            log(f"RECONCILE {slug} failed: {e!r}; worktree kept")
            out[slug] = f"error: {e}"
        finally:
            unlink_retry(lf)  # another tick may be reading it this instant (WinError 32)
    return out


def _collect(state: dict, info: dict, slug: str) -> str:
    path = QUEUE / f"{slug}.md"
    if not path.exists():
        log(f"RECONCILE {slug}: task no longer in the queue; nothing to collect, worktree kept")
        return "not queued"
    task = parse_task(path)
    global TARGET
    was = TARGET
    try:
        use_target(task)  # its worktree, branch and merge are in the task's repo
        return _collect_task(state, info, slug, task)
    finally:
        TARGET = was


def _collect_task(state: dict, info: dict, slug: str, task: Task) -> str:
    if info.get("lane") and info["lane"] != task.lane and lane_pick.is_auto(task.lane, C):  # picked
        task.fields["lane-asked"], task.fields["lane"] = task.lane, info["lane"]
        task.fields["lane-picked"] = info["lane"]
    elif info.get("lane") and info["lane"] != task.lane:  # it ran on a fallback lane
        task.fields["lane-from"], task.fields["lane"] = task.lane, info["lane"]
    wt, branch = worktrees() / slug, f"review/{slug}"
    local_report, report = wt / ".review" / "report.md", REPORTS / f"{slug}.md"
    run = run_id(info)
    # Collected already? Its owner (a tick, or an earlier reconciler) can die after saving the
    # history entry and the charge but before removing the slot lock; collecting again charged
    # days[] twice for one run (soak, CI, 6 Nov 2026). Judged on the state as saved now, not on
    # this tick's copy, which may predate that save.
    fresh = load_state()["tasks"].get(slug, {})
    done = [h for h in fresh.get("history", []) if run and h.get("run") == run]
    if done:
        if done[-1].get("result") == "PASS" and fresh.get("merge") == "merged":
            # died after recording the merge (push() saves it at once), before archiving
            _archive_pass(task, wt, branch, report, "merged")
            log(f"RECONCILE {slug}: run {run} already collected and merged; archived")
            return "already collected (archived)"
        log(f"RECONCILE {slug}: run {run} already collected; not charged or recorded again")
        return "already collected"
    report.unlink(missing_ok=True)
    if local_report.exists():
        shutil.copyfile(local_report, report)
    try:
        started = dt.datetime.fromisoformat(info.get("lane_since") or info.get("since"))
        seconds = max(0, int((now() - started).total_seconds()))
    except (TypeError, ValueError):
        started, seconds = None, 0
    boot = boot_time()
    booted = boot if boot and started and started < boot else None  # the restart killed the lane
    before = set(info["before"]) if isinstance(info.get("before"), list) else main_checkout_status()
    log(f"RECONCILE collecting {slug}: lane gone, report {'found' if local_report.exists() else 'missing'}"
        + (f", Windows booted {booted:%Y-%m-%d %H:%M} since it started" if booted else ""))
    ts = task_state(state, task)
    n = len(ts["history"])
    prov = {k: info.get(k) for k in PROVENANCE_KEYS}  # run_lane put them in the lock
    timeout = info.get("timeout") if isinstance(info.get("timeout"), int) else None  # set at dispatch
    result = finish(task, state, wt, branch, "ran", seconds, before, prov, run, timeout, booted)
    for entry in ts["history"][n:]:
        entry["recovered"] = True
    save_state(state)
    write_vault_note(task, ts, result)
    return result


def install_pre_push(repo: Path | None = None, only_if_missing: bool = False) -> bool:
    """Copy orchestra/hooks/pre-push into the main checkout's hooks folder if it is missing
    or different. Worktrees share that folder, so this covers every session. Returns True
    when it wrote the hook (logged once, since the next tick finds it identical).
    `repo`: another repo's checkout (config repos); `only_if_missing`: a hook it has of its own
    is left alone (the runner never pushes such a repo anyway; this stops a lane's push)."""
    if not PRE_PUSH.exists():
        return False
    try:
        r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-push"],
                           cwd=repo or REPO, capture_output=True, text=True, timeout=C["git_timeout_s"])
        if r.returncode or not r.stdout.strip():
            return False
        dst = Path(r.stdout.strip())
        # sh can't run a CRLF script, and core.autocrlf may have given the tracked copy CRLF
        want = PRE_PUSH.read_bytes().replace(b"\r\n", b"\n")
        if dst.exists() and (only_if_missing or dst.read_bytes() == want):
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        existed = dst.exists()
        dst.write_bytes(want)
        dst.chmod(0o755)
        log(f"pre-push hook {'updated' if existed else 'installed'}: {dst}")
        return True
    except (OSError, subprocess.SubprocessError) as e:
        log(f"pre-push hook not installed: {e!r}")
        return False


# ---------------------------------------------------------------- uptime
# A lane can't run while the laptop is off or asleep, and its own timeout can't fire then either
# (11 Nov 2026: a restart at 18:47 killed two Claude lanes; the 22:46 tick charged them ~$650
# estimated for 4 h and the daily cap moved work off Claude). Two sources, both read on Windows
# without extra packages: the boot time (now - GetTickCount64, which keeps counting through sleep,
# so only a real boot moves it) and the gaps between ticks (Task Scheduler runs one every 2 min;
# a gap over tick_gap_counts_as_downtime_s is the machine off or asleep).

def uptime_file() -> Path:
    return REVIEW / C["uptime_file"]


def boot_time() -> dt.datetime | None:
    """When Windows last booted (local time, to the second), or None if it can't be read."""
    try:
        import ctypes
        f = ctypes.windll.kernel32.GetTickCount64
        f.restype = ctypes.c_ulonglong
        return now() - dt.timedelta(seconds=int(f()) // 1000)
    except Exception:  # noqa: BLE001 -- not Windows, or no kernel32: no boot time, gaps still count
        return None


def _read_uptime() -> dict:
    try:
        data = json.loads(uptime_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def downtime_gaps() -> list[tuple[dt.datetime, dt.datetime]]:
    out = []
    for g in _read_uptime().get("downtime") or []:
        try:
            out.append((dt.datetime.fromisoformat(g[0]), dt.datetime.fromisoformat(g[1])))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def note_tick(at: dt.datetime | None = None) -> None:
    """Record this tick. A gap since the previous tick longer than tick_gap_counts_as_downtime_s
    is kept as downtime [previous tick, this tick]. Never raises."""
    at = at or now()
    try:
        with _FileLock(REVIEW / f"{C['uptime_file']}.lock", wait=10, stale=60):
            data = _read_uptime()
            keep = at - dt.timedelta(days=C["downtime_keep_days"])
            gaps = [g for g in downtime_gaps() if g[1] >= keep]
            try:
                last = dt.datetime.fromisoformat(data["last_tick"])
            except (KeyError, TypeError, ValueError):
                last = None
            if last and (at - last).total_seconds() > C["tick_gap_counts_as_downtime_s"] \
                    and (last, at) not in gaps:
                gaps.append((last, at))
                log(f"DOWNTIME no tick from {last.isoformat(sep=' ')} to {at.isoformat(sep=' ')} "
                    f"({int((at - last).total_seconds())}s): laptop off or asleep; lanes are not charged for it")
            latest = max(at, last) if last else at
            REVIEW.mkdir(parents=True, exist_ok=True)
            uptime_file().write_text(json.dumps({
                "last_tick": latest.isoformat(),
                "downtime": [[a.isoformat(), b.isoformat()] for a, b in sorted(gaps)]}), encoding="utf-8")
    except Exception as e:  # noqa: BLE001 -- bookkeeping must never stop a tick
        log(f"uptime: tick not recorded: {e!r}")


def _overlap(gaps, start: dt.datetime, end: dt.datetime) -> float:
    return sum(max(0.0, (min(b, end) - max(a, start)).total_seconds()) for a, b in gaps)


def chargeable_seconds(start: dt.datetime, end: dt.datetime, timeout: int | None = None,
                       boot: dt.datetime | None = None, gaps=None) -> tuple[int, str]:
    """(seconds the lane could actually have run between start and end, why it is less, or "").
    Minus downtime gaps; only up to the boot if Windows booted after the lane started (the
    restart killed it); never more than the lane's own timeout."""
    gaps = downtime_gaps() if gaps is None else gaps
    raw = max(0.0, (end - start).total_seconds())
    secs, why = raw - _overlap(gaps, start, end), []
    if secs < raw:
        why.append(f"{int(raw - secs)}s off or asleep")
    if boot and start < boot <= end:
        before = (boot - start).total_seconds() - _overlap(gaps, start, boot)
        if before < secs:
            secs = before
            why.append(f"Windows booted at {boot:%Y-%m-%d %H:%M}")
    if timeout and secs > timeout:
        secs = timeout
        why.append(f"capped at its {timeout}s timeout")
    return max(0, int(secs)), "; ".join(why)


# ---------------------------------------------------------------- power
# On battery the runner stops *starting* lanes; running lanes finish, and a finished lane is
# still collected, gated, merged and pushed (short, and it saves the work). Task Scheduler is set
# not to kill ticks on unplug (install_task.ps1), so this is where that decision lives.

POWER_FILE = REVIEW / "power.json"
POWER_LOG_EVERY_S = 1800  # "ON BATTERY" at most once per 30 min, not every 2-minute tick


def battery_pause() -> str | None:
    """Why no new lane may start because of power, or None. Logs ON BATTERY (throttled)."""
    import power
    st = power.power_status()
    why = power.dispatch_block(st, C)
    if not why:
        if POWER_FILE.exists():
            unlink_retry(POWER_FILE)
            log(f"POWER: {power.describe(st, C).replace(' (dispatching)', '')}; dispatching again")
        return None
    try:
        last = dt.datetime.fromisoformat(json.loads(POWER_FILE.read_text(encoding="utf-8"))["logged"])
    except (OSError, ValueError, KeyError, TypeError):
        last = None
    if last is None or (now() - last).total_seconds() >= POWER_LOG_EVERY_S:
        pct = st.get("battery_percent")
        log(f"ON BATTERY: no new dispatch ({'?' if pct is None else pct}%): {why}")
        REVIEW.mkdir(parents=True, exist_ok=True)
        POWER_FILE.write_text(json.dumps({"logged": now().isoformat(), "why": why}), encoding="utf-8")
    return why


def battery_rules() -> dict | None:
    """On battery with dispatch allowed: {"weights": the task weights that may start
    (battery_weights), "slots": how many lanes may run at once (battery_lane_slots)}. None on AC
    or unknown power. Only asked once battery_pause() has let the tick through, so the floor and
    dispatch_on_battery are already settled."""
    import power
    if not power.on_battery(power.power_status()):
        return None
    return {"weights": [str(w).lower() for w in C["battery_weights"]], "slots": int(C["battery_lane_slots"])}


def power_override() -> dict | None:
    """Chuen's one-task grant (power.py allow-once) if it may be used now, else None. Only asked
    while battery_pause() blocks dispatch, so on AC a grant is never used up. An expired grant is
    cleared with a log line; at or under the floor a grant is ignored (it stays until it expires)."""
    import power
    g = power.read_grant(REVIEW, C)
    if g is None:
        return None
    if power.is_expired(g, now()):
        power.drop_grant(REVIEW, C)
        log(power.text(C, "expired_log", target=power.target(C, g)))
        return None
    return power.usable_grant(REVIEW, C, power.power_status(), now())


def granted_for(grant: dict, task) -> bool:
    """Is `task` one the grant may start (its named task and/or lane; none named: any)?"""
    return ((not grant.get("task") or task.slug == grant["task"])
            and (not grant.get("lane") or task.lane == grant["lane"]))


def write_state_now() -> None:
    """Write STATE NOW in-process; if that fails, once more in a fresh process. A tick that merged a
    change to both runner.py and state_now.py still holds its old runner module but imports the new
    state_now.py, which may name runner attributes the old module lacks (runner.log 10 Nov 2026:
    "module 'runner' has no attribute 'merge_waiting'"). A fresh process loads both from disk."""
    try:
        import state_now
        state_now.write()
        return
    except Exception as e:  # STATE NOW must never break the runner
        first = e
    try:
        code, output = run_bounded([sys.executable, "-c", "import state_now; state_now.write()"], HERE,
                                   REVIEW / C["state_now_fresh_log"], C["state_now_fresh_timeout_s"])
    except Exception as e:
        log(f"state_now failed: {first}; fresh process could not start: {e}")
        return
    if code != 0:
        tail = output.strip().splitlines()[-1:] or [""]
        log(f"state_now failed: {first}; fresh process "
            + (f"timed out after {C['state_now_fresh_timeout_s']}s" if code is None else f"exit {code}: {tail[0]}"))


# ---------------------------------------------------------------- daily exams
# Once a day the agents sit one canary exam each (orchestra/exams/daily.py), so the score-based
# router has real scores. A detached background process with its own lock: it never takes a
# lane slot and the tick never waits for it (3 Nov 2026).

EXAMS_LOCK = REVIEW / "exams.lock"
EXAMS_LAST = REVIEW / "exams" / "last_run.json"
EXAMS_SCORES = REVIEW / "exams" / "scores.json"


def exams_enabled() -> bool:
    """The real repo only (tests patch this): a test's temp repo never examines real agents."""
    return aftercare_on()


def exams_spawn(argv: list[str], env: dict) -> int:
    from exams import daily
    return daily.spawn(argv, cwd=HERE.parent, env=env)


def exams_step(state: dict, at: dt.datetime | None = None, spawn=None) -> str:
    """Start today's exam run if it is due. Returns what it did, for the log and the tests.
    Never raises: a failure here must not stop a tick from dispatching."""
    try:
        from exams import daily
        at = at or now()
        limited = sorted(l for l in state.get("lanes", {}) if lane_limited(state, l))
        why = daily.due(C, EXAMS_LAST, EXAMS_LOCK, at, limited)
        if why is None:
            why = campaign.dispatch_block(REVIEW)
        if why:
            return f"not due: {why}"
        agents = daily.agents_for(C)
        token = daily.claim(EXAMS_LOCK, EXAMS_LAST, at, agents)
        if not token:
            return "not due: another tick took the exam lock"
        vault = Path(os.path.expandvars(os.path.expanduser(C.get("vault_dir", "") or "")))
        vault = vault if C.get("vault_dir") and aftercare_on() and vault.is_dir() else None
        argv = daily.child_argv(sys.executable, agents=agents, scores=EXAMS_SCORES, lock=EXAMS_LOCK,
                                token=token, last_run=EXAMS_LAST, log=LOG_FILE, vault=vault,
                                cap=float(C.get("exams_cap_s", daily.CAP_S)),
                                include_claude=bool(C.get("exams_include_claude")))
        env = {**os.environ, "ORCHESTRA_EXAMS_SCORES": str(EXAMS_SCORES)}
        try:
            pid = (spawn or exams_spawn)(argv, env)
        except Exception:
            EXAMS_LOCK.unlink(missing_ok=True)  # today stays marked: one failed start, not one per tick
            raise
        log(f"EXAMS started pid={pid} agents={','.join(agents)} cap={int(C.get('exams_cap_s', daily.CAP_S))}s")
        return f"started {pid}"
    except Exception as e:
        log(f"EXAMS not started: {e!r}")
        return f"error: {e!r}"


def atrium_live_enabled() -> bool:
    """The real runner only: any ORCHESTRA_REPO (a test's or the soak harness's temp repo, even
    with ORCHESTRA_AFTERCARE=1) never probes or starts the laptop's real hub."""
    return "ORCHESTRA_REPO" not in os.environ


def atrium_live_step(at: dt.datetime | None = None, probe=None, start=None, sleep=time.sleep) -> str:
    """Start the hub's live page (`atrium live`) when nothing is listening on its address (Chuen,
    15 Nov 2026: it went dead after a sleep or a crash until he reopened the hub app). The probe
    and the start are atrium/live_probe.py, the ones scripts/atrium_app.pyw uses. A hub that is
    restarting itself (atrium/upkeep.py for new code, its Restart hub button) is away for a
    moment, so a hub found down is looked at again atrium_live_restart_confirm_s later before
    one is started. At most one start per atrium_live_restart_every_s (a stamp file in .review),
    so a hub that dies at once is not started every tick. Never stops a process, never touches a
    hub that is listening. Returns what it did, for the tests. Never raises."""
    try:
        if not C.get("atrium_live_restart"):
            return "off"
        if not C.get("atrium_live_restart_when_paused"):
            block = campaign.dispatch_block(REVIEW)
            if block:
                return f"skipped: {block}"
        if str(HERE.parent) not in sys.path:
            sys.path.insert(0, str(HERE.parent))
        from atrium import live_probe
        up = probe or live_probe.listening
        if up():
            return "up"
        at = at or now()
        every = float(C["atrium_live_restart_every_s"])
        stamp = REVIEW / C["atrium_live_restart_stamp"]
        with _FileLock(stamp.with_suffix(".lock"), wait=0, stale=every):
            last = (_read_json_object(stamp, lambda _msg: None) if stamp.exists() else None) or {}
            try:
                started = dt.datetime.fromisoformat(last.get("started") or "")
            except (TypeError, ValueError):
                started = None
            if started and 0 <= (at - started).total_seconds() < every:
                return "down: started recently"
            sleep(float(C["atrium_live_restart_confirm_s"]))
            if up():
                return "up: it came back by itself"
            proc = (start or live_probe.start_hidden)(sys.executable)
            stamp.write_text(json.dumps({"started": at.isoformat(), "pid": proc.pid}), encoding="utf-8")
        log(C["atrium_live_restart_log"].format(pid=proc.pid))
        return "started"
    except TimeoutError:
        return "busy: another tick is starting it"
    except Exception as e:  # noqa: BLE001 -- the hub page must never stop a tick
        log(C["atrium_live_restart_failed_log"].format(error=repr(e)))
        return f"error: {e!r}"


def tick(dry_run: bool = False) -> str:
    """One tick. Any exception reaches runner.log with its traceback before the process exits:
    under pythonw there is no stderr, and on 2 Nov 2026 a tick died between PASS and merge with
    no trace at all. Re-raised afterwards, so a console run still shows it and exits non-zero."""
    try:
        return _tick(dry_run)
    except Exception as e:
        log(f"TICK CRASHED: {type(e).__name__}: {e}\n" + indent(traceback.format_exc()))
        raise


def running_tasks() -> set[str]:
    """Tasks named in any slot lock right now (another slot is running, or reconciling, them)."""
    out = set()
    for lf in REVIEW.glob("runner*.lock"):
        info = read_lock(lf)
        if info and info.get("task"):
            out.add(info["task"])
    return out


def sweep_worktrees(skip: set[str] | frozenset = frozenset()) -> list[str]:
    """Remove the target's task worktrees that hold nothing master lacks (leftovers.classify_worktree
    OK: clean, HEAD already on land_ref); their branches stay. Returns the folders removed.
    Worktrees piled up (50+ by 21 Dec 2026) because only a PASS merged by this runner removed its
    own; a branch landed later (merge_landed), or a parked run with no commits, kept its folder.
    Never touched: a task named in `skip` (still running: swept after it ends), one in the queue,
    a folder whose branch isn't review/<folder> (integration and master-health trees, a hand-made
    checkout), and anything dirty or unmerged -- a squash-merged branch reads unmerged and stays.
    Never raises: a sweep that fails is logged and the tick goes on."""
    if not C["worktree_sweep"]:
        return []
    removed = []
    try:
        root = worktrees()
        if not root.is_dir():
            return []
        queued = {p.stem for p in QUEUE.glob("*.md")}
        rows = leftovers.removable(target().path, target().land_ref, root=root, timeout=C["git_timeout_s"])
        for kind, path, branch in rows:
            wt = Path(path)
            if kind != leftovers.OK or wt.name in skip or wt.name in queued:
                continue
            if branch != f"{C['worktree_sweep_branch_prefix']}{wt.name}":
                continue
            remove_worktree(wt, branch, delete_branch=False)
            if not wt.exists():
                removed.append(wt.name)
        if removed:
            git("worktree", "prune", check=False)
            log(C["worktree_sweep_log"].format(count=len(removed), names=", ".join(removed)))
    except Exception as e:
        log(f"worktree sweep skipped: {e!r}")
    return removed


def _record_crash(state: dict, task: Task, e: BaseException) -> None:
    """The runner raised while a task was dispatched: one counted attempt, like a lane that died,
    so the INFRA backoff and retry limit apply instead of an immediate re-dispatch."""
    try:
        ts = task_state(state, task)
        end = now().isoformat()
        ts["history"].append({"end": end, "result": "RUNNER_CRASH", "seconds": 0, "lane": task.lane,
                              "weight": task.weight, "note": f"runner crashed: {type(e).__name__}: {e}"[:300],
                              "premise": "not stated", "spent": "unknown", "denied": [],
                              "main_checkout_changed": [], "hooks_loaded": None,
                              **provenance_fields(task.lane, None, {})})
        ts.update(last_end=end, last_result="RUNNER_CRASH")
        if ts["attempts"] > C["infra_retries"]:
            park(task, f"the runner crashed {ts['attempts']} times while running it ({type(e).__name__}: {e}); "
                       "traceback in runner.log", None)
        save_state(state)
    except Exception as e2:  # the original exception is the one worth seeing
        log(f"could not record the crash for {task.slug}: {e2!r}")


def _tick_game_mode(dry_run: bool) -> str:
    """Game mode: dispatch nothing new (no lanes, no autopilot), but a lane that was running when it
    went on still finishes, and one whose tick died is collected (gate, merge) rather than waiting
    all night. With config gamemode.halt_running, turning it on stopped them: nothing to collect."""
    if dry_run:
        print(f"would run: nothing ({gamemode.CFG['tick_result']})")
        return gamemode.CFG["tick_result"]
    watchdog_step(None)  # a .review file and a log line: game mode left on for long still gets noticed
    if not gamemode.CFG.get("halt_running"):
        try:
            reconcile(load_state())
        except Exception as e:  # noqa: BLE001 -- a collect failure must not crash the game-mode tick
            log(f"gamemode: collecting finished lanes failed: {e!r}")
    return gamemode.CFG["tick_result"]


def _tick_prepare(dry_run: bool) -> None:
    """Folders, the tick note, the campaign seed, the fresh config limits, the review auto-requeue."""
    for d in (QUEUE, REPORTS, ARCHIVE, PARKED):
        d.mkdir(parents=True, exist_ok=True)
    if not dry_run:  # first: the gap since the last tick is downtime that reconcile must not charge
        note_tick()
    if aftercare_on() and not dry_run:  # the real repo only: a campaign Chuen set in chat, installed once
        campaign.seed(REVIEW, REPO, log)
    # Re-read the campaign-governed limits every tick: its overrides end at stop_at with no config
    # edit. Only those keys: anything else set on C for this process stays as it was.
    fresh = load_config(log_fn=log)
    for k in campaign.OVERRIDE_KEYS:
        if k in fresh:
            C[k] = fresh[k]
    if not dry_run:  # before the state load by the caller, so the tick sees the reset attempts
        auto_requeue_review_step()


def _tick_dry_run(tasks: list, state: dict) -> str:
    import power
    for t in tasks:
        why = why_not_runnable(t, state)
        print(f"{t.slug}: {why or 'runnable'}"
              f" [{t.priority}/{t.weight}/{t.kind}/{t.lane}, gate commands: {len(t.gate_commands)}]")
        p = getattr(t, "pick", None)
        if why is None and p is not None:  # the scores per lane and the winner (lane_pick)
            print(lane_pick.table(p.scores))
            print(f"    -> {p.lane}: {p.why}")
    off = default_branch.off_default(REPO, C)
    t = None if off else pick(tasks, state, dry_run=True)
    if off:
        print(f"nothing would run or merge: {off}")
    print(f"would run: {t.slug if t else 'nothing'}; spend left today ${spend_left(state):.2f}; "
          f"power: {power.describe(power.power_status(), C)}")
    return "dry-run"


def _battery_gate(state: dict) -> tuple:
    """(early result or None, grant, on_batt, batt_grant) for this tick's battery state."""
    # On battery a one-task grant (power.py allow-once) lets exactly one new lane start; it is
    # re-checked and consumed under the dispatch lock, so two ticks can't both use it.
    grant = None
    if battery_pause():
        grant = power_override()
        if not grant:
            save_state(state)
            write_state_now()
            return "on battery", None, None, None
    # Dispatching on battery (dispatch_on_battery, above the floor): light work only, at most
    # battery_lane_slots lanes at once. A grant is its own rule: exactly one task, any weight.
    on_batt = None if grant else battery_rules()
    # There a grant lets one task past those rules (a heavy one, or one over the slot cap), and
    # it is only used up if the task picked needed it (12 Nov 2026, Codex review).
    batt_grant = power_override() if on_batt else None
    return None, grant, on_batt, batt_grant


def _dispatch_candidates(state: dict, orphans: set, grant, on_batt, batt_grant) -> list:
    """Background steps, then the queue as routed, narrowed to what the battery rules allow."""
    if not grant and exams_enabled():  # background; returns at once, holds no lane slot
        exams_step(state)
    master_health.step(sys.modules[__name__], state)  # background baseline run; never raises, never waits
    if not grant and autopilot_enabled() and not campaign.dispatch_block(REVIEW):  # queue empty: write the next tasks
        autopilot_step(state)
    tasks = [t for t in route(load_queue(), state) if t.slug not in orphans]
    if grant:
        tasks = [t for t in tasks if granted_for(grant, t)]
    if on_batt:
        tasks = [t for t in tasks if t.weight in on_batt["weights"]
                 or (batt_grant and granted_for(batt_grant, t))]
    return tasks


def _take_slot_lock(tasks: list, state: dict) -> tuple:
    """Parallel mode: (tasks of the lane whose slot lock was taken, None), or (tasks, 'busy'/'idle')."""
    global LOCK_FILE
    # One runner per lane at a time (Chuen, 2 Nov 2026: use Claude and Codex together).
    # Each lane has its own lock; state saves merge, and merges are serialised.
    order = []
    for t in sorted((t for t in tasks if why_not_runnable(t, state) is None),
                    key=lambda t: (t.priority != "urgent", t.kind == "maintenance", t.slug)):
        if slot_lane(t) not in order:
            order.append(slot_lane(t))
    slots = {**C.get("lane_slots", {}), str(C["merge_only_slot"]): C["merge_only_slots"]}
    for lane in order:
        for slot in range(1, int(slots.get(lane, 1)) + 1):
            LOCK_FILE = REVIEW / (f"runner.{lane}.lock" if slot == 1 else f"runner.{lane}.{slot}.lock")
            if take_lock(state):
                return [t for t in tasks if slot_lane(t) == lane], None
    return tasks, ("busy" if order else "idle")


def _locked_candidates(tasks: list, state: dict, running: dict, grant, on_batt, batt_grant) -> tuple:
    """Under the dispatch lock: (tasks, batt_ok, live grant, power status, early result or None)."""
    lane_of = {t.slug: slot_lane(t) for t in tasks}  # the lane this slot was taken for, after route()
    tasks = [t for t in route(load_queue(), state)
             if lane_of.get(t.slug) == slot_lane(t) and t.slug not in running]
    live = pst = None
    if grant:  # still there, unexpired, above the floor? Another tick may have used it.
        import power
        pst = power.power_status()
        live = power.usable_grant(REVIEW, C, pst, now())
        if live is None or live.get("created") != grant.get("created"):
            return tasks, None, None, pst, "on battery"
        tasks = [t for t in tasks if granted_for(live, t)]
    batt_ok = lambda t: True  # noqa: E731  (does the task fit the battery rules without a grant?)
    if on_batt:  # slots read under the lock: no two ticks race past them
        free = len(running) < on_batt["slots"]
        batt_ok = lambda t: free and t.weight in on_batt["weights"]  # noqa: E731
        live = None
        if batt_grant:  # still there, unexpired, above the floor? Another tick may have used it.
            import power
            pst = power.power_status()
            live = power.usable_grant(REVIEW, C, pst, now())
            if live is not None and live.get("created") != batt_grant.get("created"):
                live = None
        tasks = [t for t in tasks if batt_ok(t) or (live and granted_for(live, t))]
        if not tasks and not free:
            return tasks, batt_ok, live, pst, "on battery"
    return tasks, batt_ok, live, pst, None


def _claim_attempt(task: Task, state: dict) -> tuple:
    """Count the attempt and take the lock for the picked task: (timeout, ts, model text, run)."""
    timeout = timeout_for(task.weight, state)
    ts = task_state(state, task)
    ts["attempts"] += 1
    ts["last_start"] = now().isoformat()
    mtxt = "" if is_merge_only(task) else pick_model(task, state)  # saved with the attempt below
    where = use_target(task)  # from here on git, worktrees and the merge are in the task's repo
    if not where.home:
        ts["repo"] = where.name  # drop_landed() and STATE NOW look for its branch there
    save_state(state)  # count the attempt before running, so a crash still counts
    run = set_lock_task(task.slug, task.lane, timeout=timeout,
                        **({"merge_only": True} if is_merge_only(task) else {}),
                        **({} if where.home else {"repo": where.name}))
    return timeout, ts, mtxt, run


def _fallback_note(task: Task, state: dict) -> str:
    fb = ""
    if task.fields.get("lane-from"):
        was = lane_limited(state, task.fields["lane-from"])
        if task.fields.get("lane-from-why"):  # held by the allowance plan, not LIMITED
            fb = f" (fallback: {task.fields['lane-from-why']})"
        else:
            fb = (f" (fallback: lane {task.fields['lane-from']} limited until "
                  f"{was:%H:%M})" if was else f" (fallback: lane {task.fields['lane-from']} was limited)")
    return fb


def _make_worktree(task: Task, state: dict, ts: dict):
    """(worktree, branch), or None when it could not be made (recorded, and parked after too many)."""
    try:
        return fix_round_worktree(task) if fix_base(task) else fresh_worktree(task)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        log(f"worktree failed for {task.slug}: {(getattr(e, 'stderr', '') or str(e)).strip()}")
        ts.update(last_end=now().isoformat(), last_result="WORKTREE_FAILED")
        if ts["attempts"] > C["infra_retries"]:
            park(task, "could not create its worktree", None)
        save_state(state)
        visible.lane_finished(task, "WORKTREE_FAILED", C, log)
        return None


def _run_task(task: Task, state: dict, ts: dict, fb: str, mtxt: str, timeout: int, run) -> str:
    """Worktree, lane, finish for one dispatched (not merge-only) task; returns the result."""
    log(f"START {task.slug} lane={task.lane}{fb}{mtxt} weight={task.weight} timeout={timeout}s attempt={ts['attempts']}")
    visible.lane_started(task, C, REVIEW, REPO, log, alive=proc_created)  # never raises
    made = _make_worktree(task, state, ts)
    if made is None:
        return "WORKTREE_FAILED"
    wt, branch = made
    # paused, or the checkout switched off the default branch, while the worktree was being made
    block = campaign.dispatch_block(REVIEW) or default_branch.off_default(REPO, C)
    if block:
        log(f"{task.slug}: not started, {block}")
        ts["attempts"] -= 1
        remove_worktree(wt, branch, delete_branch=True)
        save_state(state)
        return "paused"
    if not target().home:
        install_pre_push(target().path, only_if_missing=True)  # never overwrite another repo's own hook
        update_lock(worktree=str(wt))  # the hub's cursors find a worktree outside this repo's -wt folder
    before = main_checkout_status()
    update_lock(before=sorted(before))  # reconcile() needs it to judge stray writes
    prov: dict = {}
    outcome, seconds = run_lane(task, wt, REPORTS / f"{task.slug}.md", timeout, prov)
    if outcome.startswith("LANE_MISSING"):
        log(f"{task.slug}: {outcome}")
        ts.update(last_end=now().isoformat(), last_result="LANE_MISSING")
        if ts["attempts"] > C["infra_retries"]:
            park(task, outcome, None)
        save_state(state)
        visible.lane_finished(task, "LANE_MISSING", C, log)
        return "LANE_MISSING"
    result = finish(task, state, wt, branch, outcome, seconds, before, prov, run, timeout)
    save_state(state)
    write_vault_note(task, ts, result)
    visible.lane_finished(task, result, C, log)
    return result


def _tick_preflight(state: dict, parallel: bool) -> set:
    """Before any dispatch: hooks, hub page, watchdog, then reconcile killed lanes. Returns the orphans."""
    global _BASE
    install_pre_push()
    if atrium_live_enabled():  # before the battery return: starting the hub page is cheap and read-only
        atrium_live_step()
    watchdog_step(state)  # before every early return below: an idle or paused Orchestra is always noticed
    if parallel:
        _BASE = json.loads(json.dumps(state))
    # Reconcile before dispatching: a killed tick's orphaned lane or leftover report.
    # Allowed on battery: collecting a finished lane is short and saves its work.
    orphans = {s for s, r in reconcile(state).items() if r == "orphan running"}
    park_unknown_repos(orphans)  # a Repo: name not in config repos: parked with the reason, never run here
    return orphans


def _tick_pick_locked(tasks: list, state: dict, parallel: bool, grant, on_batt, batt_grant) -> tuple:
    """Under the dispatch lock: re-read state and pick the task. Returns (early, task, state);
    `early` is the tick's return value when there is nothing to run."""
    global _BASE
    running = running_tasks()
    # Then re-read the state, under the lock: the tick that just freed a slot saved its
    # entry (LIMITED, NO_REPORT, ...) after this one loaded its copy. Dispatching from the
    # stale copy overwrote that task record wholesale (save_state merges per task) and ran
    # the task on the very lane it had just found limited (soak test, seed 1, 3 Nov 2026).
    # Everything this tick changed so far (reconcile) was saved already, so nothing is lost.
    state = load_state()
    if parallel:
        _BASE = json.loads(json.dumps(state))
    tasks, batt_ok, live, pst, early = _locked_candidates(tasks, state, running, grant,
                                                          on_batt, batt_grant)
    if early:
        save_state(state)
        return early, None, state
    task = pick(tasks, state)
    if not task:
        save_state(state)
        return "idle", None, state
    if grant or (on_batt and not batt_ok(task)):
        import power
        log(power.consume(REVIEW, C, live, task.slug, pst.get("battery_percent"), now()))
    return None, task, state


def _tick_run_claimed(task, state: dict, ts: dict, mtxt, timeout, run) -> str:
    """A claimed task: arm the watchdog, then merge it (merge-only) or run its lane."""
    start_watchdog(timeout + C["tick_watchdog_extra_s"])
    fb = _fallback_note(task, state)
    record_pick(task)
    if is_merge_only(task):  # before fresh_worktree: that would replace the branch to merge
        result = merge_only(task, state, ts)
        save_state(state)
        write_vault_note(task, ts, result)
        return result
    if task.fields.get("route-why"):
        fb += f" ({task.fields['route-why']}; header lane {task.fields['lane-routed']})"
    elif not fb:
        fb = f" ({allowance_note(task)})"
    return _run_task(task, state, ts, fb, mtxt, timeout, run)


def _tick(dry_run: bool = False) -> str:
    global TARGET
    if gamemode.is_on(REVIEW):
        return _tick_game_mode(dry_run)
    _tick_prepare(dry_run)
    forget_changed_files()
    state = load_state()
    tasks = route(load_queue(), state)  # each task's lane, picked now (lane_pick)
    if dry_run:
        return _tick_dry_run(tasks, state)
    parallel = bool(C.get("parallel_lanes") and aftercare_on())
    orphans = _tick_preflight(state, parallel)
    # Off the default branch (someone ran `git switch` in the main checkout): start no lane. A
    # finished lane was collected above; integrate() parked it unmerged, branch kept.
    if default_branch.dispatch_block(REPO, REVIEW, C, log):
        save_state(state)
        write_state_now()
        return "off default branch"
    early, grant, on_batt, batt_grant = _battery_gate(state)
    if early:
        return early
    tasks = _dispatch_candidates(state, orphans, grant, on_batt, batt_grant)
    if parallel:
        tasks, early = _take_slot_lock(tasks, state)
        if early:
            return early
    elif not take_lock(state):
        return "busy"
    task = None
    try:
        # Pick and claim under one dispatch lock, and read the other slots' locks *there*: two
        # ticks starting together each scanned before the other had written its task, took
        # different slots and both picked the same top task (race seen in review, soak 3 Nov 2026).
        with _dispatch_lock():
            early, task, state = _tick_pick_locked(tasks, state, parallel, grant, on_batt, batt_grant)
            if early:
                return early
            timeout, ts, mtxt, run = _claim_attempt(task, state)
        result = _tick_run_claimed(task, state, ts, mtxt, timeout, run)
        sweep_worktrees(skip=running_tasks() - {task.slug})  # this tick's own task is finished
        return result
    except Exception as e:
        if task is not None:  # dispatched, then the runner itself failed: count it, don't just re-dispatch
            _record_crash(state, task, e)
        raise
    finally:
        TARGET = None  # this repo again for everything after the task (STATE NOW, the next tick's reads)
        release_lock()
        write_state_now()


def quiet_hard_errors() -> None:
    """Windows only: no "git.exe - Application Error (0xc0000142)" pop-ups from the many child
    processes this starts (tests, gates, lanes). The error mode is inherited by every child, so a
    child that fails to start (Windows ran short of desktop heap under load) just exits with an
    error code the caller already handles, instead of opening a dialog Chuen has to click (13 Nov 2026)."""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
        k.SetErrorMode(k.SetErrorMode(0) | 0x0001 | 0x0002 | 0x8000)


def main() -> None:
    quiet_hard_errors()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="list tasks and what would run; run nothing")
    args = ap.parse_args()
    print(tick(dry_run=args.dry_run))


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    main()
