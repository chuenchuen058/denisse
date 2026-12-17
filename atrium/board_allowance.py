"""The allowance rows of the Limits card, and the lane limits they imply: split out of atrium/board.py, which re-exports
every name here, so board.<name> works as before. Behaviour unchanged.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

import datetime as dt

from . import conf, usage_ledger as tokens


def allowance_cfg() -> dict:
    """ "live" -> "board" -> "allowance" over the defaults file's "live" -> "board" -> "allowance", dict by
    dict, so a config copy older than the allowance rows still serves (they are then off)."""
    return conf.layered(("live", "board", "allowance"), ("live", "board", "allowance"))


def _span(secs: float, w: dict) -> str:
    """A length of time in words (allowance words.dur_*): minutes, hours and minutes, days and hours."""
    m = max(0, int(secs // 60))
    if m < 60:
        return w["dur_m"].format(m=m)
    if m < 1440:
        return w["dur_h"].format(h=m // 60, m=m % 60)
    return w["dur_d"].format(d=m // 1440, h=(m % 1440) // 60)


def _allow_text(f: dict, now: dt.datetime, a: dict) -> tuple[str, str]:
    """(text, state class key) of one allowance window from usage_ledger.forecast()."""
    w = a["words"]
    f = dict(f, left=round(f["left"]))
    base = w["left"].format(left=f["left"], reset=B._until(f["reset"], now),
                            **{"in": _span((f["reset"] - now).total_seconds(), w)})
    st = f["state"]
    if st == "reset":
        return w["reset"].format(time=B._until(f["reset"], now)), "ok"
    if st == "stale":
        return w["stale"].format(left=f["left"], ago=_span((now - f["at"]).total_seconds(), w),
                                 reset=B._until(f["reset"], now)), "warn"
    if st == "out":
        return w["out"].format(reset=B._until(f["reset"], now),
                               **{"in": _span((f["reset"] - now).total_seconds(), w)}), "bad"
    if st == "runs_out":
        tail = w["runs_out"].format(time=B._until(f["out_at"], now), **{"in": _span((f["out_at"] - now).total_seconds(), w)})
        return w["join"].join([base, tail]), "warn"
    return w["join"].join([base, w[st]]), "ok"


def allowance_rows(x: dict) -> str:
    """The Limits card's allowance rows (Codex review, 23 Nov 2026): per configured group (one
    provider allowance, the lanes and loops that draw on it) one row per window the provider
    reports in its session logs (usage_ledger quota: % left, the reset and how long until it,
    when it would run out at the recent rate), else one row saying the remaining allowance is
    unknown and why; under it, who shares it and what the lanes' and loops' own reset records
    say (a lane limited until, a loop asleep until the reset). "" when off or no group."""
    a = allowance_cfg()
    if not a.get("on") or not a.get("groups"):
        return ""
    from . import loop  # atrium/loop.py imports this module
    w, now, cls = a["words"], x["now"], a["classes"]
    quota = tokens.update(x["state"], now).get("quota") or {}
    reporting = {s.get("agent") for s in B._b()["tokens"]["sources"] if isinstance(s.get("quota"), dict)}
    agents = {ag["lane"]: ag for ag in x.get("agents") or []}
    ob = loop.observed(x)
    lc = ob.cfg
    loops = {p.get("key"): p for p in lc.get("projects") or [] if isinstance(p, dict)}
    out = []
    for g in a["groups"]:
        colour = g.get("colour") or next((agents[ln]["colour"] for ln in g.get("lanes") or [] if ln in agents),
                                         a["colour"])
        users, records = [], []
        for lane in g.get("lanes") or []:
            ag = agents.get(lane)
            if not ag:
                continue
            users.append(w["user_lane"].format(label=ag["label"]))
            until = B._dt(ag.get("until"))
            # a limit read off the allowance itself is the rows above, not a record of the lane's
            if until and until > now and ag.get("limit_source") != "allowance":
                records.append((until, w["lane_limited"].format(who=ag["label"], time=B._until(until, now))))
            plan = ((x.get("usage") or {}).get(lane) or {}).get("allowance_left_pct")
            if isinstance(plan, (int, float)) and not isinstance(plan, bool):
                records.append((None, w["lane_plan"].format(who=ag["label"], left=round(plan))))
        for key in g.get("loops") or []:
            p = loops.get(key)
            if not p:
                continue
            who = p.get("name") or key
            users.append(w["user_loop"].format(name=who))
            try:
                st = ob.of(p)
            except Exception:  # noqa: BLE001 -- the Loop card says why; here it adds no record
                continue
            if st["state"] in a["sleep_states"] and st.get("until") and st["until"] > now:
                records.append((st["until"], w["loop_sleeping"].format(who=who, time=B._until(st["until"], now))))
            elif st["state"] in a["limit_states"]:
                records.append((None, w["loop_limit"].format(who=who)))
        windows = _windows(quota, g, now, a)
        for f in windows:
            name = _window_name(f, a)
            text, k = _allow_text(f, now, a)
            out.append(_allow_row(w["row_name"].format(label=g["label"], window=name), colour, f["left"], text, cls[k]))
        if not windows:
            held = min((u for u, _ in records if u), default=None)
            if held:
                text, k = w["unknown_held"].format(time=B._until(held, now)), "bad"
            else:
                text, k = w["unknown"].format(why=w["no_samples" if g["agent"] in reporting else "no_quota"]), "ok"
            out.append(_allow_row(g["label"], colour, 0, text, cls[k]))
        note = ([w["shared"].format(users=w["users_join"].join(users))] if len(users) > 1 else []) + [t for _, t in records]
        if note:
            out.append(f'<div class="why note">{B.e(w["join"].join(note))}</div>')
    if not out:
        return ""
    return f'<div class="why allow">{B.e(w["heading"])}</div>' + "".join(out)


def _windows(quota: dict, g: dict, now: dt.datetime, a: dict) -> list[dict]:
    """The forecasts of one allowance group's windows (usage_ledger), shortest window first."""
    mine = [v for v in quota.values() if isinstance(v, dict) and v.get("agent") == g.get("agent") and v.get("samples")]
    return sorted((f for f in (tokens.forecast(v, now, a) for v in mine) if f), key=lambda f: f["minutes"])


def _window_name(f: dict, a: dict) -> str:
    return a["window_names"].get(str(f["minutes"])) or a["window_other"].format(h=round(f["minutes"] / 60))


def allowance_limits(state: dict, now: dt.datetime) -> dict:
    """lane -> {until, since, left, window} for each lane of an allowance group (config live.board.
    allowance) whose provider reports a window at or below limit_left_pct % left that has not reset
    yet (25 Nov 2026: Codex at 1% of its 5 h window showed "not limited" and "Free"). Held until
    the latest such window resets; since = that window's start. A window last seen long ago
    (stale) still counts: use only rises within a window. No samples (unknown): no limit here."""
    a = allowance_cfg()
    th = a.get("limit_left_pct")
    if not a.get("on") or not a.get("groups") or not isinstance(th, (int, float)) or isinstance(th, bool):
        return {}
    quota = tokens.update(state, now).get("quota") or {}
    out = {}
    for g in a["groups"]:
        hits = [f for f in _windows(quota, g, now, a) if f["state"] != "reset" and f["reset"] > now and f["left"] <= th]
        if not hits:
            continue
        f = max(hits, key=lambda f: f["reset"])
        hit = {"until": f["reset"], "since": f["reset"] - B.dt.timedelta(minutes=f["minutes"]),
               "left": round(f["left"]), "window": _window_name(f, a)}
        for lane in g.get("lanes") or []:
            if lane not in out or out[lane]["until"] < hit["until"]:
                out[lane] = hit
    return out


def allowance_note(hit: dict) -> str:
    """What an allowance_limits() hit says beside its reset (allowance words.lane_out)."""
    return allowance_cfg()["words"]["lane_out"].format(left=hit["left"], window=hit["window"])


def _allow_row(name: str, colour: str, left: float, text: str, cls: str) -> str:
    return (f'<div class="reset" style="--c:{B.e(colour)}"><b>{B.e(name)}</b>'
            f'<div class="bar"><i style="width:{round(max(0, min(100, left)))}%"></i></div>'
            f'<span class="{B.e(cls)}">{B.e(text)}</span></div>')


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
