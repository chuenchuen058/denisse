"""Denisse -- multi-step requests, one step at a time.

The roadmap's "honest gap" (2026-11-02): "find my signals coursework, make
a revision list from it and remind me on Thursday" goes to the model as
one turn, with every tool the whole sentence routes to, and an 8B model
does one of the three things and then says it did all of them.

So, only when a request plainly asks for two or more separate actions:

  1. detect      in code, no model call: the request splits on "and" /
                 "then" / commas into at least two parts that each start
                 with an action verb, and some part has a tool cue
                 (tool_router's groups). Unit-tested in
                 scripts/test_planner_multistep.py.
  2. plan        ONE model call, JSON only: {"steps": ["...", ...]}, 2-5
                 short steps. Anything else falls back to the normal turn.
  3. execute     each step goes through the ordinary Brain.respond tool
                 loop, as its own user message, so the router picks tools
                 for that step alone -- and never more than the whole
                 request would have been offered. Earlier steps reach it
                 only as a short summary in that call's system context.
  4. retry once  a step whose tool errored, or whose done-claim the honesty
                 net rejected, gets exactly one more try: the error shown,
                 that exact call refused. A second failure stops the plan
                 and says plainly what failed and what didn't get done.

Nothing here grows SYSTEM_PROMPT: the plan instruction and the per-step
note exist only for the call that uses them, and are never persisted.

DENISSE_PLANNER=0 turns this off -- the control arm of the A/B in
docs/multistep_planning.md.

Two carry-overs, in code (follow-up, 2026-11-02 night):

  found file     when a step's result names a file, the next step that
                 makes something from it gets the file's text (read_file,
                 first FILE_CHARS) in its step context, and the read is
                 recorded as a real tool call. Live, step 2 of "find my
                 signals coursework, make a revision list from it..." had
                 read_file on offer and the path in its summary, and wrote
                 a generic list 3/3 without reading.
  his details    the numbers and names he typed ("25", "Thursday",
                 "London") are pulled from each part of his request and
                 checked against that step's reply. One the reply dropped is
                 added back in the tool's own words, if a tool said it --
                 never from nowhere. Same for a task list the reply only
                 half-named.

DENISSE_PLAN_CARRY=0 turns both off (the control arm of that A/B).

Softcoded (Rule 0, 2026-11-03; second pass 2026-11-04): every word list,
limit and sentence she says or tells the model is in dialogue_rules.json
("multistep"). Whether a part is an action is decided
by sentence structure, not by his wording: it starts with a known action
verb -- or a misspelling of one ("remnd") -- OR it has the shape of an
imperative, verb + object word ("grab my notes", "ping me"), and its first
word is not a pronoun, question word or auxiliary. Splitting is on
conjunctions and punctuation. Whether it is worth planning stays with
tool_router's cues, and the steps themselves with the model.
"""
import calendar
import copy
import functools
import json
import logging
import os
import re

import dialogue_rules
from ollama_output import call_with_schema

_R = dialogue_rules.get("multistep")

MAX_STEPS = _R["max_steps"]
SUMMARY_CHARS = _R["summary_chars"]   # per earlier step, in the next step's context
FILE_CHARS = _R["file_chars"]         # of a found file, in the step that uses it
STEP_CHARS = _R["step_max_chars"]     # longest planned step
ERROR_CHARS = _R["error_chars"]       # of a failed tool's result
_WORD = re.compile(r"[a-z]{%d,}" % _R["min_word_chars"])


def _alternation(phrases) -> str:
    """Phrases as one regex alternation, longest first, any whitespace
    between their words."""
    return "|".join(r"\s+".join(re.escape(w) for w in p.split())
                    for p in sorted(phrases, key=len, reverse=True))


# Leading words that don't change what is being asked.
_LEAD = re.compile(r"^(?:(?:" + _alternation(_R["lead_words"]) + r")[\s,]+)+", re.IGNORECASE)

# Where one action ends and the next begins: , ; or ". ", then any
# joining word, or a joining word on its own.
_CONNECT = _alternation(_R["connectors"])
_SPLIT = re.compile(r"\s*(?:[,;]\s*(?:(?:" + _CONNECT + r")\s+)*|\.\s+|\b(?:" + _CONNECT + r")\b\s*)",
                    re.IGNORECASE)

# A part only counts as an action when it says what to act on (two words
# or more): "find and open my cv" is one job, not two.
_VERBS = frozenset(_R["action_verbs"])
_OBJECT = frozenset(_R["object_markers"])
_NOT_VERB = frozenset(_R["not_verbs"])


def _verb(word: str):
    """The action verb `word` is, allowing a typo; None if it isn't one."""
    return dialogue_rules.closest(word, _VERBS, _R["fuzzy_ratio"], _R["fuzzy_min_len"])


def _is_action(words: list) -> bool:
    """Structure, not wording: a known verb (or a misspelling of one), or
    an imperative's shape -- a first word that isn't a pronoun, question
    word or auxiliary, followed by its object ('grab my', 'ping me')."""
    if not words or len(words) < _R["min_action_words"] or words[0] in _NOT_VERB:
        return False
    # len > 1: min_action_words is data, and at 1 a one-word part has no words[1].
    return bool(_verb(words[0])) or (len(words) > 1 and words[1] in _OBJECT and words[0] not in _OBJECT)

_PLAN_SCHEMA = copy.deepcopy(_R["plan_schema"])
_PLAN_SCHEMA["properties"]["steps"]["maxItems"] = MAX_STEPS
_PLAN_SCHEMA["properties"]["steps"]["items"]["maxLength"] = STEP_CHARS

# No example wording in here. Live on 2026-11-02, an example step ("Find my
# signals coursework notes") was planned for a weather request, and quoting
# "remind me"/"tell me" gave "Remind me to find my Japan flight PDF". The
# code's own split of his sentence goes in the user message instead, so
# the model's job is small: make each part stand alone.
# dialogue_rules.json "plan_prompt".
_PLAN_PROMPT = _R["plan_prompt"]
_STOP = frozenset(_R["stop_words"])


def _switched_on(name: str) -> bool:
    return os.environ.get(name, "1").lower() not in _R["switch_off_values"]


def enabled() -> bool:
    return _switched_on("DENISSE_PLANNER")


def carry_enabled() -> bool:
    return _switched_on("DENISSE_PLAN_CARRY")


def _parts(text: str) -> list:
    return [p for p in (_LEAD.sub("", s.strip(" .!?")) for s in _SPLIT.split(text or "")) if p]


def action_parts(text: str) -> list:
    """The parts of `text` that read as separate instructions."""
    out = []
    for part in _parts(text):
        words = re.findall(r"[a-z']+", part.lower())
        if _is_action(words):
            out.append(part)
    return out


def is_multistep(text: str) -> bool:
    """Cheap and conservative: two or more actions, and at least one of them
    needs a tool. A false negative is today's behaviour; a false positive
    costs a model call and splits one job in two."""
    text = (text or "").strip()
    if not text or len(text) > _R["max_request_chars"] or "\n" in text:
        return False
    import tool_policy
    if tool_policy.cue("reply_preference").match(text):
        # "stop reading out file paths, just ask me if i want them" splits
        # into two verb phrases, but it is one instruction about how she
        # replies (brain._style_note takes it), never a plan of actions.
        return False
    if len(action_parts(text)) < 2:
        return False
    import tool_router
    return bool(tool_router._groups_in(text))


def _words(text: str) -> set:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def _his_words(step: str, request: str) -> bool:
    """Mostly his words. Live, "find my japan flight pdf and then add a
    task..." was planned as "Open the computer and navigate to the folder
    where the Japan flight documents are stored" -- 2 of 8 words his."""
    own = _words(step)
    return bool(own) and len(own & _words(request)) >= len(own) * _R["own_words_ratio"] - 1e-9


def parse_plan(raw, request: str | None = None) -> list | None:
    """The steps, or None for anything that isn't a 2-5 step plan. With
    `request`, there must be one step per part the detector found, each
    mostly in his words: anything else is invented, and the plan dropped."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list) or not 2 <= len(steps) <= MAX_STEPS:
        return None
    if any(not isinstance(s, str) or not s.strip() or len(s) > STEP_CHARS for s in steps):
        return None
    steps = [" ".join(s.split()).rstrip(" .") for s in steps]
    if request is not None and (len(steps) != len(action_parts(request))
                                or not all(_his_words(s, request) for s in steps)):
        return None
    return steps


def make_plan(request: str, chat=None) -> list | None:
    """One JSON-constrained model call. A plan that fails parse_plan is
    replaced by the detector's own parts -- his words, split where he split
    them; a later step's "it" is resolved by step_tools and the summaries.
    None (answer as one turn) only if the model can't be reached or there
    are not 2-5 parts. Never raises."""
    import brain
    chat = chat or functools.partial(brain.local_llm.chat, job=brain.LLM_JOB, api=brain.ollama)
    parts = action_parts(request)
    numbered = "\n".join(f"{i}. {p}" for i, p in enumerate(parts, 1))
    try:
        r = call_with_schema(chat, schema=_PLAN_SCHEMA, enabled=_R["structured_output"],
                 **brain._chat_extra(), model=brain.MODEL, keep_alive=brain.CONFIG["chat"]["keep_alive"],
                 options={"temperature": _R["plan_temperature"], "num_ctx": brain.NUM_CTX,
                          "num_predict": _R["plan_num_predict"]},
                 messages=[{"role": "system", "content": _PLAN_PROMPT},
                           {"role": "user", "content": _R["plan_user_message"].format(request=request, parts=numbered)}])
        raw = brain._get(brain._get(r, "message"), "content", "") or ""
    except Exception as exc:
        logging.warning("Multi-step plan failed, answering as one turn: %s", exc)
        return None
    steps = parse_plan(raw, request)
    if steps is None and 2 <= len(parts) <= MAX_STEPS:
        logging.info("Model plan rejected (%r); using the request's own parts", raw[:ERROR_CHARS])
        steps = parts
    return steps


def _calls(new_messages: list) -> list:
    """[{name, arguments, result}] in order, from one step's messages."""
    out, pending = [], []
    for m in new_messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            pending = [c.get("function", {}) for c in m["tool_calls"]]
        elif m.get("role") == "tool":
            f = pending.pop(0) if pending else {}
            out.append({"name": f.get("name", "?"), "arguments": f.get("arguments") or {},
                        "result": str(m.get("content") or "")})
    return out


BANNED_PREFIX = "Refused: this exact '"


def _tool_error(result: str) -> bool:
    """The tool itself failed, or he said no. Not a policy refusal ("isn't
    available", "you don't move files"): the model was told why and answers
    from that, which is a reply, not a failure. The first live run counted
    those, and stopped a plan because a no-tool step reached for a tool."""
    import learning
    r = (result or "").strip()
    return (r.startswith("User declined") or r.startswith(BANNED_PREFIX)
            or (learning.tool_failed(r) and not r.startswith("Refused")))


def failure(reply: str, calls: list) -> str | None:
    """The raw result that made a step fail, or None: a tool error that
    nothing later in the step made good, or the honesty net replacing a
    done-claim."""
    import brain
    if (reply or "").strip() in (brain.UNCONFIRMED_REPLY, brain.FAILED_REPLY):
        bad = [c for c in calls if brain._confirms_nothing(c["result"])]
        return bad[-1]["result"] if bad else _R["nothing_ran"]
    if calls and _tool_error(calls[-1]["result"]):
        return calls[-1]["result"] or _R["tool_returned_nothing"]
    return None


_FOR_THE_MODEL = re.compile(
    r"\s*\b(?:" + "|".join(re.escape(p) + (r"\b" if p[-1:].isalnum() else "")
                           for p in sorted(_R["model_instruction_starts"], key=len, reverse=True))
    + r").*$", re.I | re.S)


def plain(result: str) -> str:
    """A tool result as something to say to Chuen: no instructions meant
    for the model, no tool names."""
    import brain
    r = " ".join((result or "").split())
    if r.startswith("User declined"):
        return _R["said_no"]
    if r.startswith(BANNED_PREFIX):
        return _R["repeated_call"]
    r = re.sub(r"^Error running '[^']+':\s*|^Error:\s*|^Refused:\s*", "", r)
    r = _FOR_THE_MODEL.sub("", r)
    for name in sorted(brain._TOOL_NAMES, key=len, reverse=True):
        r = r.replace(f"'{name}'", "that").replace(name, "that")
    return r.strip(" .")[:ERROR_CHARS] or _R["tool_failed"]


def _summary(i: int, step: str, reply: str, calls: list) -> str:
    import brain
    said = " ".join((reply or "").split())[:SUMMARY_CHARS]
    good = [c for c in calls if not brain._confirms_nothing(c["result"])]
    got = (" | Found: " + " ".join(good[-1]["result"].split())[:SUMMARY_CHARS]) if good else ""
    return f"{i}. {step} -> {said}{got}"


def _step_note(i: int, n: int, request: str, done: list, error: str | None,
               wanted: list | None = None, file_note: str = "") -> str:
    note = _R["step_note"].format(request=request, i=i, n=n)
    if wanted:
        note += _R["step_note_details"].format(details=", ".join(wanted))
    if done:
        note += _R["step_note_done"].format(done="\n".join(done))
    if file_note:
        note += "\n" + file_note
    if error:
        note += _R["step_note_retry"].format(error=error)
    return note


def _compose(replies: list) -> str:
    """The step replies as one answer. brain's "Want the full path?" offer
    only works as the last thing said, so it moves to the end, once."""
    import brain
    ask, body = False, []
    for r in replies:
        r = (r or "").strip()
        if r.endswith(brain._PATH_ASK):
            ask, r = True, r[:-len(brain._PATH_ASK)].rstrip()
        if r:
            body.append(r)
    return "\n\n".join(body) + (" " + brain._PATH_ASK if ask else "")


# ---- found file -> the step that uses it ------------------------------------

# Text read_file can usefully return. A PDF or .docx comes back as bytes,
# which is worse than nothing in a step's context.
_TEXT_EXT = tuple(_R["text_extensions"])
# find_files gives one path per line; elsewhere a path can sit mid-sentence
# (lazy, so it ends at its extension). "King's College" is in his paths.
_ABS_LINE = re.compile(r"^\s*((?:[A-Za-z]:[\\/]|\\\\)[^\r\n\"<>|?*]+?)\s*$", re.M)
_ABS_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^\r\n\"<>|?*]+?\.[A-Za-z0-9]{1,5}(?=$|[\s\"),;])", re.M)
# search_vault names notes by their path inside the vault: on a line of its
# own (vault_search.py), or in brackets ("From your notes (Atlas/.../x.md):").
_VAULT_NOTE = re.compile(r"(?:^\s*|\()([^\n()\"]+?\.md)(?=\s*$|\))", re.M)
# Steps that make something out of what an earlier step found.
_CONTENT_VERBS = frozenset(_R["content_verbs"])
_REFERS_BACK = re.compile(r"\b(?:" + _alternation(_R["refers_back"]) + r")\b", re.I)


def found_path(calls: list) -> str | None:
    """The text file one step's successful results name, newest first:
    find_files lists newest first, so its first readable path; else a
    vault note search_vault quoted from."""
    import brain
    good = [c for c in calls if not brain._no_evidence(c["result"]) and c["name"] != "read_file"]
    for c in reversed(good):
        for p in _ABS_LINE.findall(c["result"]) + _ABS_PATH.findall(c["result"]):
            p = p.strip().rstrip(".,;")
            if p.lower().endswith(_TEXT_EXT):
                return p
    for c in reversed(good):
        if c["name"] == "search_vault":
            for rel in _VAULT_NOTE.findall(c["result"]):
                rel = rel.strip()
                if not re.match(r"^[A-Za-z]:|^\\\\", rel):
                    import vault_search
                    return os.path.join(vault_search.VAULT, *re.split(r"[\\/]", rel))
    return None


def uses_found(step: str, part: str, finder: str) -> bool:
    """Does this step make something from what `finder` (the step that
    found a file) turned up? An action like "remind me on Thursday" doesn't."""
    for text in (step, part):
        words = re.findall(r"[a-z']+", (text or "").lower())
        if words and dialogue_rules.closest(words[0], _CONTENT_VERBS, _R["fuzzy_ratio"], _R["fuzzy_min_len"]) and (
                _REFERS_BACK.search(text) or _words(text) & _words(finder)):
            return True
    return False


def read_found(path: str, confirm) -> str | None:
    """The file's text through the ordinary read_file tool (so the same
    confirmation and the eval's fixtures apply), or None if it failed."""
    import brain
    text = str(brain._run_tool("read_file", {"path": path, "max_chars": FILE_CHARS}, confirm) or "")
    if brain._no_evidence(text) or text.startswith("Error") or text == "(empty file)":
        logging.info("Found file %s not read: %s", path, text[:120])
        return None
    return text[:FILE_CHARS]


def _file_note(path: str, text: str) -> str:
    return _R["file_note"].format(path=path, text=text)


# ---- his details -> the step that needs them --------------------------------

# Day and month names from the calendar, not typed in here.
_DAYS = tuple(d.lower() for d in calendar.day_name)
_MONTHS = tuple(m.lower() for m in calendar.month_name if m)
_DETAIL = re.compile(
    r"\"([^\"]{2,60})\"|\b(\d+(?:[.:]\d+)?)\b|\b("
    + "|".join(n for n in _DAYS + _MONTHS if n not in _R["ambiguous_month_names"]) + r")\b",
    re.I)


def details(part: str) -> list:
    """The literal numbers and names in one part of his request, as he
    typed them: "start a 25 minute timer" -> ["25"]; "remind me on Thursday"
    -> ["Thursday"]; "check the weather in London" -> ["London"]. Capitalised
    words count as names except the first word and "I"; "may" (the month)
    is left out -- it is usually the verb."""
    out = []
    for m in _DETAIL.finditer(part or ""):
        out.append(next(g for g in m.groups() if g))
    quoted = [m.span() for m in re.finditer(r"\"[^\"]*\"", part or "")]
    for i, m in enumerate(re.finditer(r"\b[A-Za-z][\w'-]*", part or "")):
        w = m.group(0)
        if any(a <= m.start() < b for a, b in quoted):
            continue
        # "I" and its contractions are capitalised by grammar, not names.
        if i and w[0].isupper() and w.split("'")[0] != "I" \
                and w.lower() not in _DAYS + _MONTHS:
            out.append(w)
    seen, uniq = set(), []
    for d in out:
        if d.lower() not in seen:
            seen.add(d.lower())
            uniq.append(d)
    return uniq


def says(text: str, detail: str) -> bool:
    """`detail` is in `text`: as a whole word, any case. A day or month
    also counts in its short form, the way the task list writes it
    ("due Thu 5 Nov")."""
    low = (text or "").lower()
    d = detail.lower()
    forms = [d] + ([d[:3]] if d in _DAYS + _MONTHS else [])
    return any(re.search(r"(?<![\w.])" + re.escape(f) + r"(?![\w])", low) for f in forms)


def _sentences(result: str) -> list:
    """A tool result as sentences fit to say to him (see plain)."""
    out = []
    for s in re.split(r"(?<=[.!?])\s+|\n+", result or ""):
        s = plain(s) if s.strip() else ""
        if s and s != _R["tool_failed"]:
            out.append(s)
    return out


def keep_details(reply: str, wanted: list, calls: list) -> str:
    """The step's reply, with any of his details it dropped added back in
    a successful tool's own words. A detail no tool said stays missing:
    adding it from nowhere would claim something that didn't happen."""
    import brain
    good = [c for c in calls if not brain._confirms_nothing(c["result"])]
    missing = [d for d in wanted if not says(reply, d)]
    added = []
    for d in missing:
        if any(says(a, d) for a in added):
            continue
        for c in reversed(good):
            hit = next((s for s in _sentences(c["result"]) if says(s, d)), None)
            if hit:
                added.append(hit if hit.endswith((".", "!", "?")) else hit + ".")
                break
    reply = (reply or "").strip()
    if added:
        reply = (reply + " " + " ".join(added)).strip()
    return keep_task_names(reply, calls)


_TASK_FILLER = set(_R["task_filler"]) | set(_DAYS) | set(_MONTHS)
# A capitalised word of task-name length, not the first.
_NAME = re.compile(r"(?<!^)\b[A-Z][a-z]{%d,}" % (_R["min_word_chars"] - 1))


def keep_task_names(reply: str, calls: list) -> str:
    """A step that listed his tasks names every one. Live, "list my tasks
    and then start a 25 minute timer" once summarised the list without
    "Spritzer". Missing ones are added from the list itself."""
    lists = [c["result"] for c in calls if c["name"] == "list_tasks"
             and c["result"] and not c["result"].startswith(("Refused", "Error", "User declined"))]
    if not lists:
        return reply
    said = set(_WORD.findall(reply.lower()))
    left = []
    for item in re.findall(r"^\s*-\s+(.+)$", lists[-1], re.M):
        name = re.sub(r"^OVERDUE\s*-\s*", "", item.strip())
        name = re.sub(r"\s*\((?:due|overdue)[^)]*\)\s*$", "", name, flags=re.I).strip()
        # A name in it ("Spritzer") must be said; "some paperwork" isn't
        # naming the task. Without a name, any of its words will do.
        names = {w.lower() for w in _NAME.findall(name)} - _TASK_FILLER
        words = set(_WORD.findall(name.lower())) - _TASK_FILLER
        if (names and not names <= said) or (not names and words and not words & said):
            left.append(name)
    if left:
        reply = (reply.rstrip() + ("\n\n" if reply.strip() else "")
                 + _R["also_on_list"].format(names="; ".join(left))).strip()
    return reply


def step_tools(step: str, previous: str | None, ceiling: set) -> set:
    """The tools one step is offered: routed on the step itself, through
    tool_router's follow-up rule, so "make a revision list from it" gets
    the tools of the step it refers to -- live, without this, it could not
    read the file the step before had just found. Never more than `ceiling`."""
    import brain
    import tool_router
    msgs = ([{"role": "user", "content": previous}] if previous else []) + [{"role": "user", "content": step}]
    return {d["function"]["name"] for d in tool_router.select(brain.TOOL_DEFINITIONS, msgs)} & ceiling


def _file_note_for(found, confirm, messages: list) -> str:
    """The step context for a found file, reading it first if only its path
    is known. `found` is (path, the step that found it, its text or None)."""
    path, _finder, text = found
    if text is None:
        text = read_found(path, confirm)
        if text is not None:
            # A real call, kept like any other: the history and
            # the eval see that the file was read, and from where.
            args = {"path": path, "max_chars": FILE_CHARS}
            messages.extend([{"role": "assistant", "content": "",
                              "tool_calls": [{"function": {"name": "read_file", "arguments": args}}]},
                             {"role": "tool", "content": text}])
    return _file_note(path, text) if text is not None else ""


def _take_turn(bot, step: str, note: str, extra_context: str, confirm, messages: list, made: set) -> tuple:
    """One bot.respond for a step: (reply, calls). Its tool messages join
    `messages`; the mutating calls that worked join `made`."""
    import brain
    extra = "\n\n".join(x for x in (extra_context, note) if x)
    reply, out = bot.respond([{"role": "user", "content": step}], confirm=confirm, extra_context=extra)
    new = out[1:]
    messages.extend(dict(m) for m in new
                    if m.get("role") == "tool" or (m.get("role") == "assistant" and m.get("tool_calls")))
    calls = _calls(new)
    for c in calls:
        if c["name"] in brain.brain_rules.MUTATING_TOOLS and not brain._confirms_nothing(c["result"]):
            made.add(brain._call_key(c["name"], c["arguments"]))
    return reply, calls


def _attempt_step(bot, i: int, step: str, steps: list, request: str, done: list, made: set,
                  wanted: list, file_note: str, extra_context: str, confirm, messages: list) -> tuple:
    """(reply, calls, error): a step tried, and once more if it failed --
    with the exact call that failed (or confirmed nothing) refused."""
    import brain
    error, shown, banned = None, None, set(made)
    for attempt in (1, 2):
        bot._step_banned = banned
        note = _step_note(i, len(steps), request, done, shown, wanted, file_note)
        reply, calls = _take_turn(bot, step, note, extra_context, confirm, messages, made)
        why = failure(reply, calls)
        if why is None:
            return reply, calls, None
        # A retry that only hit the ban says nothing new: keep the
        # first reason, the one worth telling him.
        if not (error and why.startswith(BANNED_PREFIX)):
            error, shown = plain(why), " ".join(why.split())[:ERROR_CHARS]
        if attempt == 1 and any(c["result"].startswith("User declined") for c in calls):
            break  # he said no; trying again isn't a different approach
        banned = set(made) | {brain._call_key(c["name"], c["arguments"])
                              for c in calls if brain._confirms_nothing(c["result"])}
    return reply, calls, error


def _stopped_answer(i: int, step: str, error: str, steps: list, replies: list) -> str:
    """What he is told when step i failed: what worked, what didn't, what is left."""
    answer = _R["stopped"].format(i=i, step=step, error=error.rstrip("."))
    if replies:
        answer = _compose(replies + [answer])
    left = steps[i:]
    if left:
        answer += _R["not_done"].format(steps="; ".join(left))
    return answer


def _found_after(calls: list, part: str):
    """The file this step turned up, for the next step to use: (path, the
    part that found it, its text or None if not read yet), or None."""
    import brain
    reads = [c for c in calls if c["name"] == "read_file" and not brain._no_evidence(c["result"])
             and not c["result"].startswith("Error")]
    path = found_path(calls)
    if reads:
        return (str(reads[-1]["arguments"].get("path") or path or _R["unnamed_file"]), part,
                reads[-1]["result"][:FILE_CHARS])
    return (path, part, None) if path else None


def _run_steps(bot, steps: list, request: str, extra_context: str, confirm, messages: list, ceiling: set):
    """Run the steps in order. (replies, wanted_all), or (answer, None) when a
    step failed for good and the plan stopped there."""
    import brain
    done, replies, made = [], [], set()   # made: mutating calls that worked
    carry = carry_enabled()
    parts = action_parts(request)
    if len(parts) != len(steps):
        parts = steps
    wanted_all = []
    found = None   # (path, the step that found it, its text or None if not read yet)
    for i, step in enumerate(steps, 1):
        bot._plan_tools = step_tools(step, steps[i - 2] if i > 1 else None, ceiling)
        wanted = details(parts[i - 1]) if carry else []
        wanted_all += wanted
        file_note = ""
        if carry and found and uses_found(step, parts[i - 1], found[1]):
            file_note = _file_note_for(found, confirm, messages)
            found = None
        reply, calls, error = _attempt_step(bot, i, step, steps, request, done, made, wanted,
                                            file_note, extra_context, confirm, messages)
        if error:
            return _stopped_answer(i, step, error, steps, replies), None
        if carry:
            reply = keep_details(reply, wanted, calls)
            found = _found_after(calls, parts[i - 1]) or found
        replies.append(reply.strip())
        done.append(_summary(i, step, reply, calls))
    return replies, wanted_all


def run(bot, messages: list, confirm, extra_context: str, request: str):
    """(answer, messages) for a planned multi-step turn, or None to let the
    ordinary single turn handle it."""
    import brain
    import tool_router
    steps = make_plan(request)
    if not steps:
        return None
    # The most any step may be offered: what the whole request routes to.
    ceiling = {d["function"]["name"] for d in tool_router.select(brain.TOOL_DEFINITIONS, messages)}
    saved = {k: getattr(bot, k, None) for k in ("_in_plan", "_plan_tools", "_plan_request", "_step_banned")}
    bot._in_plan, bot._plan_request = True, request
    try:
        replies, wanted_all = _run_steps(bot, steps, request, extra_context, confirm, messages, ceiling)
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
    if wanted_all is None:   # stopped: `replies` is the answer
        messages.append({"role": "assistant", "content": replies})
        return replies, messages
    answer = _compose(replies) or _R["nothing_to_report"]
    # The honesty net's last look: every detail he gave is in the answer, or
    # was never confirmed by any tool (keep_details won't invent it).
    lost = [d for d in wanted_all if not says(answer, d)]
    if lost:
        logging.info("Multi-step answer is missing his details %s: no tool confirmed them", lost)
    messages.append({"role": "assistant", "content": answer})
    return answer, messages
