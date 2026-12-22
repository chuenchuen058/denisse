"""Print `git worktree remove` lines for worktrees that are safe to remove.

Read-only: it never removes anything. A worktree is listed only when its
branch is already an ancestor of the base branch (nothing unmerged) and its
status is clean (no uncommitted or untracked files). The main checkout, the
worktree you run this from, locked and detached worktrees are never listed.
Squash-merged branches are not ancestors, so they are skipped, not guessed at.

    python scripts/list_stale_worktrees.py [--repo PATH] [--base BRANCH]
"""
import argparse
import subprocess
import sys
from pathlib import Path


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return r.returncode, r.stdout.strip()


def default_base(repo):
    """The remote's default branch, else the first of master/main that exists."""
    code, out = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if code == 0 and out:
        return out.split("/", 1)[-1]
    for name in ("master", "main"):
        if git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}")[0] == 0:
            return name
    return None


def parse_worktrees(porcelain):
    """Porcelain output -> list of dicts (path, branch, detached, locked, prunable)."""
    rows, cur = [], None
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            cur = {"path": line[len("worktree "):], "branch": None,
                   "detached": False, "locked": False, "prunable": False}
            rows.append(cur)
        elif cur is None:
            continue
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch "):].removeprefix("refs/heads/")
        elif line == "detached":
            cur["detached"] = True
        elif line.startswith("locked"):
            cur["locked"] = True
        elif line.startswith("prunable"):
            cur["prunable"] = True
    return rows


def same_path(a, b):
    return Path(a).resolve() == Path(b).resolve()


def removable(repo, base):
    """(removable worktrees, [(path, reason)] skipped) for the repo."""
    code, out = git(repo, "worktree", "list", "--porcelain")
    if code != 0:
        raise SystemExit(f"not a git repository: {repo}")
    rows = parse_worktrees(out)
    here = git(repo, "rev-parse", "--show-toplevel")[1]
    keep, skipped = [], []
    for i, wt in enumerate(rows):
        path, branch = wt["path"], wt["branch"]
        if i == 0:
            continue  # the main checkout is always first and never removable
        reason = None
        if same_path(path, here):
            reason = "current worktree"
        elif wt["locked"]:
            reason = "locked"
        elif wt["prunable"]:
            reason = "directory missing (git worktree prune handles it)"
        elif wt["detached"] or not branch:
            reason = "detached HEAD"
        elif branch == base:
            reason = f"on base branch {base}"
        elif git(repo, "merge-base", "--is-ancestor", branch, base)[0] != 0:
            reason = "unmerged"
        elif git(path, "status", "--porcelain")[1]:
            reason = "dirty"
        if reason:
            skipped.append((path, reason))
        else:
            keep.append(wt)
    return keep, skipped


def quote(path):
    return f'"{path}"' if " " in path else path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=".", help="any checkout of the repo")
    ap.add_argument("--base", help="branch work must be merged into (default: remote default branch)")
    args = ap.parse_args(argv)
    base = args.base or default_base(args.repo)
    if not base:
        print("cannot find a base branch; pass --base", file=sys.stderr)
        return 2
    keep, skipped = removable(args.repo, base)
    for wt in keep:
        print(f"git worktree remove {quote(wt['path'])}")
    print(f"# {len(keep)} removable, {len(skipped)} skipped (base: {base})", file=sys.stderr)
    for path, reason in skipped:
        print(f"#   skipped {path}: {reason}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
