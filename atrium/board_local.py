"""The Local, Tokens, Credits and Limits cards: split out of atrium/board.py, which re-exports
every name here, so board.<name> works as before. Behaviour unchanged.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

import re

from . import conf, context, snapshot, usage_ledger as tokens


def _tile(name: str, dot: str, s: str = "", m: str = "", f: str = "") -> str:
    return (f'<div class="lt"><div class="n"><span class="sd {dot}"></span>{B.e(name)}</div>'
            f'<div class="s">{B.e(s)}</div>' + (f'<div class="m">{B.e(m)}</div>' if m else "")
            + (f'<div class="f">{B.e(f)}</div>' if f else "") + '</div>')


def _local(x: dict) -> str:
    c = B._b()["local"]
    w, empty, now = c["words"], x["words"]["empty"], x["now"]
    stamp = lambda t: B._when(t, now, c["time_today"], c["time_other"])
    tiles = []
    for t in c["tiles"]:
        kind, name = t["kind"], t["name"]
        if kind == "ollama":
            o = B._cached("ollama", c["cache_s"], B._ollama)
            if o is None:
                tiles.append(_tile(name, "bad", w["ollama_down"]))
                continue
            names = ", ".join(m["name"] for m in o["models"]) or w["no_model"]
            vram = sum(m["vram"] for m in o["models"]) / c["bytes_per_gb"]
            tiles.append(_tile(name, "run" if o["models"] else "", w["ollama_up"], names,
                               w["vram"].format(used=vram) if vram else ""))
        elif kind == "gpu":
            g = B._cached("gpu", c["cache_s"], B._gpu)
            tiles.append(_tile(name, "idle", empty) if g is None else
                         _tile(name, "", w["gpu_busy"].format(pct=g["pct"]),
                               w["gpu_mem"].format(used=g["used"], total=g["total"])))
        elif kind == "don":
            consult_re = re.compile(B._b()["runner_log"]["consult_line"])
            hits = [(when, m) for when, rest in x["log"] if when.date() == now.date()
                    for m in [consult_re.match(rest)] if m]
            if not hits:
                tiles.append(_tile(name, "idle", w["no_consults"]))
                continue
            when, m = hits[-1]
            tiles.append(_tile(name, "", w["consults"].format(n=len(hits)), "",
                               w["last_consult"].format(time=stamp(when), confidence=m.group("confidence"))))
        elif kind == "evals":
            run = B._json_file(snapshot.REVIEW / c["evals_file"])
            rows = {k[len(c["evals_prefix"]):]: v for k, v in (run.get("results") or {}).items()
                    if k.startswith(c["evals_prefix"])}
            got = [re.match(r"^(\d+)/(\d+)$", str(v)) for v in rows.values()]
            if not rows or not all(got):
                tiles.append(_tile(name, "idle", empty))
                continue
            v, m = sum(int(g.group(1)) for g in got), sum(int(g.group(2)) for g in got)
            done = B._dt(run.get("finished"))
            tiles.append(_tile(name, "", w["evals"].format(v=v, m=m),
                               w["eval_join"].join(w["eval_row"].format(name=k, result=r) for k, r in rows.items()),
                               w["evals_last"].format(time=stamp(done)) if done else ""))
        elif kind == "digest":
            last = B._dt(B._json_file(context.VAULT / conf.section("digest")["state_file"]).get("last"))
            tiles.append(_tile(name, "", w["digest_last"].format(time=stamp(last))) if last
                         else _tile(name, "idle", empty))
    return f'<div class="local">{"".join(tiles)}</div>' if tiles else B._none(x["words"])


def _token_sum(tokens, keys) -> int:
    return sum(int(tokens.get(k) or 0) for k in keys) if isinstance(tokens, dict) else 0


def _tokens(x: dict) -> str:
    c, w, now = B._b()["tokens"], x["words"], x["now"]
    # day x agent totals: Orchestra's runs plus the Claude Code and Codex logs, via the ledger
    got = tokens.update(x["state"], now)
    days, notes = got["days"], got.get("notes") or []
    runs = [(B.dt.date.fromisoformat(d), agent, t) for d, agents in days.items() for agent, t in agents.items()]
    if not runs:
        return B._none(w)
    week_from = now.date() - B.dt.timedelta(days=c["week_days"] - 1)
    first_any = min(d for d, _, _ in runs)
    all_from = B.dt.date.fromisoformat(c["all_from"]) if c.get("all_from") else first_any
    inside = {"today": lambda d: d == now.date(), "week": lambda d: d >= week_from,
              "month": lambda d: (d.year, d.month) == (now.year, now.month), "all": lambda d: d >= all_from}
    first = min((d for d, _, _ in runs if d >= all_from), default=first_any)
    since = B.dt.datetime.combine(all_from, B.dt.time()).strftime(c["since_format"])
    first_s = B.dt.datetime.combine(first, B.dt.time()).strftime(c["since_format"])
    cells = []
    for p in c["periods"]:
        rows = [t for d, _, t in runs if inside[p["key"]](d)]
        total = sum(_token_sum(t, c["all_keys"]) for t in rows)
        fresh = sum(_token_sum(t, c["fresh_keys"]) for t in rows)
        label = p["label"].format(fresh=B._fmt_n(fresh, c), days=c["week_days"], since=since, first=first_s)
        cells.append(f'<div><div class="big mid">{B.e(B._fmt_n(total, c) if rows else w["dash"])}</div>'
                     f'<div class="why">{B.e(label)}</div></div>')
    per = {}
    for d, agent, t in runs:
        if inside["all"](d):
            per[agent] = per.get(agent, 0) + _token_sum(t, c["all_keys"])
    lanes = c["lane_join"].join(
        (c["lane"].format(label=a["label"], tokens=B._fmt_n(per[a["lane"]], c)) if a["lane"] in per
         else c["lane_unknown"].format(label=a["label"])) for a in x["agents"])
    return (f'<div class="cells">{"".join(cells)}</div>'
            f'<div class="why note">{B.e(c["lane_join"].join([lanes, c["note"], *notes]))}</div>')


def _credits(x: dict) -> str:
    c, tc, w, now = B._b()["credits"], B._b()["tokens"], x["words"], x["now"]
    labels = {a["lane"]: a["label"] for a in x["agents"]}
    runs = sorted(((slug, h, end) for slug, h, end in B._runs(x["state"]) if end.date() == now.date()),
                  key=lambda r: r[2], reverse=True)[:c["max"]]
    if not runs:
        return B.idle_line(x)
    items = []
    for slug, h, _ in runs:
        spent = str(h.get("spent") or "")
        f = {"label": labels.get(h.get("lane"), h.get("lane") or ""),
             "spent": spent if any(ch.isdigit() for ch in spent) else c["spent_unknown"],
             "tokens": B._fmt_n(_token_sum(h.get("tokens"), tc["all_keys"]), tc)}
        row = (c["row"] if isinstance(h.get("tokens"), dict) else c["row_no_tokens"]).format(**f)
        items.append(f'<li data-task="{B.e(slug)}"><span class="t">{B.e(x["titles"].get(slug, slug))}</span>'
                     f'<span class="why">{B.e(row)}</span></li>')
    return f'<ul>{"".join(items)}</ul>'


def _limits(x: dict) -> str:
    try:
        allow = B.allowance_rows(x)
    except Exception as exc:  # noqa: BLE001 -- the lanes' own rows still show
        a = B.allowance_cfg()
        allow = f'<div class="none cant">{B.e(a["words"]["cant"].format(why=type(exc).__name__))}</div>'
    if not x["agents"]:
        return allow or B._none(x["words"])
    return _lane_limits(x) + allow


def _lane_limits(x: dict) -> str:
    c, w, now = B._b()["limits"], x["words"], x["now"]
    lanes = x["state"].get("lanes") if isinstance(x["state"].get("lanes"), dict) else {}
    ran: dict = {}  # lane -> when its newest run ended
    for _, h, end in B._runs(x["state"]):
        ran[h.get("lane")] = max(end, ran.get(h.get("lane"), end))
    rows = []
    for a in x["agents"]:
        rec = lanes.get(a["lane"]) if isinstance(lanes.get(a["lane"]), dict) else {}
        own = B._dt(rec.get("limited_until"))
        # the lane's own limit (live._collect: the runner's record, a provider's limit message or
        # the allowance), the one its card and the verdict show; else the runner's past record
        until = B._dt(a.get("until")) or own
        since = B._dt(a.get("since")) or (B._dt(rec.get("since")) if until == own else None)
        if until and until > now:
            span = (until - since).total_seconds() if since and since < until else 0
            pct = round(min(100, max(0, 100 * (now - since).total_seconds() / span))) if span else 0
            days = (until.date() - now.date()).days
            text = (w["limit_far"].format(time=B._until(until, now), days=days) if days >= c["far_days"]
                    else w["limit_until"].format(time=B._until(until, now)))
            if a.get("limit_note"):
                text = w["join"].join([text, a["limit_note"]])
            cls = "cd bad"
        elif a.get("quota"):
            pct, text, cls = 0, a["quota"], "cd bad"
        elif (until and (now - until).days < c["passed_days"]
              and not (a["lane"] in ran and ran[a["lane"]] > until)):
            # the reset has passed but the lane has not run since: free on paper, not yet tried
            pct, text, cls = 100, w["limit_passed"].format(time=B._until(until, now)), "cd sub"
        else:
            pct, text, cls = 0, w["limit_none"], "cd sub"
        rows.append(f'<div class="reset" style="--c:{B.e(a["colour"])}"><b>{B.e(a["label"])}</b>'
                    f'<div class="bar"><i style="width:{pct}%"></i></div><span class="{cls}">{B.e(text)}</span></div>')
    return "".join(rows)


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
