"""The KCLMSoc sponsors card: part of the board, kept out of atrium/board.py, which
re-exports every name here, so board.<name> works too.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.
_read_sponsors is called as B.<name> even in here, for the same reason.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

from . import context


# -- KCLMSoc sponsors (config "sponsors") -----------------------------------------------
def _read_sponsors(c: dict) -> list[dict] | None:
    """The tracker's rows from its CSV export in the vault, each keyed by config columns."""
    import csv
    try:
        with (context.VAULT / c["path"]).open(encoding=c.get("encoding", "utf-8-sig"), newline="") as f:
            rows = list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeError):
        return None
    cols = c["columns"]
    return [{k: (r.get(name) or "").strip() for k, name in cols.items()} for r in rows
            if (r.get(cols["org"]) or "").strip()]


def _sponsors(x: dict) -> str:
    """KCLMSoc sponsors (Chuen, 1 Dec 2026): stat tiles by status, one bar of the whole pipeline,
    then the rows that are his move and the ones waiting on them, from the shared tracker's CSV
    export (config path). Statuses, groupings, colours and words all come from config."""
    c = B._b()["sponsors"]
    w = c["words"]
    rows = x["sponsors"] if "sponsors" in x else B._read_sponsors(c)
    if rows is None:
        return f'<div class="none cant">{B.e(w["cant_read"].format(path=c["path"]))}</div>'
    if not rows:
        return B._none(x["words"])
    hidden = set(c.get("hide") or [])
    live = [r for r in rows if r["status"] not in hidden]
    cls = c.get("status_class") or {}
    now = x["now"]

    def ago(r):
        try:
            d = B.dt.date.fromisoformat(r.get("last", "")[:10])
        except ValueError:
            return ""
        n = (now.date() - d).days
        return w["ago_today"] if n <= 0 else w["ago"].format(n=n)

    tiles = []
    for t in c["tiles"]:
        n = sum(r["status"] in t["statuses"] for r in rows)
        tiles.append(f'<div class="sp-tile {B.e(t.get("class", ""))}"><b>{n}</b><span>{B.e(t["label"])}</span></div>')
    out = [f'<div class="sp-tiles">{"".join(tiles)}</div>']
    if live:
        seg = []
        for status in c["bar_order"]:
            n = sum(r["status"] == status for r in live)
            if n:
                seg.append(f'<i class="{B.e(cls.get(status, ""))}" style="flex:{n}" '
                           f'title="{B.e(w["bar_part"].format(status=status, n=n))}"></i>')
        out.append(f'<div class="sp-bar" role="img" aria-label="{B.e(w["bar_label"].format(n=len(live)))}">{"".join(seg)}</div>')
    for lst in c["lists"]:
        mine = [r for r in rows if r["status"] in lst["statuses"]]
        if not mine:
            continue
        order = {s: i for i, s in enumerate(lst["statuses"])}
        mine.sort(key=lambda r: (order[r["status"]], r.get("last", "")))
        total, items = len(mine), []
        for status, text in (lst.get("collapse") or {}).items():
            group = [r for r in mine if r["status"] == status]
            if len(group) >= lst.get("collapse_min", 2):
                mine = [r for r in mine if r["status"] != status]
                items.append(f'<li class="{B.e(cls.get(status, ""))}"><b>{B.e(status)}</b><span class="t">'
                             f'{B.e(text.format(n=len(group), names=w["join"].join(r["org"] for r in group)))}</span></li>')
        for r in mine[: lst["max"]]:
            owner, when = r.get("owner") or w["no_owner"], ago(r)
            meta = w["meta"].format(owner=owner, ago=when) if when else w["meta_no_ago"].format(owner=owner)
            items.append(f'<li class="{B.e(cls.get(r["status"], ""))}"><b title="{B.e(r["status"])}">{B.e(r["org"])}</b>'
                         f'<span class="t">{B.e(B._cut(r.get("next") or r["status"], c["next_chars"]))}</span>'
                         f'<span class="why">{B.e(meta)}</span></li>')
        out.append(f'<h4 class="date">{B.e(lst["heading"].format(n=total))}</h4><ul>{"".join(items)}</ul>')
    if c.get("link"):
        out.append(f'<p class="fine"><a href="{B.e(c["link"])}" target="_blank" rel="noopener">{B.e(w["link"])}</a></p>')
    return "".join(out)


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
