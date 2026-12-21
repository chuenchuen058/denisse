"""Re-plan the autopilot's drafts whose spec planner never answered.

    .venv\\Scripts\\python.exe orchestra\\respec.py            # list them; changes nothing
    .venv\\Scripts\\python.exe orchestra\\respec.py --apply    # re-plan them

A draft whose Planner line carries config autopilot_spec words.no_planner ("no spec (planner: ...)")
is one where the planner timed out or errored, not one with a question for Chuen. The autopilot
now retries those itself (atrium/autopilot.py, autopilot_spec max_planner_retries); this is for the
drafts filed before that, or after the retries ran out.

Print-only by default: each such draft, and whether it could become Queue: auto. With --apply the
planner (atrium/autopilot_spec.py grill, the local model) is asked again for each one whose only
draft reason was the missing spec, and the file is rewritten to Queue: auto, spec in the body, only
when the new spec is not waiting on Chuen and has no decision only Chuen can make. Every other file
is left exactly as it was. The draft's idea is read back through the config's own body templates
(autopilot_body, autopilot_source_line), so the planner sees what the autopilot gave it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))
import runner as R  # noqa: E402
from atrium import autopilot as AP  # noqa: E402


@dataclass
class Draft:
    path: Path
    planner: str       # the Planner line's why
    eligible: bool     # its only draft reason was the missing spec: it would have been Queue: auto
    why: str           # why it can or can't be re-planned into an auto task


def _mark(cfg: dict) -> str:
    """The fixed start of words.no_planner, before its {why}: what every such draft's Planner line holds."""
    return str(cfg["autopilot_spec"]["words"]["no_planner"]).split("{why}")[0]


def _template_regex(template: str, groups: tuple[str, ...]) -> re.Pattern:
    """A config template as a regex, each {name} in `groups` a lazy named group, other {x} anything."""
    out, pos = [], 0
    for m in re.finditer(r"\{(\w+)\}", template):
        out.append(re.escape(template[pos:m.start()]))
        out.append(f"(?P<{m.group(1)}>.*?)" if m.group(1) in groups else ".*?")
        pos = m.end()
    out.append(re.escape(template[pos:]))
    return re.compile("".join(out), re.S)


def _body_parts(text: str, cfg: dict) -> dict | None:
    """text, source, origin, context, why read back out of an autopilot task through autopilot_body."""
    tpl = str(cfg["autopilot_body"])
    # {text} starts the body; anchor it after the Source line so it doesn't swallow the header block
    m = _template_regex(tpl, ("text", "source", "origin", "context", "why")).search(text, _body_start(text, cfg))
    return m.groupdict() if m else None


def _body_start(text: str, cfg: dict) -> int:
    """Where the body begins: after the Source line (autopilot_source_line) if there is one, else the headers."""
    src = cfg.get("autopilot_source_line")
    if src:
        m = re.search("^" + _template_regex(str(src), ()).pattern + "$", text, re.M)
        if m:
            return m.end() + 2  # the blank line after it
    m = re.search(r"\n\n", text)
    return m.end() if m else 0


def _source_line(text: str, cfg: dict) -> tuple[str, str] | None:
    """(source, where) from the Source line, else None."""
    src = cfg.get("autopilot_source_line")
    if not src:
        return None
    m = re.search("^" + _template_regex(str(src), ("source", "where")).pattern + "$", text, re.M)
    return (m.group("source"), m.group("where")) if m else None


def find(queue: Path, cfg: dict) -> list[Draft]:
    """The queued drafts whose Planner line says the spec planner never answered."""
    mark, out = _mark(cfg), []
    for p in sorted(Path(queue).glob("*.md")):
        if p.name.endswith(".report.md"):
            continue
        try:
            task, text = R.parse_task(p), p.read_text(encoding="utf-8")
        except OSError:
            continue
        if task.auto:
            continue
        parts = _body_parts(text, cfg)
        if not parts or mark not in parts["why"]:
            continue
        why = parts["why"]
        # spec_for files "draft: <no spec>" only when the task was otherwise auto; any other draft
        # reason comes first as "draft: <reason>; <no spec>", and that reason still stands.
        eligible = bool(re.search(r"(?:^|; )draft: " + re.escape(mark), why))
        out.append(Draft(p, why, eligible, "re-plannable into Queue: auto" if eligible
                         else "stays a draft whatever the planner says: " + why.split(mark)[0].rstrip("; ")))
    return out


def candidate(d: Draft, cfg: dict) -> tuple[AP.Candidate, dict, list[str], str]:
    """(candidate, classifier reading, gate, title) as the autopilot had them when it filed the draft."""
    task, text = R.parse_task(d.path), d.path.read_text(encoding="utf-8")
    parts = _body_parts(text, cfg) or {}
    names = {v: k for k, v in (cfg.get("autopilot_source_names") or {}).items()}
    src_line = _source_line(text, cfg)
    origin = src_line[1] if src_line else parts.get("origin", "")
    repo = task.fields.get(str(cfg.get("repo_header") or "").lower(), "")
    c = AP.Candidate(names.get(parts.get("source", ""), parts.get("source", "")), origin,
                     " ".join(parts.get("text", "").split()), context=parts.get("context", ""), repo=repo)
    cls = {"title": task.title, "files": [], "repo_only": d.eligible, "actionable": True}
    return c, cls, task.gate_commands, task.title


def rewrite(d: Draft, spec: dict, cfg: dict, at: dt.datetime) -> None:
    """The draft as Queue: auto: the spec above the idea (as make_body puts it), the Planner line's
    missing-spec reason replaced by autopilot_spec respec_why. Written whole, then swapped in."""
    from atrium import autopilot_spec
    text = d.path.read_text(encoding="utf-8")
    head_end = text.find("\n\n")
    head = re.sub(r"(?mi)^(Queue:\s*)draft\s*$", r"\1auto", text[:head_end], count=1)
    start = _body_start(text, cfg)
    body = text[start:]
    note = str(AP.spec_setting(cfg, "respec_why")).format(at=at.isoformat(timespec="minutes"))
    # an eligible draft's reason ends its Planner why (spec_for: "<lane why>; draft: <no spec>")
    reason = d.planner[d.planner.rfind("draft: " + _mark(cfg)):]
    body = body.replace(reason, note, 1)
    new = head + text[head_end:start] + autopilot_spec.render(spec, cfg) + "\n\n" + body
    tmp = d.path.with_suffix(".respec.tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, d.path)


def apply(drafts: list[Draft], cfg: dict, *, vault: Path | None, repo: Path, at: dt.datetime, ask=None,
          say=print) -> list[Path]:
    """Re-plan each eligible draft; rewrite it to Queue: auto when the new spec needs nobody. Returns those."""
    from atrium import autopilot_spec
    done = []
    for d in drafts:
        if not d.eligible:
            continue
        c, cls, gate, _title = candidate(d, cfg)
        try:
            spec = autopilot_spec.grill(c, cls, cfg, vault=vault, repo=repo, gate=gate, ask=ask)
        except Exception as e:  # noqa: BLE001 -- the planner still can't answer: the draft stays as it is
            say(f"  {d.path.name}: planner still failed ({type(e).__name__}: {str(e)[:120]}); left a draft")
            continue
        owner = [x["question"] for x in spec["decisions"] if x.get("owner")]
        if spec["waiting"] or owner:
            say(f"  {d.path.name}: new spec needs Chuen ({spec['question'] or '; '.join(owner)}); left a draft")
            continue
        rewrite(d, spec, cfg, at)
        say(f"  {d.path.name}: re-planned -> Queue: auto")
        done.append(d.path)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Re-plan autopilot drafts whose spec planner never answered.")
    ap.add_argument("--apply", action="store_true",
                    help="ask the planner again and rewrite to Queue: auto those that come back needing nobody")
    args = ap.parse_args(argv)
    cfg = R.load_config()
    drafts = find(R.QUEUE, cfg)
    print(f"{len(drafts)} draft(s) with no spec; {sum(d.eligible for d in drafts)} re-plannable into Queue: auto")
    for d in drafts:
        print(f"  {d.path.name}: {d.why}")
    if not args.apply:
        print("print-only; --apply re-plans the re-plannable ones")
        return 0
    vault = Path(os.path.expandvars(os.path.expanduser(cfg.get("vault_dir", "") or "")))
    vault = vault if cfg.get("vault_dir") and vault.is_dir() else None
    done = apply(drafts, cfg, vault=vault, repo=R.REPO, at=dt.datetime.now().replace(microsecond=0))
    print(f"{len(done)} rewritten to Queue: auto")
    return 0


if __name__ == "__main__":
    sys.exit(main())
