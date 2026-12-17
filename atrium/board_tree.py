"""The roadmap tree card: split out of atrium/board.py, which re-exports
every name here, so board.<name> works as before. Behaviour unchanged.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

import datetime as dt
import re

from . import interact, run_claude, snapshot


def _node(cls: str, text: str, small: str = "") -> str:
    return (f'<span class="nd {B.e(cls)}"><i></i>{B.e(text)}'
            + (f' <small>{B.e(small)}</small>' if small else "") + '</span>')


def _roadmap_kids(g: dict, c: dict, now: dt.datetime | None = None, ob=None) -> list[str]:
    rc = B.roadmaps_cfg()
    r = B.read_roadmap(g)  # the group's own keys over the Projects card's reading (roadmaps.parse)
    items = r["items"]
    if r["error"] == "unreadable":  # said in this branch, the others kept (Codex review, 20 Nov 2026)
        return [f'<li>{_node(g.get("error_class", ""), B._cut(B.roadmap_problem(r, g["path"]), c["item_chars"]))}</li>']
    if not items:  # no file or no checklist: no branch, as an empty hot.md section has none
        return []
    act = B.roadmap_activity(g.get("loop"), items, now or B.dt.datetime.now(), rc, ob)
    if act["mode"] == "active":  # only the item a running session is on is "now"
        items[act["index"]] = dict(items[act["index"]], status="now")
    kids = []
    for s in g["statuses"]:
        rows = [r for r in items if r["status"] == s["status"]]
        if s.get("newest_first"):
            rows.reverse()
        if not rows:
            continue
        shown = rows[:s.get("max", g["max_per_status"])]
        leaves = "".join(f'<li>{_node(s["class"], B._cut(r["title"], c["item_chars"]))}</li>' for r in shown)
        more = len(rows) - len(shown)
        if more > 0:
            leaves += f'<li>{_node(s["class"], g["more"].format(n=more))}</li>'
        kids.append(f'<li>{_node(s["class"], s["label"], str(len(rows)))}<ul>{leaves}</ul></li>')
    if act["mode"] in ("idle", "unknown") and g.get("loop_line"):  # why no item is "Building now"
        kids.insert(0, f'<li>{_node((g.get("loop_class") or {}).get(act["mode"], ""), g["loop_line"].format(state=act["label"]), act["why"])}</li>')
    if items and g.get("progress"):
        done = sum(r["status"] == "done" for r in items)
        kids.insert(0, f'<li>{_node(g["progress_class"], g["progress"].format(done=done, total=len(items), pct=round(100 * done / len(items))))}</li>')
    return kids


def _tree(x: dict) -> str:
    c = B._b()["tree"]
    done_re = re.compile(c["done_pattern"])
    skip = {s.upper() for s in c["skip"]}
    labels = {a["lane"]: a["label"] for a in x["agents"]}
    branches = []
    for g in c["groups"]:
        try:
            kids = _tree_kids(g, c, x, done_re, skip, labels)
        except Exception as exc:  # noqa: BLE001 -- one group's failure is its own branch, not the tree's
            why = x["words"].get("cant_build", "{why}").format(why=type(exc).__name__)
            kids = [f'<li>{_node(g.get("error_class", ""), why)}</li>']
        if kids:
            branches.append(f'<ul data-group="{B.e(interact.group_key(g))}"><li><span class="nd">{B.e(g.get("title", ""))}</span>'
                            f'<ul>{"".join(kids)}</ul></li></ul>')
    if not branches:
        return B._none(x["words"])
    legend = "".join(_node(l["class"], l["text"]) for l in c["legend"])
    # the branches flow down balanced columns (style.css .tree), no more columns than branches,
    # so a short branch leaves no hole under it (25 Nov 2026: Roblox far left, Parked far right)
    return (f'{interact.filter_bar()}<div class="tree" style="--tree-n:{len(branches)}">{"".join(branches)}</div>'
            f'{interact.filter_empty(x["words"])}<div class="leg">{legend}</div>')


def _tree_kids(g: dict, c: dict, x: dict, done_re, skip: set, labels: dict) -> list[str]:
    """One tree group's nodes (its source: hot.md section, Orchestra queue or a roadmap)."""
    kids = []
    if g["source"] == "hot":
        opened, done = [], []
        for t in B._hot_bullets(c["note"], g["section"], c["skip_block"]):
            if not t or t.upper() in skip or snapshot.done_line(t):  # struck = done: not waiting
                continue
            m = done_re.match(t)
            (done if m else opened).append(m.group("text") if m else t)
        # an open bullet carries its whole text, so a click can run it in Claude (atrium/run_claude.py)
        run = ' data-run="hot" data-group="{g}" data-text="{t}"' if run_claude.cfg() else ""
        kids = ([f'<li{run.format(g=B.e(g["title"]), t=B.e(t))}>{_node(c["open_class"], B._cut(t, c["item_chars"]))}</li>'
                 for t in opened[:c["max_open"]]]
                + [f'<li>{_node(c["done_class"], B._cut(t, c["item_chars"]))}</li>' for t in done[:c["max_done"]]])
    elif g["source"] == "queue":
        queued = {t["id"] for t in B._queued(x)}
        for s in g["statuses"]:
            rows = [t for t in x["t"]["tasks"] if t["status"] == s["status"]
                    and (s["status"] != "queued" or t["id"] in queued)]
            if not rows:
                continue
            leaves = "".join(
                f'<li data-task="{B.e(t["id"])}" data-status="{B.e(s["label"])}">' + _node(g["urgent_class"] if t["priority"] in g["urgent_priorities"] else s["class"],
                               B._cut(t["task"], c["item_chars"]), labels.get(t["lane"], t["lane"])) + "</li>"
                for t in rows[:g["max_per_status"]])
            more = len(rows) - g["max_per_status"]
            if more > 0:
                leaves += f'<li>{_node(s["class"], x["live_words"]["more_files"].format(n=more))}</li>'
            kids.append(f'<li>{_node(s["class"], s["label"], str(len(rows)))}<ul>{leaves}</ul></li>')
    elif g["source"] == "roadmap":
        from . import loop  # atrium/loop.py imports this module
        kids = _roadmap_kids(g, c, x["now"], loop.observed(x))
    return kids


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
