"""The daily dive: a short test of open prompts, deeper answers scoring more.

Chuen (25 Nov 2026): "I want Don to test me". A few open prompts a day,
each with many valid answers, a countdown on each, one answer each. The
tutor marks every answer straight after it is given (never all at the end:
his standing rule), with a short explanation and a tier: wrong scores
nothing, the first answer a textbook gives scores least, a correct answer
that shows real understanding scores most. Points become metres of depth.

    start(paths, module_text)      today's set, drawn once (the same prompts all day), then the
                                   first prompt; a later call the same day carries on
    next_prompt(paths)             the prompt now open, or the next one (its countdown starts here)
    answer(paths, n, text)         mark prompt n's answer now; out of time scores nothing
    offer_again(paths, n)          the open prompt n back among those not shown: nobody saw it run out
    mark_again(paths)              answers the model could not mark, tried again
    status(paths)                  where today's dive stands; reads only, no model
    run_cli(paths, ...)            python -m tutor dive [--module M] [--status]

The set: topics from each module's topic map that have a tutor note and
notes that cover them, drawn by weight (recent weeks, weak topics from the Anki stats and the learner
model, topics due in the dive's own review queue) with a generator seeded
by the date, so one day is one set. Each prompt's wording is written by the
local model from the notes when it is first shown, then kept.

Marking is grounded the way a consult is (consult.gather): the notes that
hold the topic go to the model, and when no note covers it the answer is
not marked at all. The marker quotes the sentence of the notes an answer
matches and says right, wrong, or "the notes do not state it" (not marked,
never called wrong); a right mark whose quote is not in the notes says so. Coursework notes are never read here (never_sources): a
dive is a recall drill, never a way to get coursework answered.

One scored dive a day; the days, the best depth and the review queue live in
the Don data folder. A missed topic goes into that queue (it comes round
again on a spaced schedule) and into the learner model as a measured belief.
Every number, word, tier and prompt is tutor.json "dive"; nothing here
names a module, a model or the tutor.

Never without the model (Chuen, 26 Nov 2026: a dive was started with Ollama closed, the prompts
came out as the config's plain line and two ran out before he saw them). Before a set is drawn
or a prompt shown, model_down() asks whether the local model answers (model_check); when it does
not, the caller gets say.no_model as a DiveError and nothing is drawn, shown, timed or settled.
A model that answers but writes no usable prompt is said too (say.no_prompt): the plain line is
only for a topic no note covers, which is never scored. And a caller that was not showing the
open prompt (unseen: the hub's page was just opened, hidden or closed) gets it again with its
whole countdown; offer_again() is the page saying a prompt ran out while nobody could see it.
"""
from __future__ import annotations

import datetime as dt
import os
import random
import re
import time

from . import cards, conf, consult, don, model, notes, rules, sources, topics
from .conf import CONFIG, Module, Paths

_K = CONFIG["dive"]
_SAY = _K["say"]
JOB = "dive"  # model.route_jobs name for this job; also its vault commit message (git.messages)

# a prompt's result states (the keys of say.outcome)
MARKED, WRONG, EXPIRED, REFUSED, UNMARKED = "marked", "wrong", "expired", "refused", "unmarked"
FINAL = (MARKED, WRONG, EXPIRED, REFUSED)
MISSED = (WRONG, EXPIRED)
FALLBACK = "fallback"  # a prompt's "by" when the config's line was used, not a model's


class DiveError(ValueError):
    """Something he can be told in one line: no such module, nothing to dive on, no such prompt."""


def reachable() -> bool:
    """Whether the local model's server answers at all (model_check: its path and timeout)."""
    import urllib.request

    import local_llm
    k = _K["model_check"]
    try:
        with urllib.request.urlopen(local_llm.base_url() + k["path"], timeout=float(k["timeout_s"])) as r:
            return 200 <= int(r.status) < 300
    except (OSError, ValueError):
        return False


def model_down(calls: dict | None = None) -> str | None:
    """The line to say when the model that writes and marks the prompts cannot be reached; None
    when it can, when the check is off, or when no engine of the dive is one the check covers
    (model_check.engines; an engine the caller supplies itself, `calls`, needs no server)."""
    k = _K["model_check"]
    if not k["on"]:
        return None
    used = {_K["prompt"]["engine"], _K["mark"]["engine"]} & set(k["engines"])
    if not any(e not in (calls or {}) for e in used) or reachable():
        return None
    return _SAY["no_model"].format(**don.ctx())


def _need_model(calls: dict | None) -> None:
    down = model_down(calls)
    if down:
        raise DiveError(down)


def _clip(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _now(now: dt.datetime | None) -> dt.datetime:
    return (now or dt.datetime.now()).replace(microsecond=0)


# -- tiers and depth -------------------------------------------------------------

def tiers() -> list:
    return _K["tiers"]


def top_points() -> int:
    return max(int(t["points"]) for t in tiers())


def metres(points) -> int:
    return int(round(points * _K["metres_per_point"]))


def tier_for(value) -> dict:
    """The tier a marker named, by key or by name; anything else is the first (shallowest) one."""
    want = str(value or "").strip().casefold()
    for t in tiers():
        if want and want in (str(t["key"]).casefold(), str(t["name"]).casefold()):
            return t
    return tiers()[0]


def _tier_name(key) -> str:
    return next((t["name"] for t in tiers() if t["key"] == key), "")


def outcome(result: dict) -> str:
    """One result in words: the tier with its points and metres, or why it scored nothing."""
    return _SAY["outcome"][result["state"]].format(tier=_tier_name(result.get("tier")),
                                                   points=result.get("points", 0),
                                                   metres=metres(result.get("points", 0)))


# -- the sidecar -------------------------------------------------------------------

def sidecar(paths: Paths) -> str:
    return paths.data(_K["file"])


def load(paths: Paths) -> dict:
    data = don.load_json(paths, _K["file"]) or {}
    data.setdefault("days", {})
    data.setdefault("review", {})
    data.setdefault("best", None)
    return data


def save(paths: Paths, data: dict, today: dt.date) -> str:
    keep = sorted(data["days"])[-int(_K["history_keep"]):]
    data["days"] = {d: data["days"][d] for d in keep}
    data["updated"] = today.isoformat()
    return don.save_json(paths, _K["file"], data)


# -- which topics --------------------------------------------------------------------

_SOURCES: dict = {}  # (vault, module slug) -> (when read, the sources): see sources_cache_s


def material_sources(paths: Paths, module: Module) -> list:
    """The module's notes a dive may read: every source but never_sources (coursework). Reading
    them walks the whole vault, and a dive asks for them at every prompt and every mark, so one
    read is kept for sources_cache_s seconds (25 Nov 2026: about 5 s a module on his vault)."""
    key = (os.path.normcase(os.path.abspath(paths.vault)), module.slug)
    kept = _SOURCES.get(key)
    if kept and time.monotonic() - kept[0] < float(_K["sources_cache_s"]):
        return kept[1]
    never = [re.compile(p) for p in _K["never_sources"]]
    found = [s for s in sources.collect(paths, module) if not any(p.search(s.rel) for p in never)]
    _SOURCES[key] = (time.monotonic(), found)
    return found


def _module(paths: Paths, slug: str) -> Module | None:
    return next((m for m in conf.modules(paths) if m.slug == slug), None)


def review_key(slug: str, topic: str) -> str:
    return f"{slug}|{topic.strip().lower()}"


def _claims(core) -> set:
    """The learner model's current claims, lower case ({} when it cannot be read)."""
    try:
        if core is None:
            from learner import core
        return {str(b.get("claim", "")).lower() for b in core.load()["beliefs"]
                if b.get("status") == "current" and b.get("area") in _K["pick"]["learner_areas"]}
    except Exception:  # noqa: BLE001 -- no learner model: the Anki stats and the queue still weigh
        return set()


def _learner_weak(title: str, topic: str, claims: set) -> bool:
    c = dict(don.ctx(), module=title, topic=topic)
    return any(tpl.format(**c).lower() in claims
               for tpl in (CONFIG["learner"]["weak_claim"], _K["learner"]["missed_claim"]))


def candidates(paths: Paths, today: dt.date, module: Module | None = None, core=None,
               data: dict | None = None) -> list:
    """Every topic a dive may ask about, with its weight, in a fixed order:
    [{module, module_title, code, topic, weeks, weight, weak, review}]."""
    data = load(paths) if data is None else data
    claims = _claims(core)
    w = _K["pick"]["weights"]
    span = max(1, int(_K["pick"]["recent_weeks"]))
    out = []
    for m in ([module] if module is not None else conf.modules(paths)):
        scope = rules.scope_weeks(paths, m, today)  # an exam ahead: the dive stays inside its weeks
        stats = don.load_json(paths, CONFIG["don"]["anki_file"].format(slug=m.slug)) or {}
        weak = {str(t).lower() for t in stats.get("weak", [])}
        rows = []
        for t in (topics.load(paths, m) or {}).get("topics", []):
            name = str(t.get("name") or "").strip()
            try:
                weeks = sorted({int(x) for x in t.get("lectures") or []})
            except (TypeError, ValueError):
                continue
            noted = [wk for wk in weeks if os.path.isfile(notes.note_path(m, wk))]
            if name and noted and (scope is None or set(noted) & scope):
                rows.append((name, noted))
        if not rows:
            continue
        latest = max(max(noted) for _name, noted in rows)
        for name, noted in rows:
            recency = max(0.0, 1 - (latest - max(noted)) / span)
            queued = data["review"].get(review_key(m.slug, name))
            due = bool(queued and str(queued.get("due", "")) <= today.isoformat())
            is_weak = name.lower() in weak or _learner_weak(m.title, name, claims)
            weight = w["base"] + w["recent"] * recency + (w["weak"] if is_weak else 0) + (w["review"] if due else 0)
            out.append({"module": m.slug, "module_title": m.title, "code": m.code, "topic": name, "weeks": noted,
                        "weight": round(weight, 4), "weak": is_weak, "review": due})
    out.sort(key=lambda c: (c["module"], c["topic"].lower()))
    return out


def draw(cands: list, date: dt.date, count: int | None = None, seed: str | None = None) -> list:
    """`count` of the candidates, by weight, for this date: the same list, seed and date give
    the same draw. No topic twice until every topic has been drawn once."""
    rng = random.Random(f'{_K["seed"] if seed is None else seed}|{date.isoformat()}')
    count = int(_K["count"] if count is None else count)
    out, pool = [], []
    while cands and len(out) < count:
        if not pool:
            pool = list(cands)
        weights = [max(float(c["weight"]), 0.0) for c in pool]
        at = rng.choices(range(len(pool)), weights=weights)[0] if sum(weights) > 0 else rng.randrange(len(pool))
        out.append(pool.pop(at))
    return out


def _grounded(paths: Paths, c: dict, cache: dict) -> bool:
    """Whether the notes cover a candidate's topic well enough to mark an answer on it
    (the same test mark() makes). `cache`: each module's sources, read once per draw."""
    module = _module(paths, c["module"])
    if module is None:
        return False
    if c["module"] not in cache:
        cache[c["module"]] = material_sources(paths, module)
    found = consult.gather(paths, module, _K["ground"]["query"].format(topic=c["topic"], prompt=""),
                           collected=cache[c["module"]])
    return bool(found["notes"]) and found["coverage"] >= float(_K["ground"]["min_coverage"])


def pick(paths: Paths, cands: list, today: dt.date) -> list:
    """The day's topics: the weighted draw of every candidate, in that order, keeping the ones
    the notes cover, until there are count; fewer than count covered: they come round again."""
    count, cache, good = int(_K["count"]), {}, []
    for c in draw(cands, today, count=len(cands)):
        if _grounded(paths, c, cache):
            good.append(c)
            if len(good) == count:
                break
    return [good[i % len(good)] for i in range(count)] if good else []


def _new_day(paths: Paths, today: dt.date, module: Module | None, core, data: dict) -> dict | None:
    picked = pick(paths, candidates(paths, today, module, core, data), today)
    if not picked:
        return None
    keys = ("module", "module_title", "code", "topic", "weeks", "weak", "review")
    return {"date": today.isoformat(), "module": module.slug if module is not None else "", "status": "open",
            "started": None, "finished": None, "points": 0, "depth_m": 0,
            "prompts": [dict({k: c[k] for k in keys}, n=n, prompt="", by="", shown_at=None, answered_at=None,
                             answer="", result=None) for n, c in enumerate(picked, 1)]}


# -- one prompt: its wording, its marking ----------------------------------------------

def _ask(block: dict, calls: dict | None, system: str, user: str) -> dict:
    """One JSON answer from the block's engine (cards._ask's retry on a reply with no JSON),
    with the block's Ollama options: a short reply cap, so a model that runs on is cut off
    in seconds, not at the general cap (25 Nov 2026: one mark repeated itself for 42 s)."""
    call = cards.engine_call(block["engine"], calls)
    with model.job(JOB):
        for attempt in range(1 + CONFIG["model"]["json_retries"]):
            data = model.parse(model.invoke(call, system, user if attempt == 0 else user + CONFIG["prompt"]["retry"],
                                            schema=block["schema"], options=block.get("options")))
            if data is not None:
                return data
    raise model.ModelError(CONFIG["say"]["no_json"])


def _ground(paths: Paths, module: Module, p: dict) -> dict:
    query = _K["ground"]["query"].format(topic=p["topic"], prompt=p["prompt"])
    return consult.gather(paths, module, query, collected=material_sources(paths, module))


def write_prompt(paths: Paths, day: dict, p: dict, calls: dict | None = None) -> tuple:
    """(text, by): the open prompt for one drawn topic, written by prompt.engine from the notes;
    the config's fallback line when there is no engine or no note (marking refuses those, so
    they are never scored). A model that fails or gives no usable prompt: DiveError
    (say.no_prompt), unless prompt.fallback_on_failure allows the plain line there too."""
    module = _module(paths, p["module"])
    c = dict(don.ctx(), module=p["module_title"], code=p["code"], topic=p["topic"])
    fallback = (_K["prompt"]["fallback"].format(**c), FALLBACK)
    engine = _K["prompt"]["engine"]
    if not engine or module is None:
        return fallback
    try:
        found = _ground(paths, module, p)
        if not found["notes"]:
            return fallback  # marking will refuse it: nothing covers the topic
        asked = [q["prompt"] for q in day["prompts"]
                 if q["prompt"] and (q["module"], q["topic"]) == (p["module"], p["topic"])]
        avoid = _K["prompt"]["avoid"].format(asked=_K["prompt"]["avoid_sep"].join(asked)) if asked else ""
        system = _K["prompt"]["system"].format(**c)
        user = _K["prompt"]["user"].format(avoid=avoid, schema=_K["prompt"]["schema"], text=found["text"], **c)
        text = _clip(_ask(_K["prompt"], calls, system, user).get("prompt"), _K["prompt"]["chars"])
        why = "" if text else _SAY["no_prompt_empty"]
    except Exception as exc:  # noqa: BLE001 -- said, never a made-up line in a scored dive
        text, why = "", _clip(exc, _K["mark"]["explanation_chars"]) or type(exc).__name__
    if text:
        return text, engine
    if _K["prompt"]["fallback_on_failure"]:
        return fallback
    raise DiveError(_SAY["no_prompt"].format(n=p["n"], topic=p["topic"], why=why, **don.ctx()))


def _refused(key: str, p: dict) -> dict:
    return {"state": REFUSED, "tier": "", "points": 0, "sources": [],
            "explanation": _SAY[key].format(topic=p["topic"], **don.ctx())}


def mark(paths: Paths, p: dict, calls: dict | None = None) -> dict:
    """One answer's result: {state, tier, points, explanation, sources}. Grounded in the notes
    that hold the prompt's topic; no such notes (or too little of them) and it is refused, not
    guessed, and so is an answer the marker says the notes do not state. A model that fails
    leaves it unmarked."""
    module = _module(paths, p["module"])
    if module is None:
        return _refused("refused_no_notes", p)
    found = _ground(paths, module, p)
    if not found["notes"]:
        return _refused("refused_no_notes", p)
    if found["coverage"] < float(_K["ground"]["min_coverage"]):
        return _refused("refused_thin", p)
    k = _K["mark"]
    words = k["verdicts"]
    c = don.ctx(module, topic=p["topic"], **words)
    # the rules note's text is not added here (as it is for cards and quizzes): measured on the
    # local model, 25 Nov 2026, with it a nonsense answer was marked right 4 times in 4, without it 0 in 4
    system = k["system"].format(**c)
    user = k["user"].format(prompt=p["prompt"], answer=p["answer"], schema=k["schema"], text=found["text"],
                            tiers="\n".join(k["tier_line"].format(**t) for t in tiers()),
                            keys=k["keys_sep"].join(t["key"] for t in tiers()),
                            verdicts=k["keys_sep"].join(words.values()), **c)
    try:
        data = _ask(k, calls, system, user)
    except Exception as exc:  # noqa: BLE001 -- his answer is kept and can be marked again
        return {"state": UNMARKED, "tier": "", "points": 0, "sources": [],
                "explanation": _SAY["unmarked"].format(why=_clip(exc, k["explanation_chars"]) or type(exc).__name__,
                                                       **don.ctx())}
    verdict = str(data.get("verdict") or "").strip().casefold()
    explanation = _clip(data.get("explanation"), k["explanation_chars"]) or _SAY["no_explanation"].format(**don.ctx())
    if verdict == words["wrong"].casefold():
        return {"state": WRONG, "tier": "", "points": 0, "explanation": explanation, "sources": found["links"]}
    if verdict != words["right"].casefold():  # the notes do not state it (or no verdict at all): not guessed
        return dict(_refused("refused_unsupported", p), sources=found["links"])
    tier = tier_for(data.get("tier"))
    backed = cards.backed_by(data.get("notes_say"), found["text"])  # the quote is really in the notes
    if not backed:
        explanation += k["unbacked"].format(**don.ctx())
    return {"state": MARKED, "tier": tier["key"], "points": int(tier["points"]), "explanation": explanation,
            "sources": found["links"], "backed": backed}


# -- what a result feeds ------------------------------------------------------------------

def _queue(data: dict, p: dict, result: dict, today: dt.date) -> None:
    """The review queue (Anki-style): a miss comes due after the first interval; a later
    correct answer moves the topic one interval on, past the last it leaves the queue."""
    steps = [int(d) for d in _K["review"]["intervals_days"]]
    key = review_key(p["module"], p["topic"])
    queue = data["review"]
    if not steps:
        return
    if result["state"] in MISSED:
        queue[key] = {"module": p["module"], "topic": p["topic"], "step": 0, "last": today.isoformat(),
                      "due": (today + dt.timedelta(days=steps[0])).isoformat(),
                      "lapses": int((queue.get(key) or {}).get("lapses", 0)) + 1}
    elif result["state"] == MARKED and key in queue:
        step = int(queue[key].get("step", 0)) + 1
        if step >= len(steps):
            del queue[key]
        else:
            queue[key].update(step=step, last=today.isoformat(),
                              due=(today + dt.timedelta(days=steps[step])).isoformat())


def _feed(p: dict, result: dict, today: dt.date, core=None) -> bool:
    """A miss into the learner model as a measured belief (the prompt as evidence); a later
    correct answer supersedes it. Never raises: the mark stands without it."""
    lc = _K["learner"]
    if not lc["enabled"] or result["state"] not in MISSED + (MARKED,):
        return False
    try:
        if core is None:
            from learner import core
        c = dict(don.ctx(), module=p["module_title"], topic=p["topic"])
        missed, ok = lc["missed_claim"].format(**c), lc["ok_claim"].format(**c)
        data = core.load()
        current = {b["claim"].lower(): b for b in data["beliefs"] if b.get("status") == "current"}
        evidence = lc["evidence"].format(date=today.isoformat(), prompt=p["prompt"], outcome=outcome(result), **c)
        if result["state"] in MISSED and missed.lower() not in current:
            if ok.lower() in current:
                core.supersede(data, current[ok.lower()]["id"], missed, "measured", evidence)
            else:
                core.add_belief(data, missed, lc["area"], "measured", evidence)
        elif result["state"] == MARKED and missed.lower() in current:
            core.supersede(data, current[missed.lower()]["id"], ok, "measured", evidence)
        else:
            return False
        core.save(data)
        core.write_note(data)
        return True
    except Exception:  # noqa: BLE001
        return False


def _points(day: dict) -> int:
    return sum(int((p["result"] or {}).get("points", 0)) for p in day["prompts"])


def _settle(paths: Paths, data: dict, day: dict, p: dict, result: dict, now: dt.datetime, core) -> None:
    """A prompt's result into the day: the queue and the learner model for a final one; the
    day done (and the best depth) once every prompt has a final result."""
    p["result"] = result
    today = dt.date.fromisoformat(day["date"])
    if result["state"] in FINAL:
        _queue(data, p, result, today)
        if _feed(p, result, today, core):
            day["learner"] = True
    day["points"] = _points(day)
    day["depth_m"] = metres(day["points"])
    if all(q["result"] and q["result"]["state"] in FINAL for q in day["prompts"]):
        day["status"], day["finished"] = "done", now.isoformat()
        best = data.get("best")
        if not best or day["depth_m"] > int(best.get("depth_m", 0)):
            data["best"] = {"depth_m": day["depth_m"], "date": day["date"]}


def _commit(paths: Paths, day: dict, core, say) -> None:
    """The finished day into the vault's own git: the sidecar, and the learner files it wrote."""
    files = [sidecar(paths)]
    try:
        if day.get("learner"):
            if core is None:
                from learner import core
            files += [str(core.STORE), str(core.NOTE)]
        don.commit(paths, files, JOB, say=say)
    except Exception as exc:  # noqa: BLE001 -- the dive is saved; the commit is tried by the next job
        say(CONFIG["say"]["not_committed"].format(why=exc))


# -- the view ---------------------------------------------------------------------------

def _open(day: dict) -> dict | None:
    """The prompt shown and not answered yet."""
    return next((p for p in day["prompts"] if p["shown_at"] and p["result"] is None), None)


def _elapsed(p: dict, now: dt.datetime) -> float:
    return (now - dt.datetime.fromisoformat(p["shown_at"])).total_seconds()


def _result_view(p: dict) -> dict:
    r = p["result"]
    return {"n": p["n"], "module": p["module_title"], "topic": p["topic"], "prompt": p["prompt"],
            "answer": p["answer"], "state": r["state"], "tier": _tier_name(r.get("tier")),
            "tier_key": r.get("tier") or "",
            "points": r.get("points", 0), "metres": metres(r.get("points", 0)), "outcome": outcome(r),
            "explanation": r.get("explanation", ""), "sources": list(r.get("sources") or [])}


def streak(data: dict, today: dt.date) -> int:
    """Days in a row with a finished dive, up to today; while today's is not finished yet, up
    to yesterday (a streak is not lost until a day has gone by without one)."""
    done = {d for d, day in data["days"].items() if day.get("status") == "done"}
    at = today if today.isoformat() in done else today - dt.timedelta(days=1)
    n = 0
    while at.isoformat() in done:
        n += 1
        at -= dt.timedelta(days=1)
    return n


def view(data: dict, now: dt.datetime, said: str = "", last: int | None = None) -> dict:
    """Today's dive as the command line and the page show it. Future prompts are never in it."""
    today = now.date().isoformat()
    day = data["days"].get(today)
    count = len(day["prompts"]) if day else int(_K["count"])
    out = {"date": today, "status": day["status"] if day else "none", "count": count,
           "seconds": int(_K["seconds"]), "points": 0, "depth_m": 0, "max_m": metres(count * top_points()),
           "answered": 0, "unmarked": 0, "current": None, "results": [], "left": 0, "best": data.get("best"),
           "streak": streak(data, now.date()), "said": said, "last": last}
    if not day:
        return out
    results = [_result_view(p) for p in day["prompts"] if p["result"]]
    out.update(points=_points(day), depth_m=metres(_points(day)), results=results, answered=len(results),
               unmarked=sum(1 for r in results if r["state"] == UNMARKED),
               left=sum(1 for p in day["prompts"] if not p["shown_at"]))
    cur = _open(day)
    if cur:
        out["current"] = {"n": cur["n"], "of": count, "module": cur["module_title"], "topic": cur["topic"],
                          "prompt": cur["prompt"], "seconds": int(_K["seconds"]),
                          "left_s": round(max(0.0, _K["seconds"] - _elapsed(cur, now)), 1)}
    return out


def _locked(v: dict) -> str:
    return _SAY["locked"].format(depth=v["depth_m"], max=v["max_m"], **don.ctx())


# -- the actions ------------------------------------------------------------------------

def status(paths: Paths, now: dt.datetime | None = None) -> dict:
    """Where today's dive stands. Reads only: nothing is drawn, timed out or marked."""
    return view(load(paths), _now(now))


def start(paths: Paths, module_text: str = "", now: dt.datetime | None = None, calls: dict | None = None,
          core=None, say=None, unseen: bool = False) -> dict:
    """Today's dive: drawn on the day's first call (for one module when named), the same set
    for the rest of the day; then next_prompt(). Nothing is drawn while the model is down."""
    stamp = _now(now)
    today = stamp.date()
    rules.load(paths)
    data = load(paths)
    if today.isoformat() not in data["days"]:
        _need_model(calls)
        module = None
        if (module_text or "").strip():
            known = conf.modules(paths)
            module = conf.find_module(module_text, known)
            if module is None:
                raise DiveError(_SAY["no_module"].format(text=module_text.strip(), **don.ctx(),
                                                         modules=_SAY["list_sep"].join(m.title for m in known)))
        day = _new_day(paths, today, module, core, data)
        if day is None:
            where = _SAY["no_topics_module"].format(module=module.title) if module is not None else ""
            raise DiveError(_SAY["no_topics"].format(module=where, **don.ctx()))
        data["days"][today.isoformat()] = day
        save(paths, data, today)
    return next_prompt(paths, now, calls, core, say, unseen)


def _put_back(p: dict) -> None:
    """An open prompt back among those not shown yet: its wording is kept, its countdown is not."""
    p["shown_at"] = None
    p["again"] = int(p.get("again", 0)) + 1


def next_prompt(paths: Paths, now: dt.datetime | None = None, calls: dict | None = None, core=None,
                say=None, unseen: bool = False) -> dict:
    """The open prompt with the time it has left; one whose time ran out unanswered is settled
    at nothing first; else the next prompt, written now, its countdown starting as it is
    returned. Nothing left to show: the day as it stands.

    unseen: the caller was not showing the open prompt (a page just opened, or one that was
    hidden or closed), so nobody saw its countdown: it is shown again with all its seconds and
    never settled as out of time here. With the model down nothing is shown, put back or
    settled: DiveError (say.no_model)."""
    say = say or (lambda line: None)
    stamp = _now(now)
    today = stamp.date()
    rules.load(paths)
    data = load(paths)
    day = data["days"].get(today.isoformat())
    if day is None:
        raise DiveError(_SAY["bad_prompt"].format(n=1))
    if day["status"] == "done":
        v = view(data, stamp)
        return dict(v, said=_locked(v))
    cur = _open(day)
    if cur is not None and not unseen and _elapsed(cur, stamp) <= _K["seconds"] + _K["grace_s"]:
        return view(data, stamp)
    if cur is not None or any(not p["shown_at"] for p in day["prompts"]):
        _need_model(calls)
    if cur is not None and unseen:
        _put_back(cur)
    elif cur is not None:
        cur["answered_at"] = stamp.isoformat()
        _settle(paths, data, day, cur, {"state": EXPIRED, "tier": "", "points": 0, "sources": [],
                                        "explanation": _SAY["expired"].format(seconds=_K["seconds"])}, stamp, core)
        save(paths, data, today)
        if day["status"] == "done":
            _commit(paths, day, core, say)
        return view(data, stamp, last=cur["n"])
    nxt = next((p for p in day["prompts"] if not p["shown_at"]), None)
    if nxt is None:
        return view(data, stamp)
    if nxt["by"] == FALLBACK:  # a plain line kept from before (put back, unseen) is written properly now
        nxt["prompt"] = ""
    if not nxt["prompt"]:
        nxt["prompt"], nxt["by"] = write_prompt(paths, day, nxt, calls)
    stamp = _now(now)  # after the wording was written: the countdown is his, not the model's
    nxt["shown_at"] = stamp.isoformat()
    day["status"] = "running"
    day["started"] = day["started"] or stamp.isoformat()
    save(paths, data, today)
    return view(data, stamp)


def answer(paths: Paths, n, text: str, now: dt.datetime | None = None, calls: dict | None = None, core=None,
           expired: bool = False, say=None) -> dict:
    """Mark the open prompt n's answer, now. Past its seconds (by this clock, or because the
    page's countdown ran out: expired) it scores nothing and no model is asked."""
    say = say or (lambda line: None)
    stamp = _now(now)
    today = stamp.date()
    rules.load(paths)
    data = load(paths)
    day = data["days"].get(today.isoformat())
    cur = _open(day) if day else None
    if cur is None or str(cur["n"]) != str(n).strip():
        raise DiveError(_SAY["bad_prompt"].format(n=n))
    cur["answered_at"] = stamp.isoformat()
    cur["answer"] = _clip(text, _K["answer_chars"])
    zero = {"tier": "", "points": 0, "sources": []}
    if expired or _elapsed(cur, stamp) > _K["seconds"] + _K["grace_s"]:
        result = dict(zero, state=EXPIRED, explanation=_SAY["expired"].format(seconds=_K["seconds"]))
    elif not cur["answer"]:
        result = dict(zero, state=WRONG, explanation=_SAY["empty"])
    else:
        # his answer is on disk before the model is asked: a hub that stops mid-mark loses nothing
        cur["result"] = dict(zero, state=UNMARKED, explanation="")
        save(paths, data, today)
        result = mark(paths, cur, calls)
    _settle(paths, data, day, cur, result, _now(now), core)
    save(paths, data, today)
    if day["status"] == "done":
        _commit(paths, day, core, say)
    return view(data, _now(now), last=cur["n"])


def offer_again(paths: Paths, n, now: dt.datetime | None = None) -> dict:
    """The open prompt n back among those not shown yet, unscored: the page says its countdown
    ran out while nobody could see it (the tab was hidden, the laptop asleep). It is shown
    again, with all its seconds, at the next start() or next_prompt()."""
    stamp = _now(now)
    today = stamp.date()
    data = load(paths)
    day = data["days"].get(today.isoformat())
    cur = _open(day) if day else None
    if cur is None or str(cur["n"]) != str(n).strip():
        raise DiveError(_SAY["bad_prompt"].format(n=n))
    _put_back(cur)
    save(paths, data, today)
    return view(data, stamp, said=_SAY["again"].format(n=cur["n"], **don.ctx()))


def mark_again(paths: Paths, now: dt.datetime | None = None, calls: dict | None = None, core=None,
               say=None) -> dict:
    """Every answer the model could not mark, tried once more."""
    say = say or (lambda line: None)
    stamp = _now(now)
    today = stamp.date()
    rules.load(paths)
    data = load(paths)
    day = data["days"].get(today.isoformat())
    waiting = [p for p in (day["prompts"] if day else []) if p["result"] and p["result"]["state"] == UNMARKED]
    if not waiting:
        raise DiveError(_SAY["nothing_unmarked"])
    for p in waiting:
        _settle(paths, data, day, p, mark(paths, p, calls), _now(now), core)
        save(paths, data, today)
    if day["status"] == "done":
        _commit(paths, day, core, say)
    return view(data, _now(now), last=waiting[-1]["n"])


# -- the command line ---------------------------------------------------------------------

def _best_on(v: dict) -> tuple:
    best = v.get("best") or {}
    return best.get("depth_m", 0), (_SAY["best_on"].format(date=best["date"]) if best.get("date") else "")


def render_status(v: dict) -> str:
    best, best_on = _best_on(v)
    key = {"none": "cli_status_none", "done": "cli_status_done"}.get(v["status"], "cli_status_running")
    return _SAY[key].format(n=min(v["answered"] + 1, v["count"]), count=v["count"], depth=v["depth_m"],
                            max=v["max_m"], best=best, best_on=best_on, **don.ctx())


def _say_result(v: dict, n, say) -> None:
    r = next((r for r in v["results"] if r["n"] == n), None)
    if r is None:
        return
    say(_SAY["cli_result"].format(outcome=r["outcome"], explanation=r["explanation"]))
    if r["sources"]:
        say(_SAY["cli_sources"].format(sources=_SAY["list_sep"].join(r["sources"])))
    say(_SAY["cli_depth"].format(depth=v["depth_m"]))


def run_cli(paths: Paths, module_text: str = "", status_only: bool = False, calls: dict | None = None, core=None,
            ask=input, say=print, clock=None) -> int:
    """python -m tutor dive: prompt, his one answer, the mark, the next prompt. The countdown
    cannot cut a typed line short, so an answer entered after its seconds scores nothing.
    `clock` (tests): a function giving the time now. Exit 1: nothing to dive on, or answers
    left unmarked."""
    now = (lambda: clock()) if clock else (lambda: None)
    if status_only:
        say(render_status(status(paths, now())))
        return 0
    try:
        v = start(paths, module_text, now(), calls, core, say)
    except DiveError as exc:
        say(str(exc))
        return 1
    asked = False
    try:
        if v["unmarked"]:
            v = mark_again(paths, now(), calls, core, say)
            _say_result(v, v["last"], say)
            v = next_prompt(paths, now(), calls, core, say)
        while True:
            if v.get("last"):  # a prompt left open earlier ran out of time
                _say_result(v, v["last"], say)
                v = next_prompt(paths, now(), calls, core, say)
                continue
            cur = v["current"]
            if cur is None:
                break
            if not asked:
                say(_SAY["cli_intro"].format(date=v["date"], count=v["count"], seconds=v["seconds"], max=v["max_m"],
                                             **don.ctx()))
                asked = True
            say(_SAY["cli_prompt"].format(n=cur["n"], count=cur["of"], module=cur["module"], topic=cur["topic"],
                                          prompt=cur["prompt"]))
            try:
                text = ask(_SAY["cli_ask"].format(seconds=int(cur["left_s"])))
            except (EOFError, KeyboardInterrupt):
                return 1  # he left: the open prompt runs out by itself
            v = answer(paths, cur["n"], text, now(), calls, core, say=say)
            _say_result(v, cur["n"], say)
            v = next_prompt(paths, now(), calls, core, say)
    except DiveError as exc:  # the model went away part way: said, and the day stays as it stands
        say(str(exc))
        return 1
    if v["unmarked"]:
        say(_SAY["cli_unmarked"].format(n=v["unmarked"]))
        return 1
    best, best_on = _best_on(v)
    say(_SAY["cli_done"].format(depth=v["depth_m"], max=v["max_m"], points=v["points"], best=best,
                                best_on=best_on) if asked else (v["said"] or render_status(v)))
    return 0
