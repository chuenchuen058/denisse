"""Measure how much of a Claude-lane Orchestra run is file re-reading.

Reads one or more Claude Code stream-json lane logs (``.review/reports/<task>.lane.log``)
and splits the run's context into what a code graph could and could not replace.

For every tool result it records the characters returned and how many later API
calls in the same thread carried it again (each later call re-reads the whole
prefix from cache). ``chars / chars_per_token * later_calls`` is that result's
share of the run's cache-read tokens. Summed by category, this gives the upper
bound on what Graphify-style lookups could save: it could at best replace code
exploration (first reads of files the agent did not edit, re-reads, searches),
never reads of files the agent edits (Edit needs a Read first), the task/report
files, or test and git output.

Classification lists (extensions, tool names, shell verbs) live in
``graphify_trial.json`` next to this script.

    .venv\\Scripts\\python.exe scripts\\graphify_trial.py LOG [LOG ...] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE / "graphify_trial.json"


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _result_chars(content) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(b.get("text", "")) for b in content if isinstance(b, dict))
    return 0


def _norm(path: str, cwd: str) -> str:
    p = path.replace("\\", "/")
    c = cwd.replace("\\", "/").rstrip("/") + "/"
    if p.lower().startswith(c.lower()):
        p = p[len(c):]
    return p.lstrip("./") if p.startswith("./") else p


_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")


def _shell_is_read(cmd: str, cfg: dict) -> bool:
    """True when every segment of a (compound) shell command only reads."""
    if "<<" in cmd:  # heredoc: a script is being run or written
        return False
    bare = _QUOTED.sub("Q", cmd)
    segs = [s.strip() for s in re.split(r"&&|\|\||;|\n|\|", bare) if s.strip()]
    neutral = tuple(cfg["shell_neutral_prefixes"])
    segs = [s for s in segs if not (s.startswith(neutral) or _ASSIGN.match(s))]
    if not segs:
        return False
    verbs = cfg["shell_read_verbs"]
    return all(any(s == v or s.startswith(v + " ") for v in verbs) for s in segs)


def _code_paths(cmd: str, cfg: dict) -> set[str]:
    ext = "|".join(re.escape(e) for e in cfg["code_extensions"])
    return {m.replace("\\", "/") for m in re.findall(rf"[\w*/\\.-]+(?:{ext})\b", cmd)}


def _mentions_code(cmd: str, cfg: dict) -> bool:
    return bool(_code_paths(cmd, cfg))


def _parse_log(log: Path) -> dict:
    """Read the stream-json log into calls per thread, usage per call, tool uses and result sizes."""
    st = {"cwd": "", "threads": defaultdict(list), "usage": {}, "uses": {}, "results": {}, "final": {}}
    with log.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            _apply_event(st, ev)
    return st


def _apply_event(st: dict, ev: dict) -> None:
    t = ev.get("type")
    if t == "system" and ev.get("subtype") == "init":
        st["cwd"] = ev.get("cwd", "")
    elif t == "assistant":
        _record_assistant(st, ev)
    elif t == "user":
        for b in (ev.get("message", {}).get("content") or []):
            if isinstance(b, dict) and b.get("type") == "tool_result":
                st["results"][b["tool_use_id"]] = _result_chars(b.get("content"))
    elif t == "result":
        st["final"] = ev


def _record_assistant(st: dict, ev: dict) -> None:
    msg = ev.get("message", {})
    thread = ev.get("parent_tool_use_id")
    mid = msg.get("id")
    if mid and mid not in st["usage"]:
        st["threads"][thread].append(mid)
        st["usage"][mid] = msg.get("usage", {})
    idx = len(st["threads"][thread]) - 1
    for b in msg.get("content", []):
        if b.get("type") == "tool_use":
            st["uses"][b["id"]] = {"name": b["name"], "input": b.get("input", {}),
                                   "thread": thread, "call": idx}


def _edited_files(uses: dict, cfg: dict, cwd: str) -> set:
    edited = set()
    for u in uses.values():
        if u["name"] in cfg["edit_tools"]:
            fp = u["input"].get("file_path") or u["input"].get("notebook_path")
            if fp:
                edited.add(_norm(fp, cwd))
    return edited


def _classify_read(fp: str, seen: set, edited: set, cfg: dict) -> tuple[str, bool]:
    """(category, is_code) for a Read of ``fp``; ``seen`` holds files read before."""
    code_ext = tuple(cfg["code_extensions"])
    non_code_dirs = tuple(d.rstrip("/") + "/" for d in cfg["non_code_dirs"])
    is_code = fp.endswith(code_ext) and not fp.startswith(non_code_dirs) and ":" not in fp[:3]
    if fp in seen:
        return "reread", is_code
    if not is_code:
        return "read_noncode", is_code
    return ("read_edited" if fp in edited else "read_code_explore"), is_code


def _classify_shell(cmd: str, cfg: dict) -> str:
    if not _shell_is_read(cmd, cfg):
        return "shell_other"
    return "shell_read_code" if _mentions_code(cmd, cfg) else "shell_read_noncode"


def _classify_use(u: dict, cfg: dict, cwd: str, seen: set, edited: set, code_read: set) -> str:
    """Category of one tool use; updates ``seen`` and ``code_read`` as a side effect."""
    name = u["name"]
    if name in cfg["read_tools"]:
        fp = _norm(u["input"].get("file_path", ""), cwd)
        cat, is_code = _classify_read(fp, seen, edited, cfg)
        seen.add(fp)
        if is_code:
            code_read.add(fp)
        return cat
    if name in cfg["search_tools"]:
        return "search"
    if name in cfg["shell_tools"]:
        cmd = u["input"].get("command", "")
        cat = _classify_shell(cmd, cfg)
        if cat == "shell_read_code":
            code_read.update(_code_paths(cmd, cfg))
        return cat
    return "edit" if name in cfg["edit_tools"] else "other"


def _categorise(st: dict, cfg: dict, edited: set) -> tuple[dict, set, int]:
    """Per-category n / chars / weighted cache-read, the code files read, and the re-read count."""
    cpt = float(cfg["chars_per_token"])
    chars: Counter = Counter()
    weighted: Counter = Counter()
    count: Counter = Counter()
    seen: set = set()
    code_read: set = set()
    rereads = 0
    for uid, u in sorted(st["uses"].items(), key=lambda kv: (str(kv[1]["thread"]), kv[1]["call"])):
        n_chars = st["results"].get(uid, 0)
        later = max(len(st["threads"][u["thread"]]) - 1 - u["call"], 0)
        cat = _classify_use(u, cfg, st["cwd"], seen, edited, code_read)
        rereads += cat == "reread"
        chars[cat] += n_chars
        count[cat] += 1
        weighted[cat] += n_chars / cpt * later
    by_cat = {c: {"n": count[c], "chars": chars[c], "cache_read_est": round(weighted[c])}
              for c in sorted(count)}
    return by_cat, code_read, rereads


def analyse(log: Path, cfg: dict) -> dict:
    st = _parse_log(log)
    edited = _edited_files(st["uses"], cfg, st["cwd"])
    by_cat, code_read, rereads = _categorise(st, cfg, edited)
    main = st["threads"].get(None, [])
    first = st["usage"].get(main[0], {}) if main else {}
    prefix = first.get("cache_read_input_tokens", 0) + first.get("cache_creation_input_tokens", 0) + first.get("input_tokens", 0)
    usage = st["final"].get("usage", {})
    summed = sum(u.get("cache_read_input_tokens", 0) for u in st["usage"].values())
    return {
        "log": log.name,
        "api_calls_main": len(main),
        "api_calls_sub": sum(len(v) for k, v in st["threads"].items() if k is not None),
        "cache_read_total": usage.get("cache_read_input_tokens", summed),
        "cache_read_summed_calls": summed,
        "output_tokens": usage.get("output_tokens", 0),
        "cost_usd": st["final"].get("total_cost_usd"),
        "start_prefix_tokens": prefix,
        "start_prefix_weighted": prefix * max(len(main) - 1, 0),
        "edited_files": sorted(edited),
        "code_files_read": len(code_read),
        "rereads": rereads,
        "by_category": by_cat,
    }


GRAPH_ADDRESSABLE = ("read_code_explore", "reread", "search", "shell_read_code")


def summary_line(r: dict) -> str:
    total = r["cache_read_summed_calls"] or 1
    addr = sum(r["by_category"].get(c, {}).get("cache_read_est", 0) for c in GRAPH_ADDRESSABLE)
    return (f"{r['log']}: calls {r['api_calls_main']}+{r['api_calls_sub']} sub, cache-read {r['cache_read_summed_calls']:,}, "
            f"start prefix {r['start_prefix_tokens']:,} x{r['api_calls_main'] - 1} = {r['start_prefix_weighted']:,} "
            f"({r['start_prefix_weighted'] / total:.0%}), graph-addressable <= {addr:,} ({addr / total:.0%}), "
            f"code files read {r['code_files_read']}, re-reads {r['rereads']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("logs", nargs="+", type=Path)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--json", action="store_true", help="print full per-log breakdown as JSON")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    out = [analyse(p, cfg) for p in a.logs]
    if a.json:
        print(json.dumps(out, indent=2))
    else:
        for r in out:
            print(summary_line(r))
            for c, v in r["by_category"].items():
                print(f"    {c:18} n={v['n']:3} chars={v['chars']:8,} cache-read~{v['cache_read_est']:10,}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
