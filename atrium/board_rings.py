"""The stat tiles (rings) along the top of the board: split out of atrium/board.py, which re-exports
every name here, so board.<name> works as before. Behaviour unchanged.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.
_ring_figures is called as B.<name> even in here, for the same reason.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

import math


def _ring_figures(x: dict) -> dict:
    usage = x["t"]["usage"]
    spend = (x["t"]["spend"] or [{}])[0]
    n = x["counts"]
    return {"pass": (n["passed"], n["runs"]),
            "slots": (sum(u.get("busy", 0) for u in usage), sum(u.get("slots", 0) for u in usage)),
            "ready": (sum(a["state"] != "bad" for a in x["agents"]), len(x["agents"])),
            "spend": (spend.get("cost_usd", 0) or 0, spend.get("cap_usd", 0) or 0),
            "loops": _loops_running(x)}


def _loops_running(x: dict):
    """(Claude Code loops running, loops configured) as this build observed them (the Loop card's
    own look, loop.Observations), or None when the loops could not be read."""
    from . import loop  # atrium/loop.py imports this module
    try:
        ob = loop.observed(x)
        projects = [p for p in ob.cfg.get("projects") or [] if isinstance(p, dict)]
        return sum(bool(ob.of(p).get("live")) for p in projects), len(projects)
    except Exception:  # noqa: BLE001 -- the tile says it could not count, the others are drawn
        return None


def _quiet(r: dict, v, m, x: dict) -> bool:
    """Whether a stat tile would say nothing (its config "quiet" rules): "empty" = nothing to
    count, "zero" = nothing counted, "paused_zero" = nothing counted while Orchestra is paused."""
    rules = r.get("quiet") or []
    return (("empty" in rules and not m) or ("zero" in rules and bool(m) and not v)
            or ("paused_zero" in rules and bool(m) and not v and bool(x.get("idle_paused"))))


def _rings(x: dict) -> str:
    """The stat tiles. The ones that would say nothing (no data, a paused source: their "quiet"
    rules) are not tiles: they collapse into one short line after the others (layout.rings)."""
    b = B._b()
    g, figures, out, hushed = b["ring"], B._ring_figures(x), [], []
    try:
        lay = B.layout_cfg().get("rings") or {}
    except Exception:  # noqa: BLE001 -- a broken layout block: every tile drawn, as before
        lay = {}
    labels = b["counts"]["labels"]
    circ = 2 * math.pi * g["radius"]
    for r in b["rings"]:
        got = figures.get(r["key"], (0, 0))
        v, m = got if got is not None else (0, 0)
        pct = min(100, round(100 * v / m)) if m else 0
        value = r["value"].format(v=v, m=m, pct=pct) if m else x["words"]["dash"]
        label = (labels.get(f'ring_{r["key"]}', r["label"]).format(v=v, m=m, pct=pct) if m
                 else r.get("cant", r["empty"]) if got is None else r["empty"])
        if lay and _quiet(r, v, m, x):
            hushed.append(lay["text"].format(value=value, label=label) if m else label)
            continue
        circle = (f'<circle cx="{g["box"] / 2}" cy="{g["box"] / 2}" r="{g["radius"]}" fill="none" '
                  f'stroke-width="{g["stroke"]}"')
        out.append(f'<div class="w rg" data-ring="{B.e(r["key"])}"><svg viewBox="0 0 {g["box"]} {g["box"]}">'
                   f'{circle} stroke="var(--line)"/>'
                   + (f'{circle} stroke="{B.e(B._colour(r["colour"], x))}" stroke-linecap="round" '
                      f'stroke-dasharray="{circ * pct / 100:.1f} {circ:.1f}"/>' if pct else "")
                   + f'</svg><div><div class="v">{B.e(value)}</div><div class="l">{B.e(label)}</div></div></div>')
    if hushed:
        lead = lay.get("lead", "").format(idle=x.get("idle") or "") if x.get("idle_paused") else ""
        text = lay["join"].join([t for t in [lead] if t] + hushed)
        out.append(f'<div class="rg-quiet" data-ring-quiet data-span="{int(lay.get("quiet_span", 1))}">'
                   f'<span class="sd idle"></span><span class="t">{B.e(text)}</span></div>')
    return "".join(out)


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
