"""The Markets and Funds cards: part of the board, kept out of atrium/board.py, which
re-exports every name here, so board.<name> works too.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

import json
import math

from . import snapshot


def _blank(v) -> bool:
    """No value: None, "", or the NaN / infinity a price feed writes for a ticker it has no
    figure for (json reads them as floats), which would otherwise be drawn as "nan"."""
    return v in (None, "") or (isinstance(v, float) and not math.isfinite(v))


def _markets(x: dict) -> str:
    c = B._b()["markets"]
    items = []
    for r in x["markets"] or []:
        if not isinstance(r, dict) or not r.get("ticker"):
            continue
        try:
            pct = float(r.get("day_change_pct"))
            if not math.isfinite(pct):  # no figure: no change shown, not "nan%" as a fall
                raise ValueError(pct)
            change = c["row_change"].format(sign=c["up"] if pct >= 0 else c["down"], pct=pct)
            cls = "ok" if pct >= 0 else "bad"
        except (TypeError, ValueError):
            change, cls = "", ""
        price = next((r[k] for k in c.get("price_keys") or ["price"] if not _blank(r.get(k))), "")
        items.append(f'<li><b>{B.e(r["ticker"])}</b><span class="t">{B.e(price)}</span>'
                     f'<span class="why {cls}">{B.e(change)}</span></li>')
    info = x.get("markets_info") or {}
    job = x.get("markets_job")  # atrium/markets_job.view: None while the hub's own job is off
    stamp = lambda t: B._when(t, x["now"], c["time_today"], c["time_other"])  # noqa: E731
    written = info.get("written")
    if items:
        html = f'<ul>{"".join(items)}</ul>'
        if written and (x["now"] - written).total_seconds() > c["stale_hours"] * 3600:
            html += f'<div class="none cant">{B.e(c["stale"].format(time=stamp(written)))}</div>'
        if job and info.get("scope") in (job.get("sample_scopes") or []):  # sample prices: never pretend
            html += f'<div class="none cant">{B.e(job["sample"].format(scope=info["scope"]))}</div>'
    elif info.get("why") == "missing" and job:  # never written, but the hub's job will write it
        html = f'<div class="none">{B.e(job["none_missing"].format(file=info.get("file", "")))}</div>'
    elif info.get("why") == "missing":  # never written: say so, and what would write it
        html = f'<div class="none">{B.e(c["none_missing"].format(file=info.get("file", "")))}</div>'
    elif info.get("why"):
        why = (B._b().get("source_why") or {}).get(info["why"], info["why"])
        html = f'<div class="none cant">{B.e(x["words"]["cant_read"].format(name=info.get("file", ""), why=why))}</div>'
    elif written:
        html = f'<div class="none">{B.e(c["none_empty"].format(file=info.get("file", ""), time=stamp(written)))}</div>'
    else:
        html = B._none(x["words"])
    if job:  # when the snapshot last ran, or why it failed, and when the next is due
        html += f'<div class="none{" " + B.e(job["cls"]) if job.get("cls") else ""}">{B.e(job["text"])}</div>'
    return html + _insiders(x.get("insiders"), c)


def _num(v, fmt: str) -> str:
    try:
        return "?" if _blank(float(v)) else fmt.format(float(v))
    except (TypeError, ValueError):
        return "?"


def _insiders(ins, c: dict) -> str:
    """The "Insiders buying" list under the tickers: markets.json's `insiders` block
    (markets/insiders.py), newest first, already over the value threshold."""
    if not isinstance(ins, dict):
        return ""
    w = c.get("insiders") or {}
    rows = []
    for r in ins.get("rows") or []:
        if not isinstance(r, dict):
            continue
        text = w.get("row", "{who}").format(who=r.get("who", ""), role=r.get("role", ""), date=r.get("date", ""),
                                            shares=_num(r.get("shares"), w.get("shares_fmt", "{}")),
                                            price=_num(r.get("price"), w.get("price_fmt", "{}")),
                                            value=_num(r.get("value"), w.get("value_fmt", "{}")))
        rows.append(f'<li><b>{B.e(r.get("ticker", ""))}</b><span>{B.e(text)}</span></li>')
    body = f'<ul>{"".join(rows)}</ul>' if rows else ""
    note = ins.get("message") or ("" if rows else w.get("empty", ""))
    head = ins.get("heading") or w.get("heading", "")
    return (f'<h4 class="date">{B.e(head)}</h4>' + body + (f'<div class="none">{B.e(note)}</div>' if note else ""))


def _read_funds(c: dict):
    try:
        data = json.loads((snapshot.REVIEW / c["path"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _funds(x: dict) -> str:
    """Who's trading what: big funds' 13F-HR moves from .review/hub/funds.json (markets/funds.py,
    each move already worded there). Watchlist moves first, then each fund's newest filing and
    its top moves, every one with the quarter it covers and the date it was filed; then the
    Form 4 insiders list; then the small print on how late 13F filings are."""
    c = B._b()["funds"]
    data = x["funds"] if "funds" in x else _read_funds(c)
    if not isinstance(data, dict):
        return B._none(x["words"])
    out = []
    if data.get("message"):
        out.append(f'<div class="none">{B.e(data["message"])}</div>')
    watch = [m for m in data.get("watch") or [] if isinstance(m, dict)][: c["max_watch"]]
    if watch:
        rows = "".join(f'<li class="watch"><b>{B.e(m.get("label", ""))}</b><span>'
                       f'{B.e(c["watch_row"].format(fund=m.get("fund", ""), text=m.get("text", ""), quarter=m.get("quarter", ""), filed=m.get("filed", "")))}'
                       f'</span></li>' for m in watch)
        out.append(f'<h4 class="date">{B.e(c["watch_heading"])}</h4><ul>{rows}</ul>')
    for f in [f for f in data.get("funds") or [] if isinstance(f, dict)][: c["max_funds"]]:
        latest = f.get("latest")
        if not isinstance(latest, dict):
            out.append(f'<h4 class="date">{B.e(c["fund_none"].format(name=f.get("name", "")))}</h4>')
            continue
        out.append(f'<h4 class="date">{B.e(c["fund_head"].format(name=f.get("name", ""), **{k: latest.get(k, "") for k in ("quarter", "filed", "period")}))}</h4>')
        moves = [m for m in f.get("card_moves") or [] if isinstance(m, dict)]
        if moves:
            watch_cls = ' class="watch"'
            out.append("<ul>" + "".join(f'<li{watch_cls if m.get("on_watchlist") else ""}>'
                                        f'<b>{B.e(m.get("label", ""))}</b><span>{B.e(m.get("text", ""))}</span></li>'
                                        for m in moves) + "</ul>")
        else:
            out.append(f'<div class="none">{B.e(c["no_moves"])}</div>')
    out.append(_insiders(data.get("insiders"), B._b()["markets"]))
    out.append(f'<p class="fine">{B.e(data.get("small_print") or c["small_print"])}</p>')
    return "".join(out)


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
