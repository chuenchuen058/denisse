"""The Needs a look card: what needs Chuen: split out of atrium/board.py, which re-exports
every name here, so board.<name> works as before. Behaviour unchanged.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

from . import conf, snapshot


# -- needs a look: what needs Chuen (config "needs"; Codex review, 20 Nov 2026) ---------
def needs_cfg() -> dict:
    """ "live" -> "board" -> "needs" over atrium/config_defaults.json "live" -> "board" -> "needs", dict by
    dict, so a config copy older than the strip still serves."""
    return conf.layered(("live", "board", "needs"), ("live", "board", "needs"))


def _dur(seconds: float, w: dict) -> str:
    m = max(0, int(seconds // 60))
    return w["dur_h"].format(h=m // 60, m=m % 60) if m >= 60 else w["dur_min"].format(m=m)


def need_rows(x: dict, runs: list[dict], c: dict) -> tuple[list[dict], list[str]]:
    """(rows, problems): every thing that needs Chuen, each {kind, key, title, reason, task (its
    id, or ""), loop (the project, or None), restart (Start is offered)}, sorted by c's order and
    one per key (a loop's canonical repo, a task's id: the kind earlier in order wins); problems:
    a "can't read" line for each loop whose state could not be read. Reads only what the page
    reads already: the loops' logs and processes (loop.status), the running tasks, the tasks table."""
    from . import loop
    nw, rows, problems = c["words"], [], []
    ob = loop.observed(x)  # the build's one look at each loop, shared with the other cards
    lc = ob.cfg
    on = loop.buttons(lc)
    for p, st, err in loop.shown(ob):  # the config's loops and their worktree copies
        name = p.get("name", "") if isinstance(p, dict) else ""
        try:
            if err is not None:
                raise err
            key = ("loop", loop.repo_key(p))
        except Exception as exc:  # noqa: BLE001 -- one loop that cannot be read is said, not taken for a need
            problems.append(nw["cant_loop"].format(name=name, why=type(exc).__name__))
            continue
        kind = c["loop_states"].get(st["state"])
        if not kind or st.get("pending"):  # running, starting, a clean stop, done: nothing to do
            continue
        reason = st["why"] or lc["words"]["state"].get(st["state"], st["state"]).format(time="", min="")
        rows.append({"kind": kind, "key": key, "title": name, "reason": reason, "task": "", "loop": p,
                     "restart": bool(on and p.get("start") and st["startable"] and kind in c["restart_kinds"])})
    labels = {a["lane"]: a["label"] for a in x.get("agents") or []}
    midnight = B.dt.datetime.combine(x["now"].date(), B.dt.time())
    for r in runs or []:
        if r.get("stuck"):
            ran = (x["now"] - midnight).total_seconds() - r["start_h"] * 3600
            rows.append({"kind": "stuck_run", "key": ("task", r["id"]), "title": r["task"], "task": r["id"],
                         "reason": nw["stuck"].format(lane=labels.get(r["lane"], r["lane"]), dur=_dur(ran, nw),
                                                      limit=_dur(r["timeout_s"] or 0, nw)),
                         "loop": None, "restart": False})
    for t in x["t"].get("tasks") or []:
        kind = c["task_statuses"].get(t.get("status"))
        if not kind:
            continue
        if t["status"] == "parked":
            try:
                reason = snapshot.parked_reason(t, snapshot._c()["waiting"])[0]
            except Exception as exc:  # noqa: BLE001 -- the task stays listed, its reason said to be missing
                reason = nw["no_reason"].format(why=type(exc).__name__)
        else:
            reason = nw["draft_reason"]
        rows.append({"kind": kind, "key": ("task", t["id"]), "title": t.get("task") or t["id"], "task": t["id"],
                     "reason": reason, "loop": None, "restart": False})
    order = c["order"]
    rows.sort(key=lambda r: order.index(r["kind"]) if r["kind"] in order else len(order))  # stable: config order within a kind
    seen, out = set(), []
    for r in rows:
        if r["key"] not in seen:
            seen.add(r["key"])
            out.append(r)
    return out, problems


def _need_li(r: dict, c: dict) -> str:
    from . import loop
    nw = c["words"]
    label = nw["kind"].get(r["kind"], r["kind"])
    dot = f'<span class="sd {B.e(c["class"].get(r["kind"], ""))}"></span><b>{B.e(label)}</b>'
    title, reason = B._cut(r["title"], c["title_chars"]), B._cut(r["reason"], c["reason_chars"])
    if r["task"]:  # a click opens its task drawer (interact: rows carrying a task id)
        return (f'<li data-task="{B.e(r["task"])}" data-status="{B.e(label)}">{dot}<span class="t">{B.e(title)}</span>'
                f'<span class="why">{B.e(reason)}</span></li>')
    p, lc = r["loop"], loop.cfg()
    href = f' href="#{B.e(lc["anchor"].format(key=p["key"]))}"' if lc.get("anchor") else ""
    btn = ""
    if r["restart"]:  # the Loop card's own Start (same POST, token and checks), worded as a restart
        btn = (f'<span class="lbtn"><button type="button" data-loop-act="start" data-loop-key="{B.e(p["key"])}" '
               f'data-confirm="{B.e(nw["confirm_restart"].format(name=p.get("name", "")))}">{B.e(nw["restart"])}</button></span>')
    return (f'<li class="need-loop">{dot}<a class="t"{href}>{B.e(title)}</a>{btn}'
            f'<span class="why">{B.e(reason)}</span>'
            f'<span class="lsaid" data-loop-said="{B.e(p["key"])}" role="status"></span></li>')


def _needs_look(x: dict, runs: list[dict] | None = None) -> tuple[str, bool]:
    """The Needs a look card: how many things need Chuen, the count of each kind, and one row
    each (need_rows), the alert tint while one of alert_kinds is among them."""
    w, c = x["words"], needs_cfg()
    rows, problems = need_rows(x, runs if runs is not None else B._running(x), c)
    nw = c["words"]
    n: dict[str, int] = {}
    for r in rows:
        n[r["kind"]] = n.get(r["kind"], 0) + 1
    sub = nw["count_join"].join(nw["count"].get(k, "{n}").format(n=v) for k, v in n.items()) or w["needs_none"]
    shown = rows[:c["max"]]
    # an alert kind's row says so (data-need-alert): the study focus view keeps only those (focus_cfg)
    items = "".join(_need_li(r, c).replace(">", ' data-need-alert="">', 1) if r["kind"] in c["alert_kinds"]
                    else _need_li(r, c) for r in shown)
    if len(rows) > len(shown):
        items += f'<li class="more">{B.e(nw["more"].format(n=len(rows) - len(shown)))}</li>'
    html_out = (f'<div class="big">{len(rows)}</div><div class="why">{B.e(sub)}</div>'
                + (f'<ul class="needs">{items}</ul>' if items else "") + B._note(problems))
    return html_out, any(r["kind"] in c["alert_kinds"] for r in rows)


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
