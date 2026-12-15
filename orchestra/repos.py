"""Which git repo a task works in (Chuen, 13 Dec 2026: "build both": Orchestra works on MMIA too).

A task may carry a `<repo_header>: <name>` header (config repo_header, "Repo"). Config `repos`
maps each name to where that repo is and how work lands there:

    path          the repo's main checkout
    land_on       the branch PASSes are merged onto (never the checkout's HEAD by accident)
    python        its venv python, relative to the checkout (gate commands say {python})
    venv_dir      the git-ignored venv folder linked into each worktree, so {python} runs there
    link_dirs     other git-ignored folders linked into each worktree the same way (data a run
                  needs, e.g. MMIA's scans and its TotalSegmentator env; Chuen, 16 Dec 2026)
    gate          the repo's own checks: re-run in the integration tree after the task's gate,
                  and the gate the planner gives a task for that repo
    push          whether the runner may push the landing branch after a merge
    never_commit  paths no merge may add or change there ("dir/" = a folder, else a glob;
                  with no "/" inside, it matches at any depth, as .gitignore does)
    about         one line on what the repo is, for the lane prompt and the planner's classifier

No header (or an empty one) is the home repo, the one the runner itself lives in, exactly as
before: the main checkout's HEAD is the base and the default branch is landed and pushed. An
unknown name is no repo at all: the runner parks such a task and says why. Nothing here runs
git or reads files; never imports runner.py.
"""
from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Target:
    name: str                      # "" = the home repo
    path: Path
    land_on: str | None = None     # None = the main checkout's HEAD (the home repo, as before)
    python: str = ""
    venv_dir: str = ""
    link_dirs: tuple = field(default_factory=tuple)
    gate: tuple = field(default_factory=tuple)
    push: bool = True
    never_commit: tuple = field(default_factory=tuple)
    about: str = ""

    @property
    def home(self) -> bool:
        return not self.name

    @property
    def worktrees(self) -> Path:
        """<parent>/<repo folder>-wt: the same rule the home repo's WORKTREES has always used."""
        return self.path.parent / f"{self.path.name}-wt"

    @property
    def land_ref(self) -> str:
        """What tasks branch from and merge onto: the landing branch, else HEAD."""
        return f"refs/heads/{self.land_on}" if self.land_on else "HEAD"

    @property
    def label(self) -> str:
        """`mmia (chuen/accurate-physics)`; "" for the home repo."""
        return f"{self.name} ({self.land_on})" if self.name and self.land_on else self.name

    def gate_commands(self, placeholder: str = "{python}") -> list[str]:
        return [str(c).replace(placeholder, self.python) for c in self.gate if str(c).strip()]


def header_name(cfg: dict) -> str:
    return str(cfg.get("repo_header") or "").strip()


def name_of(fields: dict, cfg: dict) -> str:
    """The repo a task names (its fields keyed in lower case, as the runner parses them), or ""."""
    h = header_name(cfg)
    return str(fields.get(h.lower(), "") if h else "").strip()


def home(repo: Path, cfg: dict) -> Target:
    return Target("", Path(repo), None, venv_dir=str(cfg.get("repo_default_venv_dir") or ""))


def _expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(p))))


def named(name: str, cfg: dict) -> Target | None:
    """The configured repo called `name` (case-insensitive), or None."""
    table = cfg.get("repos") or {}
    key = next((k for k in table if str(k).lower() == str(name).strip().lower()), None)
    spec = table.get(key) if key is not None else None
    if not isinstance(spec, dict) or not spec.get("path"):
        return None
    return Target(name=str(key), path=_expand(spec["path"]), land_on=str(spec.get("land_on") or "") or None,
                  python=str(spec.get("python") or ""),
                  venv_dir=str(spec.get("venv_dir") or cfg.get("repo_default_venv_dir") or ""),
                  link_dirs=tuple(str(d) for d in spec.get("link_dirs") or [] if str(d).strip()),
                  gate=tuple(str(c) for c in spec.get("gate") or []), push=bool(spec.get("push", False)),
                  never_commit=tuple(str(p) for p in spec.get("never_commit") or []),
                  about=str(spec.get("about") or ""))


def resolve(fields: dict, cfg: dict, home_repo: Path) -> tuple[Target | None, str | None]:
    """(target, None), or (None, why it can't run) for a name not in config repos."""
    name = name_of(fields, cfg)
    if not name:
        return home(home_repo, cfg), None
    t = named(name, cfg)
    if t is None:
        known = ", ".join(sorted(cfg.get("repos") or {})) or "none"
        return None, str(cfg.get("repo_unknown_why") or "unknown repo {name!r} (configured: {known})").format(
            name=name, known=known, header=header_name(cfg))
    return t, None


def all_gate_commands(cfg: dict) -> set[str]:
    """Every configured repo's gate commands, {python} filled in: Chuen's own config, so a task
    from a non-human source may use exactly these (orchestra/unattended.py)."""
    out: set[str] = set()
    for name in cfg.get("repos") or {}:
        t = named(name, cfg)
        if t:
            out |= {c.strip() for c in t.gate_commands(str(cfg.get("repo_python_placeholder") or "{python}"))}
    return out


def _blocked(path: str, pat: str) -> bool:
    p = path.replace("\\", "/").strip("/")
    pat = pat.replace("\\", "/").strip()
    if not pat:
        return False
    if pat.endswith("/"):
        d = pat.strip("/")
        if "/" in d:  # dist/demo/: anchored at the repo root
            return p == d or p.startswith(d + "/")
        return d in p.split("/")[:-1] or p == d  # samples/: a folder of that name at any depth
    if "/" in pat.strip("/"):
        return fnmatch.fnmatchcase(p, pat.strip("/"))
    return fnmatch.fnmatchcase(p.rsplit("/", 1)[-1], pat)


def never_commit_hits(files, patterns) -> list[str]:
    """The files (repo-relative) that match one of the never-commit patterns, sorted."""
    pats = [str(p) for p in patterns or [] if str(p).strip()]
    return sorted({f for f in files if f and any(_blocked(f, p) for p in pats)})
