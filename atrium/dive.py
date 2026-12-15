"""The Dive card: Don's daily dive on the live page (Chuen, 25 Nov 2026: "I want Don to test me").

tutor/dive.py is the dive itself: a few open prompts a day drawn from his notes, a countdown on
each, one answer each, marked by the local model straight after it is given, a deeper answer
scoring more; one scored dive a day. This is its card: where today's dive stands, the best
depth, today's marked answers, and the buttons. The prompt, the answer box, the countdown and
each mark are drawn by app.js from the answers to its POSTs (the board never carries a prompt
not yet shown).

Only the live page's own server calls act(): atrium/live.py checks the loopback Host, the
same-origin Origin and the JSON body like its other writes, and this checks the page's token
(run_claude.TOKEN, as the loop and KEATS buttons do). One action at a time. Every word, path
and limit: config_defaults.json "live" -> "board" -> "dive", under config.json "live" -> "board" ->
"dive" (off unless that says "on": true; the dive's own numbers, tiers and prompts are
tutor/tutor.json "dive").

The Dive page (Chuen, 26 Nov 2026: "I want it in a website with animations"): the same dive,
full screen, at the block's "page" -> "path" (live_page/dive.html, dive.css, dive.js): an ocean
that darkens with the depth, a depth gauge, a countdown ring, each mark sliding up straight after
its answer, a sea creature per tier, a last screen with the day. It has no rules of its own: it
reads today's dive from page_data() (tutor/dive.py status) and presses through the same act()
above, with the same token, so the card and the page are one dive. Its colours, timings,
creatures and words are the block's "page", handed to dive.js inside the HTML (page_html).

Never by itself, never unseen (Chuen, 26 Nov 2026: a dive was started with Ollama closed and two
prompts ran out before he saw them, one when the page was only opened for a look). Opening the
card or the page reads; only a press starts or moves a dive, and an open prompt is put on screen
only by a press. The block's "away": again = a press from a page that was not showing the open
prompt gets it with its whole countdown again (tutor/dive.py unseen), and a countdown that ran
out while the tab was hidden or the laptop asleep (no tick with the page visible for gap_ms) is
sent as "again", not as an answer out of time: the prompt goes back unscored. With the local
model unreachable tutor/dive.py refuses to draw or show anything and its line is said here.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import threading
from pathlib import Path

from . import board, conf, context, run_claude

ACTIONS = ("start", "next", "answer", "mark", "again")
_LOCK = threading.Lock()  # one press at a time: a mark is a model call, and the day is one file


def cfg() -> dict:
    return conf.layered(("live", "board", "dive"), ("live", "board", "dive"))


def on(c: dict | None = None) -> bool:
    return bool((c or cfg()).get("on"))


def page_cfg() -> dict | None:
    """What app.js needs to run a dive: the path, the token, its numbers and words. None: off."""
    c = cfg()
    if not on(c):
        return None
    return {"http_path": c["http_path"], "token": run_claude.TOKEN, "said_s": c["said_s"],
            "tick_ms": c["tick_ms"], "answer_chars": c["answer_chars"], "low_s": c["low_s"], "submit_key": c["submit_key"],
            "away": dict(c["away"]),
            "words": dict(c["page_words"])}


def page(c: dict | None = None) -> dict | None:
    """The Dive page's block ("page"), or None while the card, or the page alone, is off."""
    c = c or cfg()
    pg = c.get("page") or {}
    return pg if on(c) and pg.get("on") else None


def page_boot() -> dict:
    """What dive.js starts from: the page block's own keys named in its "send", the POST path
    and this run's token, the answer box's limits, and the tiers (shallowest first, as
    tutor.json has them: a creature is matched to a tier by its place in that list)."""
    from tutor import dive as tdive
    c = cfg()
    pg = c["page"]
    out = {k: pg[k] for k in pg["send"]}
    out.update(http_path=c["http_path"], data_path=pg["data_path"], token=run_claude.TOKEN,
               submit_key=c["submit_key"], answer_chars=c["answer_chars"], result_class=dict(c["result_class"]),
               away=dict(c["away"]),
               tiers=[{"key": t["key"], "name": t["name"], "points": int(t["points"]),
                       "metres": tdive.metres(t["points"])} for t in tdive.tiers()])
    return out


def page_html() -> str:
    """The page's HTML with its settings written in where the file has boot_mark (JSON inside a
    script element: every "<" escaped, so no word of the config can end the element)."""
    pg = cfg()["page"]
    text = (Path(__file__).resolve().parent / conf.section("live")["page_dir"] / pg["file"]).read_text(encoding="utf-8")
    return text.replace(pg["boot_mark"], json.dumps(page_boot(), ensure_ascii=True).replace("<", "\\u003c"))


def page_data(now: dt.datetime | None = None) -> dict:
    """Today's dive for the page as it opens or reloads: tutor/dive.py's status (reads only: no
    model, nothing drawn, nothing timed out), in the shape act() answers with."""
    from tutor import dive as tdive
    return {"ok": True, "said": "", "dive": tdive.status(paths(), now)}


def paths():
    """The tutor's places, on the vault this hub reads (context.VAULT)."""
    from tutor import conf as tconf
    p = tconf.CONFIG["paths"]
    state = os.environ.get(p["state_env"]) or os.path.join(tconf.REPO, *p["state"])
    return tconf.Paths(vault=str(context.VAULT), state=state)


def watch_files() -> list[Path]:
    """What live.fingerprint() stats so the card follows a dive as it goes. [] while off."""
    if not on():
        return []
    from tutor import dive as tdive
    return [Path(tdive.sidecar(paths()))]


def card(x: dict) -> str:
    """The card: today's state and the best depth, the button, the depth bar, the place app.js
    draws the open prompt in, and today's marked answers."""
    from tutor import dive as tdive
    c = cfg()
    e, w = board.e, c["words"]
    v = tdive.status(paths(), x["now"])
    best = v.get("best") or {}
    f = {"count": v["count"], "seconds": v["seconds"], "depth": v["depth_m"], "max": v["max_m"],
         "n": min(v["answered"] + 1, v["count"]), "answered": v["answered"], "unmarked": v["unmarked"],
         "best": best.get("depth_m", 0), "date": best.get("date", "")}
    state = v["status"] if v["status"] in w["state"] else "none"
    if state != "done" and v["unmarked"] and not v["current"] and not v["left"]:
        state = "unmarked"
    head = (f'<span class="lstate"><span class="sd {e(c["state_class"].get(state, ""))}"></span>'
            f'{e(w["state"][state].format(**f))}</span>'
            f'<span class="cd sub">{e((w["best"] if best else w["no_best"]).format(**f))}</span>')
    if state == "unmarked":
        head += f'<span class="lbtn dv-go"><button type="button" data-dive-act="mark">{e(w["mark"])}</button></span>'
    elif state != "done":
        label = w["start"] if state == "none" else w["resume"]
        ask = f' data-confirm="{e(w["confirm_start"].format(**f))}"' if state == "none" and w.get("confirm_start") else ""
        head += f'<span class="lbtn dv-go"><button type="button" data-dive-act="start"{ask}>{e(label)}</button></span>'
    pg = page(c)
    if pg:  # the same dive, full screen (the Dive page)
        head += f'<a class="dv-link" href="{e(pg["path"].lstrip("/"))}">{e(w["page_link"])}</a>'
    bar = ""
    if v["status"] != "none":
        pct = round(100 * v["depth_m"] / v["max_m"]) if v["max_m"] else 0
        bar = f'<div class="bar"><i style="width:{max(0, min(100, pct))}%"></i></div>'
    rows = "".join(
        f'<div class="lg"><span class="t">{e(w["row_n"].format(n=r["n"]))}</span>'
        f'<span class="x">{e(board._cut(w["row"].format(**r), c["line_chars"]))}</span>'
        f'<span class="why {e(c["result_class"].get(r["state"], ""))}">{e(r["outcome"])}</span></div>'
        for r in v["results"])
    if rows:
        rows = f'<div class="mh">{e(w["results"].format(**f))}</div>{rows}'
    return (f'<div class="dive" data-dive style="--c:var(--{e(c["colour"])})"><div class="dv-head">{head}</div>{bar}'
            f'<div class="dv-stage" data-dive-stage></div>{rows}'
            f'<div class="lsaid" data-dive-said role="status"></div></div>')


def act(body: dict, now: dt.datetime | None = None, calls: dict | None = None) -> dict:
    """The POST's work: {"action": start | next | answer | mark | again, "token", and for answer
    "n", "answer", "expired"; for again "n": that prompt ran out with the page hidden}. Returns {"ok", "said", "dive"}: dive = today's dive as tutor/dive.py
    views it (the open prompt with the seconds it has left, each marked answer). `now`, `calls`
    (tests): the time, and the model."""
    c = cfg()
    w = c["words"]
    if not on(c):
        raise ValueError(w["off"])
    if not secrets.compare_digest(str(body.get("token", "")), run_claude.TOKEN):
        raise PermissionError("bad token")
    action = body.get("action")
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    from tutor import dive as tdive
    if not _LOCK.acquire(timeout=float(c["lock_wait_s"])):
        return {"ok": False, "said": w["busy"], "dive": None}
    try:
        p = paths()
        unseen = bool(c["away"]["again"])  # a start or next press comes from a page with no prompt on screen
        try:
            if action == "start":
                v = tdive.start(p, str(c.get("module") or ""), now, calls, unseen=unseen)
            elif action == "next":
                v = tdive.next_prompt(p, now, calls, unseen=unseen)
            elif action == "answer":
                v = tdive.answer(p, body.get("n"), str(body.get("answer") or ""), now, calls,
                                 expired=body.get("expired") is True)
            elif action == "again":
                v = tdive.offer_again(p, body.get("n"), now)
            else:
                v = tdive.mark_again(p, now, calls)
        except tdive.DiveError as exc:  # said on the card; the day as it stands
            return {"ok": False, "said": str(exc), "dive": tdive.status(p, now)}
        return {"ok": True, "said": v.get("said") or "", "dive": v}
    finally:
        _LOCK.release()
