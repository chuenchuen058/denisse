"""Orchestra's reliability over the last N days, written into a fenced section of README.md.

    .venv\\Scripts\\python.exe orchestra\\reliability_stats.py            # rewrite the README section
    .venv\\Scripts\\python.exe orchestra\\reliability_stats.py --print    # show it, write nothing
    .venv\\Scripts\\python.exe orchestra\\reliability_stats.py --check    # exit 1 if README's merge total != git's

Sources: merges come from git (the `Merge pull request #N from <owner>/orchestra/<slug>` commits);
tasks run, gate passes, review blocks and the lane come from .review/state.json history (the
runner's own record). state.json is untracked and lives in the main checkout, so from a worktree
the script finds it through git's common dir (or ORCHESTRA_REPO, as the runner does). Settings:
orchestra/reliability_stats.json. No prompts, no network, no signed-in state.
"""
import argparse
import datetime as dt
import json
import os
import re
import statistics
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SEP = "\x1f"


def load_settings(path: Path = HERE / "reliability_stats.json") -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main_checkout(root: Path = ROOT) -> Path:
    """The checkout that owns .review/state.json: ORCHESTRA_REPO, else the parent of git's common dir."""
    if os.environ.get("ORCHESTRA_REPO"):
        return Path(os.environ["ORCHESTRA_REPO"])
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root,
                       capture_output=True, text=True, timeout=60)
    common = r.stdout.strip()
    return Path(common).parent if r.returncode == 0 and common else root


def git_merges(root: Path, since: dt.datetime, until: dt.datetime | None = None) -> list[tuple[str, dt.datetime, str]]:
    """(hash, committer time, subject) of every merge commit in [since, until]; no upper bound when until is None."""
    bound = [f"--until={until.isoformat()}"] if until else []
    r = subprocess.run(["git", "log", "--merges", f"--since={since.isoformat()}", *bound,
                        f"--format=%H{SEP}%cI{SEP}%s"], cwd=root, capture_output=True, text=True,
                       encoding="utf-8", timeout=120, check=True)
    out = []
    for line in r.stdout.splitlines():
        h, when, subject = line.split(SEP, 2)
        out.append((h, dt.datetime.fromisoformat(when).astimezone().replace(tzinfo=None), subject))  # local, like state.json
    return out


def orchestra_prs(merges, cfg: dict, branch_prefix: str, since: dt.datetime, until: dt.datetime | None = None) -> list[dict]:
    """The PR merges that came from Orchestra: subject matches and the branch starts with the prefix."""
    rx = re.compile(cfg["merge_subject_regex"])
    prs = []
    for h, when, subject in merges:
        m = rx.match(subject)
        if not m or not m.group("branch").startswith(branch_prefix) or when < since or (until and when > until):
            continue
        prs.append({"hash": h, "when": when, "pr": int(m.group("pr")),
                    "slug": m.group("branch")[len(branch_prefix):]})
    return prs


def slug_written(slug: str) -> dt.datetime | None:
    """New tasks are named <YYYY-MM-DDTHHMM>-<words>; that stamp is when the task was written."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{2})(\d{2})", slug)
    return dt.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:{m.group(3)}") if m else None


def find_task(tasks: dict, slug: str) -> dict | None:
    """A branch name can be cut short of the slug, so fall back to a prefix match (unique only)."""
    if slug in tasks:
        return tasks[slug]
    hits = [v for k, v in tasks.items() if k.startswith(slug) or slug.startswith(k)]
    return hits[0] if len(hits) == 1 else None


def task_lane(ts: dict | None, cfg: dict) -> str:
    for h in reversed((ts or {}).get("history") or []):
        if h.get("lane") and h["lane"] not in cfg["ignore_lanes"] and h.get("result") == "PASS":
            return h["lane"]
    for h in reversed((ts or {}).get("history") or []):
        if h.get("lane") and h["lane"] not in cfg["ignore_lanes"]:
            return h["lane"]
    return cfg["unknown_lane"]


def compute(cfg: dict, prs: list[dict], state: dict, since: dt.datetime) -> dict:
    """{lane: {runs, gate, blocks, merges, hours: [...]}}; the merge total is len(prs), whatever the state holds."""
    tasks = (state or {}).get("tasks") or {}
    lanes: dict[str, dict] = {}
    row = lambda lane: lanes.setdefault(lane, {"runs": 0, "gate": 0, "blocks": 0, "merges": 0, "hours": []})
    for ts in tasks.values():
        for h in ts.get("history") or []:
            try:
                end = dt.datetime.fromisoformat(h["end"])
            except (KeyError, ValueError):
                continue
            lane = h.get("lane")
            if end < since or not lane or lane in cfg["ignore_lanes"]:
                continue
            r = row(lane)
            if h.get("result") in cfg["run_results"]:
                r["runs"] += 1
            if str(h.get("runner_gate") or "").split(":")[0].strip() == cfg["gate_pass_prefix"]:
                r["gate"] += 1
            if (h.get("review") or {}).get("verdict") == cfg["review_block_verdict"]:
                r["blocks"] += 1
    for pr in prs:
        r = row(task_lane(find_task(tasks, pr["slug"]), cfg))
        r["merges"] += 1
        written = slug_written(pr["slug"])
        if written:
            r["hours"].append(max(0.0, (pr["when"] - written).total_seconds() / 3600))
    return lanes


def fmt_hours(hours: list[float], none: str) -> str:
    if not hours:
        return none
    m = statistics.median(hours)
    return f"{m * 60:.0f} min" if m < 1 else f"{m:.1f} h"


def render(cfg: dict, lanes: dict, end: dt.datetime) -> str:
    none = cfg["none_text"]
    rows = [[lane, r["runs"], r["gate"], r["blocks"], r["merges"], fmt_hours(r["hours"], none)]
            for lane, r in sorted(lanes.items())]
    allh = [h for r in lanes.values() for h in r["hours"]]
    rows.append([cfg["total_label"]] + [sum(r[k] for r in lanes.values()) for k in ("runs", "gate", "blocks", "merges")]
                + [fmt_hours(allh, none)])
    cols = cfg["columns"]
    table = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    table += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    since = end - dt.timedelta(days=cfg["window_days"])
    note = (f"{since:%Y-%m-%d} to {end:%Y-%m-%d}. Merges are Orchestra PR merge commits in git; the other columns "
            f"come from the runner's state.json. Regenerate: `.venv\\Scripts\\python.exe orchestra\\reliability_stats.py`.")
    return "\n".join([cfg["begin_marker"], cfg["heading"].format(days=cfg["window_days"]), "", note, "", *table,
                      cfg["end_marker"]])


def splice(readme: str, section: str, cfg: dict) -> str:
    """Replace the fenced section, or append it when the README has none yet."""
    b, e = readme.find(cfg["begin_marker"]), readme.find(cfg["end_marker"])
    if b != -1 and e > b:
        return readme[:b] + section + readme[e + len(cfg["end_marker"]):]
    return readme.rstrip("\n") + "\n\n" + section + "\n"


def readme_merge_total(readme: str, cfg: dict) -> int | None:
    b, e = readme.find(cfg["begin_marker"]), readme.find(cfg["end_marker"])
    if b == -1 or e < b:
        return None
    col = cfg["columns"].index("Merges")
    for line in readme[b:e].splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and cells[0] == cfg["total_label"]:
            return int(cells[col])
    return None


def build(cfg: dict, root: Path, end: dt.datetime) -> tuple[str, int]:
    since = end - dt.timedelta(days=cfg["window_days"])
    prefix = json.loads((HERE / "config.json").read_text(encoding="utf-8")).get("pr_branch_prefix", "orchestra/")
    prs = orchestra_prs(git_merges(root, since, end), cfg, prefix, since, end)
    state_path = main_checkout(root) / cfg["state_relative"]
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return render(cfg, compute(cfg, prs, state, since), end), len(prs)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--print", action="store_true", help="show the section, write nothing")
    ap.add_argument("--check", action="store_true", help="exit 1 if README's merge total differs from git's")
    ap.add_argument("--now", help="window end, ISO (default: now); for repeatable output")
    a = ap.parse_args(argv)
    cfg = load_settings()
    end = dt.datetime.fromisoformat(a.now) if a.now else dt.datetime.now().replace(microsecond=0)
    section, merges = build(cfg, ROOT, end)
    readme_path = ROOT / cfg["readme"]
    readme = readme_path.read_text(encoding="utf-8")
    if a.check:
        have = readme_merge_total(readme, cfg)
        print(f"git: {merges} Orchestra PR merges; README: {have}")
        return 0 if have == merges else 1
    if a.print:
        print(section)
        return 0
    written = splice(readme, section, cfg)
    readme_path.write_text(written, encoding="utf-8", newline="")
    have = readme_merge_total(written, cfg)
    print(f"{cfg['readme']}: stats section written; git: {merges} Orchestra PR merges; README: {have}")
    return 0 if have == merges else 1


if __name__ == "__main__":
    sys.exit(main())
