"""Which Claude model a claude-lane task runs on, and why.

Chuen, 9-10 Nov 2026: stretch the Max plan -- a cheap model for grunt work, a mid one for
building, the strongest coding model for bugs, Fable for planning, audits and security. Landed
from the stranded review/2026-11-10T0103 branch on 16 Dec 2026, on master's table design.

All of it is data in orchestra/config.json (AGENTS.md Rule 0):
  claude_model_by_order   which tables to look in, first match wins: kind, work, weight
  claude_model_by_<name>  {header value: model}; "work" is the lane_work_header header (Work:)
  claude_model_name_pattern  what may go on a command line as a model name
  claude_model_auto       the Model: header value that means "use the tables" (as no header does)
  claude_model_argv       the args that pass the model to the claude CLI, {model} in them
  claude_model_tiers      cheapest first; "one tier up/down" is a step along this list
  claude_model_escalate_* which results make the retry run one tier up, at most _max
  claude_model_low_patterns  limit lines that mean one tier is out, not the whole lane

A Model: header naming a model pins it: no escalation, no step down.
"""
from __future__ import annotations

import datetime as dt
import re


def _valid(cfg: dict, model: str) -> bool:
    return bool(re.fullmatch(str(cfg["claude_model_name_pattern"]), model or ""))


def table_values(cfg: dict, fields: dict, kind: str, weight: str) -> dict:
    """The value each claude_model_by_<name> table is looked up by, for one task."""
    work_key = str(cfg.get("lane_work_header") or "").strip().lower()
    return {"kind": kind or "", "weight": weight or "",
            "work": str(fields.get(work_key, "") if work_key else "").strip().lower()}


def by_tables(cfg: dict, values: dict) -> tuple[str, str]:
    """(model, why) from the first claude_model_by_<name> table (claude_model_by_order) that has
    a model for this task's value. ("", "CLI default") when none does."""
    for name in cfg["claude_model_by_order"]:
        table = cfg.get(f"claude_model_by_{name}")
        val = str(values.get(name) or "")
        if isinstance(table, dict) and val and str(table.get(val) or "").strip():
            return str(table[val]).strip(), f"{val} task (claude_model_by_{name})"
    return "", "CLI default"


def tier(cfg: dict, model: str | None) -> int | None:
    """The model's place in claude_model_tiers (a full id counts by the alias it contains)."""
    m = (model or "").lower()
    tiers = [str(t).lower() for t in cfg["claude_model_tiers"]]
    if m in tiers:
        return tiers.index(m)
    for i, t in enumerate(tiers):
        if t and t in m:
            return i
    return None


def step(cfg: dict, model: str, by: int, cap: str | None = None) -> str | None:
    """The model `by` tiers along from `model` (never past `cap` going up, never off the list)."""
    i = tier(cfg, model)
    if i is None:
        return None
    j = i + by
    top = tier(cfg, cap) if cap else len(cfg["claude_model_tiers"]) - 1
    if j < 0 or j >= len(cfg["claude_model_tiers"]) or (top is not None and by > 0 and j > top):
        return None
    return str(cfg["claude_model_tiers"][j])


def tier_key(cfg: dict, model: str | None) -> str:
    """The key a model's allowance is kept under in state claude_models: its tier alias when it
    has one, so a pinned full id and the alias a limit line names find the same record."""
    i = tier(cfg, model)
    return str(cfg["claude_model_tiers"][i]).lower() if i is not None else (model or "").lower()


def is_low(cfg: dict, state: dict, model: str, at: dt.datetime) -> dt.datetime | None:
    """Until when this model's tier is out of allowance (state claude_models.<tier>.low_until)."""
    rec = (state.get("claude_models") or {}).get(tier_key(cfg, model)) or {}
    try:
        until = dt.datetime.fromisoformat(rec["low_until"])
    except (KeyError, TypeError, ValueError):
        return None
    return until if at < until else None


def choose(cfg: dict, fields: dict, kind: str, weight: str, priority: str,
           ts: dict, state: dict, at: dt.datetime) -> dict:
    """{model, why, pinned, wait} for this task's next run. `ts` / `state` empty = the plain
    table choice (the allowance plan's estimate). `wait`: the chosen tier is low and may not
    step down (pinned, urgent, or nothing below), so the task waits instead of hitting the limit."""
    header = str(fields.get("model", "")).strip()
    if header and header.lower() != str(cfg["claude_model_auto"]).lower():
        if _valid(cfg, header):
            low = is_low(cfg, state, header, at)
            return {"model": header, "why": "Model: header", "pinned": True,
                    "wait": f"model {header} low until {low:%H:%M} (pinned by Model: header)" if low else None}
        model, why = by_tables(cfg, table_values(cfg, fields, kind, weight))
        why = f"bad Model: header ignored; {why}"
    else:
        model, why = by_tables(cfg, table_values(cfg, fields, kind, weight))
    nxt = str(ts.get("model_next") or "")
    if nxt and _valid(cfg, nxt):
        model, why = nxt, str(ts.get("model_next_why") or "escalated")
    out = {"model": model, "why": why, "pinned": False, "wait": None}
    low = is_low(cfg, state, model, at) if model else None
    if low:
        down = step(cfg, model, -1)
        if str(priority).lower() == "urgent" or not down:
            out["wait"] = f"model {model} low until {low:%H:%M}" + ("" if down else " (no tier below)")
        else:
            out.update(model=down, why=f"{why}; {model} low until {low:%H:%M}, one tier down")
            low2 = is_low(cfg, state, down, at)
            if low2:
                out["wait"] = f"models {model} and {down} low until {low2:%H:%M}"
    return out


def argv(cfg: dict, model: str) -> list:
    """The args that pass `model` to the claude CLI (claude_model_argv); [] for no model."""
    return [str(a).replace("{model}", model) for a in cfg["claude_model_argv"]] if model else []


def escalation(cfg: dict, model: str | None, pinned: bool, result: str, report_text: str = "") -> str | None:
    """The model the retry should use after `result`: one tier up, at most
    claude_model_escalate_max. None when pinned, already at the cap, the result doesn't
    escalate, or it is a PARTIAL whose report gives no too-hard reason."""
    if pinned or not model or result not in cfg["claude_model_escalate_results"]:
        return None
    if result in cfg["claude_model_escalate_report_results"] and not any(
            re.search(p, report_text or "", re.I) for p in cfg["claude_model_escalate_partial_patterns"]):
        return None
    return step(cfg, model, +1, cap=str(cfg["claude_model_escalate_max"]) or None)


def low_tier(cfg: dict, hit: str) -> str | None:
    """The tier a limit line is about (claude_model_low_patterns), or None for a lane-wide limit."""
    for model, pats in cfg["claude_model_low_patterns"].items():
        if any(re.search(p, hit or "", re.I) for p in pats):
            return model
    return None
