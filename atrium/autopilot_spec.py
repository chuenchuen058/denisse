"""Spec grilling: before the autopilot queues a task, a planner step writes its spec (task
2026-12-16T1300; the second idea taken from erkamyaman/sleepytoken, MIT, not installed or vendored).

    spec = grill(c, cls, cfg, vault=..., repo=..., gate=[...], ask=...)
    spec["waiting"]   # True: too many decisions only guessed; ask Chuen, don't build
    render(spec, cfg) # the spec as the task body's first part

The planner (the local model through local_llm, config autopilot_spec: prompt, example, model)
gets the idea, where it came from, and evidence lines from Chuen's own notes and the repo (the
note and line it came from, the notes of evidence_notes, the files the classifier named; lines
sharing words with the idea). It answers a goal, a done-when check, the files, the gate, the risks
and the open decisions, each decision with the answer and the note or file and the exact words
that back it. A decision is backed only if that quote (at least min_quote_chars) is really in that
file under the vault or the repo; every other answer is marked GUESS here, whatever the model said.
With more than max_guesses guessed decisions (or a share above max_guess_share), or no done-when
check, the idea goes to Chuen as one question (a Queue: draft task titled with it, which the runner
lists in hot.md "Waiting on Chuen") instead of being built. The prompt, the thresholds, the spec's
length and every word of the rendered spec are config.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from atrium import autopilot as AP


def _c(cfg: dict) -> dict:
    return cfg.get("autopilot_spec") or {}


def _norm(s: str) -> str:
    return " ".join(str(s).lower().split())


def _words(s: str, sc: dict) -> set:
    n = int(sc.get("min_word_chars", 4))
    return {w for w in re.findall(r"[^\W_]+", str(s).lower()) if len(w) >= n}


def resolve(src: str, vault: Path | None, repo: Path) -> Path | None:
    """The file a decision cites (a vault-relative note, with or without .md or [[ ]], or a
    repo-relative file; a trailing :line is ignored), only if it exists inside its root."""
    s = str(src or "").strip().strip("`").strip()
    link = s.startswith("[[")
    s = re.sub(r"^\[\[|\]\]$", "", s).split("|")[0].strip()
    if link:  # [[note#heading]], as the vault_ideas context shows its notes: the note is the file
        s = s.split("#")[0].strip()
    s = re.sub(r":\d+(?:-\d+)?$", "", s).replace("\\", "/").strip()
    if not s:
        return None
    for root in [r for r in (vault, repo) if r is not None]:
        root = Path(root).resolve()
        for cand in (root / s, root / (s + ".md")):
            try:
                p = cand.resolve()
            except OSError:
                continue
            if p.is_file() and p.is_relative_to(root):
                return p
    return None


def backed(d: dict, vault: Path | None, repo: Path, sc: dict) -> tuple[bool, str]:
    """(True, the file) when the decision's quote is in the file it cites; else (False, why)."""
    quote = _norm(d.get("quote") or "")
    if len(quote) < int(sc.get("min_quote_chars", 12)):
        return False, "no quote"
    p = resolve(d.get("source") or "", vault, repo)
    if p is None:
        return False, "source not found"
    if quote not in _norm(AP._read(p)):
        return False, "quote not in source"
    return True, str(d.get("source"))


def evidence(c, cls: dict, cfg: dict, vault: Path | None, repo: Path) -> str:
    """Lines from Chuen's own notes and the repo for the planner, each `path:line: text`: the lines
    around the one the idea came from, then the lines of evidence_notes and the named files that
    share the most words with it. At most evidence_lines lines and evidence_chars characters."""
    sc = _c(cfg)
    want = _words(f"{c.text} {cls.get('title') or ''}", sc)
    out: list[str] = []
    near = int(sc.get("evidence_around", 3))
    origin = resolve(c.origin, vault, repo)
    if origin is not None and c.line:
        lines = AP._read(origin).splitlines()
        rel = _rel(origin, vault, repo)
        for n in range(max(1, c.line - near), min(len(lines), c.line + near) + 1):
            if lines[n - 1].strip():
                out.append(f"{rel}:{n}: {lines[n - 1].strip()}")
    scored = []
    files = [(vault, n) for n in sc.get("evidence_notes") or [] if vault is not None]
    files += [(repo, f) for f in cls.get("files") or [] if str(f).strip()]
    for root, name in files:
        p = resolve(name, root, root)
        if p is None or p == origin:
            continue
        rel = _rel(p, vault, repo)
        for n, line in enumerate(AP._read(p).splitlines(), 1):
            hit = len(want & _words(line, sc))
            if hit >= int(sc.get("evidence_min_shared", 2)):
                scored.append((-hit, rel, n, line.strip()))
    scored.sort()
    out += [f"{rel}:{n}: {line}" for _h, rel, n, line in scored[: int(sc.get("evidence_lines", 20))]]
    text, room = [], int(sc.get("evidence_chars", 4000))
    for line in out:
        line = line[: int(sc.get("evidence_line_chars", 300))]
        if room - len(line) < 0:
            break
        text.append(line)
        room -= len(line) + 1
    return "\n".join(text) or "-"


def _rel(p: Path, vault: Path | None, repo: Path) -> str:
    for root in [r for r in (vault, repo) if r is not None]:
        try:
            return p.resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            continue
    return p.as_posix()


def model_ask(prompt: str, cfg: dict) -> dict:
    """The planner's JSON answer, shaped like config autopilot_spec.example; raises on any failure."""
    sc = _c(cfg)
    if str(AP.ROOT) not in sys.path:
        sys.path.insert(0, str(AP.ROOT))
    import local_llm
    import model_routing
    import ollama_output
    job = sc.get("routing_job") or cfg.get("autopilot_routing_job")
    model = model_routing.model_for(job, sc.get("model") or cfg["autopilot_model"])
    body = {"model": model, "stream": False, "format": ollama_output.schema_from_example(sc["example"]),
            "messages": [{"role": "user", "content": prompt}],
            "options": sc.get("model_options") or cfg["autopilot_model_options"]}
    base, _, rest = (sc.get("model_url") or cfg["autopilot_model_url"]).partition("/api/")
    data = local_llm.http(base, "/api/" + rest, body, job=job,
                          timeout=float(sc.get("model_timeout_s") or cfg["autopilot_model_timeout_s"]))
    return json.loads((data.get("message") or {}).get("content") or "")


def _list(v) -> list[str]:
    if isinstance(v, str):
        v = [v]
    return [" ".join(str(x).split()) for x in v or [] if str(x).strip()]


def grill(c, cls: dict, cfg: dict, *, vault: Path | None, repo: Path, gate: list[str], ask=None) -> dict:
    """The spec of one picked idea, every decision checked against the file it cites. `ask(prompt,
    cfg) -> dict` is the planner (model_ask by default; tests inject one). Raises when the planner
    gives no usable answer: the caller decides what an ungrilled idea becomes."""
    sc = _c(cfg)
    ask = ask or model_ask
    prompt = str(sc["prompt"]).format(
        text=c.text, source=cfg.get("autopilot_source_names", {}).get(c.source, c.source), where=c.where,
        context=c.context or "-", title=cls.get("title") or "-", files=", ".join(_list(cls.get("files"))) or "-",
        repo=c.repo or "-", gate="\n".join(gate) or "-", evidence=evidence(c, cls, cfg, vault, repo),
        max_decisions=int(sc.get("max_decisions", 5)),
        owner_kinds="; ".join(sc.get("owner_kinds") or []) or "-")
    raw = ask(prompt, cfg)
    if not isinstance(raw, dict):
        raise ValueError("planner answer is not an object")
    n = int(sc.get("max_items", 5))
    decisions = []
    for d in (raw.get("decisions") or [])[: int(sc.get("max_decisions", 5))]:
        if not isinstance(d, dict) or not str(d.get("question") or "").strip():
            continue
        ok, why = backed(d, vault, repo, sc)
        decisions.append({"question": " ".join(str(d["question"]).split()),
                          "answer": " ".join(str(d.get("answer") or "").split()),
                          "source": str(d.get("source") or ""), "quote": " ".join(str(d.get("quote") or "").split()),
                          "backed": ok, "why": why,
                          # only Chuen can make it (config owner_kinds); an engineering call is the lane's to make
                          "owner": _owner(d, sc)})
    spec = {"goal": " ".join(str(raw.get("goal") or c.text).split()),
            "done_when": " ".join(str(raw.get("done_when") or "").split()),
            "files": _list(raw.get("files"))[:n] or _list(cls.get("files"))[:n],
            "gate": _list(raw.get("gate"))[:n] or list(gate),
            "risks": _list(raw.get("risks"))[:n],
            "decisions": decisions,
            "question": " ".join(str(raw.get("question") or "").split())}
    guesses = sum(1 for d in decisions if not d["backed"] and d["owner"])
    spec["guesses"] = guesses
    share = guesses / len(decisions) if decisions else 0.0
    spec["waiting"] = (not spec["done_when"] or guesses > int(sc.get("max_guesses", 1))
                       or share > float(sc.get("max_guess_share", 0.5)))
    if spec["waiting"] and not spec["question"]:
        first = next((d["question"] for d in decisions if not d["backed"] and d["owner"]), "")
        spec["question"] = first or str(sc.get("default_question", "{text}?")).format(text=c.text)
    return spec


def _owner(d: dict, sc: dict) -> bool:
    """Whether only Chuen can make this decision. The planner says so per decision (its `owner`
    field, judged against config owner_kinds); a missing answer falls back to owner_default."""
    v = d.get("owner")
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        return v.strip().lower() == "true"
    return bool(sc.get("owner_default", True))


def _cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def render(spec: dict, cfg: dict) -> str:
    """The spec as markdown (config autopilot_spec.words), every field cut to field_chars."""
    sc = _c(cfg)
    w, n = sc["words"], int(sc.get("field_chars", 300))
    out = [w["heading"], "", w["goal"].format(text=_cut(spec["goal"], n)),
           w["done_when"].format(text=_cut(spec["done_when"], n) if spec["done_when"] else w["guess"]),
           w["files"].format(text=", ".join(f"`{f}`" for f in spec["files"]) or w["guess"]),
           w["gate"].format(text="; ".join(f"`{g}`" for g in spec["gate"]) or w["guess"])]
    if spec["risks"]:
        out += [w["risks"]] + [f"- {_cut(r, n)}" for r in spec["risks"]]
    if spec["decisions"]:
        out.append(w["decisions"])
        for d in spec["decisions"]:
            tag = (w["backed"].format(source=d["source"], quote=_cut(d["quote"], n)) if d["backed"]
                   else w["guess_tag"].format(why=d["why"]) if d.get("owner", True)
                   else w.get("engineering_tag", w["guess_tag"]).format(why=d["why"]))
            out.append(w["decision"].format(question=_cut(d["question"], n), answer=_cut(d["answer"], n) or "-", tag=tag))
    return "\n".join(out)


def waiting_title(spec: dict, cfg: dict) -> str:
    """The one-line question for Chuen, as a draft task's title (hot.md "Waiting on Chuen")."""
    sc = _c(cfg)
    q = " ".join(spec["question"].split())
    return _cut(str(sc["waiting_title"]).format(question=q), int(sc.get("waiting_title_chars", 120)))
