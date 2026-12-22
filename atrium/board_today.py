"""The Today card: part of the board, kept out of atrium/board.py, which
re-exports every name here, so board.<name> works too.

What still lives in board (its helpers, config readers and reads, the clock as B.dt) is
looked up on it at call time as B.<name>, so a test that patches board.<name> reaches
this code too.
today_rows is called as B.<name> even in here, for the same reason.

board imports this module at its own end and this module imports board at its end, so
either can be imported first.
"""
from __future__ import annotations

import datetime as dt

from . import conf


def today_cfg() -> dict:
    """ "live" -> "board" -> "today" over atrium/config_defaults.json "live" -> "board" -> "today", dict by
    dict, so a config copy older than the combined Today card still serves."""
    return conf.layered(("live", "board", "today"), ("live", "board", "today"))


def day_start(now: dt.datetime, c: dict) -> dt.datetime:
    """When "today" began: day_start_hour (local time) today, or yesterday's while it is not yet."""
    start = B.dt.datetime.combine(now.date(), B.dt.time(int(c["day_start_hour"])))
    return start if now >= start else start - B.dt.timedelta(days=1)


def _orchestra_today(x: dict, c: dict, since: dt.datetime) -> list[dict]:
    """Orchestra's runs that ended since `since` (state.json's history) and the ones running now
    (the timeline's open rows), each a Today row."""
    w, oc = c["words"], c["orchestra"]
    tl = conf.section("live")["timeline"]
    titles = x.get("titles") or {}
    rows = []
    for slug, h, end in B._runs(x.get("state") or {}):
        if end < since:
            continue
        result = h.get("result") or ""
        rows.append({"status": oc["results"].get(result, oc["result_default"]), "source": w["orchestra"],
                     "at": end - B.dt.timedelta(seconds=h.get("seconds") or 0), "title": titles.get(slug, slug),
                     "what": result or w["no_result"], "cls": tl["classes"].get(result, tl["default_class"]),
                     "task": slug, "href": "", "key": ("run", slug, end)})
    midnight = B.dt.datetime.combine(x["now"].date(), B.dt.time())
    for r in x.get("timeline") or []:
        if r.get("end") is None:  # a run going now; its start is hours since midnight (negative: before it)
            rows.append({"status": "running", "source": w["orchestra"], "at": midnight + B.dt.timedelta(hours=r["start"]),
                         "title": r.get("task") or r.get("id", ""), "what": w["running"], "cls": c["class"]["running"],
                         "task": r.get("id") or "", "href": "", "key": ("run", r.get("id"), None)})
    return rows


def _loop_today(p: dict, lc: dict, c: dict, now: dt.datetime, since: dt.datetime, st=None) -> list[dict]:
    """One loop's sessions today as Today rows: the sessions on one item (retries, a model
    fallback) are one row, its status the last one's. A session's status: its end line's result
    (loop.results), what cut it short (loop.cut), or, for the log's last session, the loop's
    verified state: running only while its process is confirmed (loop.status). st: its status as
    this build observed it (loop.Observations.of), else read now."""
    from . import loop
    w, cl = c["words"], c["loop"]
    st = loop.status(p, lc, now) if st is None else st
    source = w["loop_source"].format(name=p.get("name", ""))
    href = "#" + lc["anchor"].format(key=p["key"]) if lc.get("anchor") else ""
    rows: dict[str, dict] = {}
    for s in loop.sessions(st["events"], lc):
        if s["end"] is None:  # the log's last line: what the loop is doing now says how it went
            on = st["state"] in lc["on_item_states"] and st["event"] == lc["session_event"]
            states = lc["words"]["state"]
            if on and st["proc"] == loop.ALIVE:
                status, what = "running", w["running"]
            elif on:  # the log says a session, but its process could not be checked: not claimed as running
                status, what = cl["state_default"], states.get(lc["unknown_state"], lc["unknown_state"])
            else:
                status = cl["state_status"].get(st["state"], cl["state_default"])
                what = states.get(st["state"], st["state"]).format(time="", min=st.get("quiet_min", 0))
            if status != "running" and s["at"] < since:
                continue
        else:
            if s["end_at"] < since:
                continue
            if s["end"] == cl["end_event"]:
                result = s["next"].get("result") or ""
                status = cl["results"].get(result, cl["result_default"])
                what = w["result"].get(result, w["result_other"]).format(result=result)
            else:
                status = cl["cut"].get(s["end"], cl["cut_default"])
                what = w["cut"].get(s["end"], w["cut_other"]).format(model=s["next"].get("model") or "", event=s["end"])
        item = s["item"]
        row = rows.get(item)
        if row is None:
            rows[item] = {"status": status, "source": source, "at": s["at"], "title": loop._title(item, lc) or w["no_item"],
                          "what": what, "cls": c["class"].get(status, ""), "task": "", "href": href,
                          "key": ("loop", loop.repo_key(p), item), "n": 1}
        else:  # the same item again: one row, how the newest try went
            row.update(status=status, what=what, cls=c["class"].get(status, ""), n=row["n"] + 1)
    for row in rows.values():
        if row["n"] > 1:
            row["what"] += w["tries"].format(n=row["n"])
    return list(rows.values())


def _due_today(x: dict, c: dict) -> list[dict]:
    """The Do next card's own suggestions (as it shows them now) that carry a due date within
    due_days; the ones without a date are not today's and are left to that card."""
    w, now = c["words"], x["now"]
    rows = []
    for it in (x.get("do_next") or {}).get("items") or []:
        due = it.get("due")
        if not hasattr(due, "toordinal"):  # no deadline found in it (a date or datetime otherwise)
            continue
        due = due.date() if hasattr(due, "date") else due
        days = (due - now.date()).days
        if days > c["due_days"]:
            continue
        what = (w["due_late"].format(days=-days, date=due.strftime(c["due_format"])) if days < 0
                else w["due_today"] if days == 0
                else w["due_in"].format(days=days, date=due.strftime(c["due_format"])))
        rows.append({"status": "due", "source": w["do_next"], "at": B.dt.datetime.combine(due, B.dt.time()), "due": due,
                     "title": it.get("title", ""), "what": what, "cls": c["class"]["due"], "task": "",
                     "href": it.get("link") or "", "key": ("due", it.get("id")), "sg": it.get("id") or ""})
    return rows


def today_rows(x: dict, c: dict | None = None) -> tuple[list[dict], list[str], bool]:
    """(rows, problems, orchestra_ran): everything today from the sources the page already reads,
    in c's sources order: Orchestra's runs, each configured loop's sessions, the Do next card's
    dated suggestions. Each row: {status (running / done / failed / due / unknown), source, at,
    title, what, cls, task (its drawer), href (its card or file)}; one per key (a run, a loop repo's
    item, a suggestion); sorted by c's order, newest first within one (due: soonest first).
    problems: one line per source that could not be read. orchestra_ran: any Orchestra row."""
    c = c or today_cfg()
    w, now = c["words"], x["now"]
    since = day_start(now, c)
    rows, problems, ran = [], [], False
    for src in c["sources"]:
        try:
            if src == "orchestra":
                got = _orchestra_today(x, c, since)
                ran = bool(got)
                rows += got
            elif src == "loop":
                from . import loop
                ob = loop.observed(x)
                lc = ob.cfg
                repos = set()
                for p in lc.get("projects") or []:
                    name = p.get("name", "") if isinstance(p, dict) else ""
                    try:
                        key = loop.repo_key(p)
                        if key in repos:  # two entries naming one repo: its sessions once
                            continue
                        repos.add(key)
                        rows += _loop_today(p, lc, c, now, since, ob.of(p))
                    except Exception as exc:  # noqa: BLE001 -- one loop that cannot be read is its own line
                        problems.append(w["cant_source"].format(name=w["loop_source"].format(name=name), why=type(exc).__name__))
            elif src == "do_next":
                rows += _due_today(x, c)
        except Exception as exc:  # noqa: BLE001 -- one source's failure is a line, the others still show
            problems.append(w["cant_source"].format(name=w.get(src, src), why=type(exc).__name__))
    seen, out = set(), []
    for r in rows:
        if r["key"] not in seen:
            seen.add(r["key"])
            out.append(r)
    order = c["order"]
    out.sort(key=lambda r: r["at"], reverse=True)
    out.sort(key=lambda r: r["at"] if r["status"] == "due" else B.dt.datetime.min)  # due: soonest first
    out.sort(key=lambda r: order.index(r["status"]) if r["status"] in order else len(order))
    return out, problems, ran


def _today(x: dict) -> str:
    """The Today card: what ran, is running, failed or is due today, from every source the page
    reads (today_rows); counts by status on top. When Orchestra has nothing today its reason (the
    idle line: paused, game mode, battery...) is said under its own heading, not as the whole day."""
    c = today_cfg()
    w, now = c["words"], x["now"]
    rows, problems, ran = B.today_rows(x, c)
    if not rows:
        return B._note(problems) + B.idle_line(x)
    n: dict[str, int] = {}
    for r in rows:
        n[r["status"]] = n.get(r["status"], 0) + 1
    order = c["order"]
    sub = w["count_join"].join(w["count"].get(k, "{n}").format(n=n[k])
                               for k in sorted(n, key=lambda k: order.index(k) if k in order else len(order)))
    items = []
    for r in rows[:c["max"]]:
        if r.get("due"):
            at = r["due"].strftime(c["due_format"])
        else:
            at = r["at"].strftime(c["time_format"])
        what = r["what"]
        if not r.get("due") and r["at"].date() != now.date():  # began before midnight
            what += w["earlier"].format(day=r["at"].strftime(c["day_format"]))
        title = B._cut(r["title"], c["title_chars"])
        attrs = (f' data-today="{B.e(r["status"])}"' + (f' data-task="{B.e(r["task"])}"' if r["task"] else "")
                 + (f' data-sg="{B.e(r["sg"])}"' if r.get("sg") else ""))  # whose deadline: for the focus view
        name = (f'<a class="t" href="{B.e(r["href"])}">{B.e(title)}</a>' if r["href"] and not r["task"]
                else f'<span class="t">{B.e(title)}</span>')
        items.append(f'<li{attrs}><b>{B.e(at)}</b>{name}'
                     f'<span class="why {B.e(r["cls"])}">{B.e(w["row"].format(source=r["source"], what=what))}</span></li>')
    more = len(rows) - c["max"]
    if more > 0:
        items.append(f'<li class="more"><span class="why">{B.e(w["more"].format(n=more))}</span></li>')
    out = f'<div class="why">{B.e(sub)}</div>' + B._note(problems) + f'<ul>{"".join(items)}</ul>'
    if not ran and "orchestra" in c["sources"]:  # Orchestra did nothing today; the loops or Do next did
        out += f'<div class="mh">{B.e(w["orchestra"])}</div>' + B.idle_line(x)
    return out


from . import board as B  # noqa: E402 -- at the end: board imports this module at its own end
