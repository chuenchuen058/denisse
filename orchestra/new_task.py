"""Create a task file from .review/TEMPLATE.md.

    python orchestra\\new_task.py "Fix tray restart" --priority urgent --weight heavy
    python orchestra\\new_task.py "Summarise week 5" --auto --body-file brief.md \\
        --gate ".venv\\Scripts\\python.exe scripts\\run_checks.py --fast" --from agent-hub

Or from Python, for any agent that hands work to Orchestra (Chuen, 9 Nov 2026: every
agent's work goes through the queue, so it shows in runner.log, STATE_NOW and the hub):

    from orchestra.new_task import create
    path = create("Summarise week 5", body="...", gate=["..."], auto=True, source="agent-hub")
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:  # imported as orchestra.new_task too
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import unattended  # noqa: E402  (orchestra/unattended.py: who may run unattended)

# ORCHESTRA_REPO: the checkout whose queue it is, as for the runner (the hub's tests point it at a temp repo).
REVIEW = Path(os.environ.get("ORCHESTRA_REPO") or Path(__file__).resolve().parent.parent) / ".review"
PRIORITIES = ("urgent", "normal")
WEIGHTS = ("light", "heavy")
def _config_value(key: str, ok):
    """orchestra/config.json's value for key, else config_defaults.json's, if ok(value); else None."""
    here = Path(__file__).resolve().parent
    for name in ("config.json", "config_defaults.json"):
        try:
            value = json.loads((here / name).read_text(encoding="utf-8")).get(key)
        except (OSError, ValueError, AttributeError):
            continue
        if ok(value):
            return value
    return None


def _bugfix_kinds() -> tuple[str, ...]:
    """Kinds that mean a bug or error fix (config bugfix_kinds; the runner weighs them toward bugfix_lane)."""
    kinds = _config_value("bugfix_kinds", lambda v: isinstance(v, list) and all(isinstance(k, str) for k in v))
    return tuple(k.lower() for k in kinds) if kinds else ()


def auto_lane() -> str | None:
    """The Lane: word that has the runner pick the lane at dispatch (config lane_auto_word), or None."""
    word = _config_value("lane_auto_word", lambda v: isinstance(v, str) and v.strip())
    return word.strip().lower() if word else None


def unattended_rules() -> dict:
    """The config keys orchestra/unattended.py reads, plus the keys unattended_source_keys names."""
    rules = {k: _config_value(k, lambda v: v is not None) for k in unattended.KEYS}
    for k in rules.get("unattended_source_keys") or []:
        rules[k] = _config_value(k, lambda v: isinstance(v, str))
    return rules


def work_header() -> str | None:
    """The header naming the work kind for the runner's lane pick (config lane_work_header)."""
    return _config_value("lane_work_header", lambda v: isinstance(v, str) and v.strip())


KINDS = ("work", "maintenance", *_bugfix_kinds())
TITLE_PLACEHOLDER = "<short title, what will be true when done>"
SAME_TITLE_DAYS = 14


def norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def first_title(p: Path) -> str:
    try:
        line = p.read_text(encoding="utf-8").lstrip().splitlines()[0]
    except (OSError, IndexError):
        return ""
    return line[2:] if line.startswith("# ") else ""


def same_title(title: str, review: Path | None = None) -> list[Path]:
    """Tasks queued, parked or archived in the last SAME_TITLE_DAYS with this title. Only a
    hint: follow-ups reuse titles legitimately (Thomas's title-only check blocked 4 new
    tasks). The runner refuses exact repeats by content hash."""
    review = Path(review) if review else REVIEW
    cutoff = (dt.date.today() - dt.timedelta(days=SAME_TITLE_DAYS)).isoformat()
    places = [review / "queue", review / "parked"]
    places += [d for d in (review / "archive").glob("*") if d.is_dir() and d.name >= cutoff]
    out = []
    for d in places:
        for p in d.glob("*.md") if d.exists() else []:
            if not p.name.endswith(".report.md") and norm(first_title(p)) == norm(title):
                out.append(p)
    return out


def work_category(work: str | None) -> str | None:
    """The exam category for a work kind (code-edit, debug, ...; hub kinds like code_change map)."""
    if not work:
        return None
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from orchestra.exams.lane_for import category_for
    return category_for(work)


def default_lane(work: str | None, title: str) -> str:
    """The best-scoring working lane for the work (orchestra/exams), else claude. Used only when
    config has no lane_auto_word; otherwise new tasks are Lane: auto and the runner picks."""
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from orchestra.exams.lane_for import lane_for
    return lane_for(work, title)


def render(title: str, *, body: str | None = None, gate: list[str] | None = None, priority: str = "normal",
           weight: str = "light", kind: str = "work", lane: str = "claude", auto: bool = False,
           source: str | None = None, review: Path | None = None, when: dt.datetime | None = None,
           work: str | None = None, headers: dict | None = None) -> str:
    """The task file's text: the template with the title, headers, and (if given) the body and
    the gate commands filled in. `headers`: more `Name: value` lines after Written:/From: (the
    planner's Repo: and Plan-Item:), in order; an empty value is left out."""
    for value, allowed, what in ((priority, PRIORITIES, "priority"), (weight, WEIGHTS, "weight"),
                                 (kind, KINDS, "kind")):
        if value not in allowed:
            raise ValueError(f"{what} must be one of {', '.join(allowed)}, not {value!r}")
    title = " ".join(str(title).split())
    if not title:
        raise ValueError("a task needs a title")
    when = when or dt.datetime.now()
    review = Path(review) if review else REVIEW
    text = (review / "TEMPLATE.md").read_text(encoding="utf-8")
    text = text.replace(TITLE_PLACEHOLDER, title)
    for key, val in (("Queue", "auto" if auto else "draft"), ("Priority", priority),
                     ("Weight", weight), ("Kind", kind), ("Lane", lane),
                     ("Written", when.strftime("%Y-%m-%dT%H:%M"))):
        text = re.sub(rf"^{key}:.*$", lambda _m, k=key, v=val: f"{k}: {v}", text, count=1, flags=re.M)
    if source:
        text = re.sub(r"^(Written:.*)$", lambda m: f"{m.group(1)}\nFrom: {' '.join(source.split())}", text,
                      count=1, flags=re.M)
    extra = [f"{k}: {' '.join(str(v).split())}" for k, v in (headers or {}).items() if str(k).strip() and str(v).strip()]
    if extra:  # after From: if there is one, else after Written:
        anchor = r"^(From:.*)$" if source else r"^(Written:.*)$"
        text = re.sub(anchor, lambda m: m.group(1) + "\n" + "\n".join(extra), text, count=1, flags=re.M)
    name = work_header() if work else None
    if name:  # the work kind the runner's lane pick scores by (orchestra/lane_pick.py)
        text = re.sub(r"^(Lane:.*)$", lambda m: f"{m.group(1)}\n{name}: {' '.join(work.split())}", text,
                      count=1, flags=re.M)
    head, sep, gate_part = text.partition("\n## Gate")
    if body is not None:
        # The template's placeholder paragraph (<...>) after the headers is the body.
        head = re.sub(r"\n\n<[^>]*>\s*$", lambda _m: "\n\n" + body.strip() + "\n", head, count=1)
    if gate is not None and sep:
        gate_part = "\n```\n" + "\n".join(gate) + "\n```\n"
    return head + sep + gate_part


def create(title: str, *, body: str | None = None, gate: list[str] | None = None, priority: str = "normal",
           weight: str = "light", kind: str = "work", lane: str | None = None, work: str | None = None,
           auto: bool = False, source: str | None = None, review: Path | None = None, say=None,
           headers: dict | None = None) -> Path:
    """Write a new task into <review>/queue and return its path. Never overwrites a task
    someone else wrote. `lane` None: Lane: auto (config lane_auto_word: the runner picks the
    lane at dispatch, scored by `work`), else the best-scoring lane for `work` (exam scores).
    `source` names the agent that handed the work over (a From: header). With a non-human
    source (config, orchestra/unattended.py) and auto, a lane that is not guarded or a gate
    command not of a known shape makes the task Queue: draft, and say() is told why; with no
    lane given such a task gets a guarded lane rather than the runner's pick."""
    say = say or (lambda _s: None)
    review = Path(review) if review else REVIEW
    work_kind = None
    rules = unattended_rules()
    if auto and lane is None and unattended.is_unattended(source, rules) and unattended.first_guarded(rules):
        # Not a person's task: the runner's own pick could land on an unguarded lane.
        lane = unattended.first_guarded(rules)
        say(f"lane: {lane} (a guarded lane: the task is from {source}, not a person)")
    if lane is None and auto_lane():
        lane, work_kind = auto_lane(), work_category(work)
        say(f"lane: {lane} (the runner picks it at dispatch; --lane to choose)")
    elif lane is None:
        lane = default_lane(work, title)
        say(f"lane: {lane} (from exam scores; --lane to choose)")
    for p in same_title(title, review):
        say(f"note: same title as {p}; fine if this is a follow-up")
    refused = unattended.problem(source, lane, gate, rules) if auto else None
    if refused:  # the one place every writer goes through (audit 10 Nov 2026, O5)
        auto = False
        say(f"queue: draft, not auto: {refused}")
    when = dt.datetime.now()
    text = render(title, body=body, gate=gate, priority=priority, weight=weight, kind=kind, lane=lane,
                  auto=auto, source=source, review=review, when=when, work=work_kind, headers=headers)
    stamp = when.strftime("%Y-%m-%dT%H%M")
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50]
    queue = review / "queue"
    queue.mkdir(parents=True, exist_ok=True)
    path = queue / f"{stamp}-{slug}.md"
    n = 2
    while True:
        try:
            with path.open("x", encoding="utf-8") as f:  # never overwrite a task someone else wrote
                f.write(text)
            return path
        except FileExistsError:
            path = queue / f"{stamp}-{slug}-{n}.md"
            n += 1


def model_header(model: str | None) -> dict:
    """{"Model": model} for create(headers=...), or {} for none. ValueError for a value the
    runner would not put on a command line (config claude_model_name_pattern)."""
    model = (model or "").strip()
    if not model:
        return {}
    pattern = _config_value("claude_model_name_pattern", lambda v: isinstance(v, str) and v)
    if pattern and not re.fullmatch(pattern, model):
        raise ValueError(f"--model must be a model alias or id like sonnet or auto, not {model!r}")
    return {"Model": model}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("title")
    ap.add_argument("--priority", choices=PRIORITIES, default="normal")
    ap.add_argument("--weight", choices=WEIGHTS, default="light")
    ap.add_argument("--kind", choices=KINDS, default="work")
    ap.add_argument("--lane", default=None,
                    help="Default: auto (config lane_auto_word: the runner picks the lane at dispatch)")
    ap.add_argument("--work", default=None,
                    help="Kind of work for the lane choice: code-edit, debug, writing, study, extract "
                         "(or a hub kind like code_change). Default: guessed from the title")
    ap.add_argument("--auto", action="store_true",
                    help="Queue: auto straight away (default is draft: fill in the body and gate, then set auto)")
    ap.add_argument("--body-file", default=None, help="the task's body (UTF-8 text), instead of the template's")
    ap.add_argument("--gate", action="append", default=None, help="a gate command (repeat for several)")
    ap.add_argument("--from", dest="source", default=None, help="the agent handing the work over (From: header)")
    ap.add_argument("--model", default=None,
                    help="Claude model for a claude-lane task (a Model: header): an alias such as haiku, sonnet, "
                         "opus or fable pins it; none, or auto, lets config claude_model_by_* choose")
    a = ap.parse_args(argv)
    body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file else None
    try:
        path = create(a.title, body=body, gate=a.gate, priority=a.priority, weight=a.weight, kind=a.kind,
                      lane=a.lane, work=a.work, auto=a.auto, source=a.source, say=print,
                      headers=model_header(a.model))
    except ValueError as e:
        print(f"new_task: {e}", file=sys.stderr)
        return 2
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
