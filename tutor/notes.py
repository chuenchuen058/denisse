"""Tutor notes in the vault: laid out from the model's lists, written only
over what Denisse herself wrote.

Every line of the note comes from a template in tutor.json ("note"). Links
are only made to things that exist (the week note, the module hub, source
files inside the vault), so scripts/vault_contract.py never finds a broken
one. The frontmatter carries name/description/updated/tags as the contract
asks, with a name slug unique to the module and week.

Overwrite rule (the same as study_brief.py's drafts): the state remembers
a fingerprint of every note she wrote. A note on disk that no longer fits
it is his -- edited or written by him -- and is never touched; her new
version goes beside it with a copy suffix and its own name slug.

The fingerprint is of the note's normalised text (tutor.json note.ours),
so line endings, a BOM, trailing blanks or a tool rewriting the front
matter's dates or list layout are not taken for an edit of his (Chuen,
26 Nov 2026: copies appeared beside notes he had never touched).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re

from .conf import CONFIG, Module, tutor_name

_N = CONFIG["note"]
_P = CONFIG["paths"]
_O = _N["ours"]
_FRONT = re.compile(_O["front"])
_FRONT_KEY = re.compile(_O["front_key"])
_FRONT_ITEM = re.compile(_O["front_item"])
_FRONT_INLINE = re.compile(_O["front_inline_list"])


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _unquote(value: str) -> str:
    value = value.strip()
    for q in _O["front_quotes"]:
        if len(value) >= 2 * len(q) and value.startswith(q) and value.endswith(q):
            return value[len(q):-len(q)]
    return value


def _front(block: str) -> str:
    """The front matter as 'key: value' lines that read the same however a
    tool laid them out: ignored keys gone, a list in one form, no quotes."""
    entries = []  # [key, value, list items]
    for line in block.split("\n"):
        key = _FRONT_KEY.match(line)
        item = _FRONT_ITEM.match(line)
        if key:
            entries.append([key.group(1), key.group(2).strip(), []])
        elif item and entries:
            entries[-1][2].append(item.group(1))
        elif line.strip():  # a value carried over a line, or a line that is no key at all
            if entries:
                entries[-1][1] = (entries[-1][1] + " " + line.strip()).strip()
            else:
                entries.append(["", line.strip(), []])
    ignore = {k.lower() for k in _O["front_ignore_keys"]}
    out = []
    for key, value, items in entries:
        if key.lower() in ignore:
            continue
        inline = _FRONT_INLINE.match(value)
        if inline and not items:
            items, value = [x for x in inline.group(1).split(_O["front_list_sep"].strip()) if x.strip()], ""
        if items and not value:
            value = _O["front_list"].format(items=_O["front_list_sep"].join(_unquote(x) for x in items))
        else:
            value = _unquote(value)
        out.append(f"{key}: {value}")
    return "\n".join(sorted(out) if _O["front_sort"] else out)


def normalise(text: str) -> str:
    """`text` with everything a tool may change without it being an edit
    of his taken out (note.ours); what is left differs only by a real edit."""
    if _O["strip_bom"]:
        text = text.lstrip("﻿")
    if _O["line_endings"]:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    front = _FRONT.match(text)
    if front:
        text = "---\n" + _front(front.group(1)) + "\n---\n" + text[front.end():]
    if _O["trailing_space"]:
        text = "\n".join(line.rstrip() for line in text.split("\n"))
    if _O["end_newlines"]:
        text = text.rstrip("\n") + "\n"
    return text


def fingerprint(text: str) -> str:
    """What the state keeps for a note she wrote: the scheme, then the hash
    of the normalised text."""
    return _O["scheme"] + _hash_text(normalise(text))


def read(path: str) -> str | None:
    """The note's text as it is on disk (line endings kept), None if unreadable."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            return f.read()
    except OSError:
        return None


def matches(text: str, stored: str | None) -> bool:
    """Does `text` fit a stored fingerprint? One without the scheme is from
    before normalising: the hash of the raw text, line endings aside."""
    if not stored:
        return False
    if stored.startswith(_O["scheme"]):
        return fingerprint(text) == stored
    return _hash_text(text.replace("\r\n", "\n").replace("\r", "\n")) == stored


def is_ours(path: str, written) -> bool:
    """Is the file at `path` what she last wrote there? Checked against
    `written` and, when it can say (ingest.Written.fresh), against the state
    as it is on disk NOW: another tutor run may have written the note since
    this one loaded its state, and that is no edit of his either."""
    text = read(path)
    if text is None:
        return False
    known = [written.get(path)]
    fresh = getattr(written, "fresh", None)
    if callable(fresh):
        known.append(fresh(path))
    return any(matches(text, stored) for stored in known)


def copy_path(path: str) -> str:
    stem, ext = os.path.splitext(path)
    return stem + _N["copy_suffix"] + ext


def original_path(copy: str) -> str | None:
    """The note a '<note><copy_suffix>' file stands beside; None if `copy` is no copy."""
    stem, ext = os.path.splitext(copy)
    if not stem.endswith(_N["copy_suffix"]):
        return None
    return stem[:-len(_N["copy_suffix"])] + ext


def _rel(vault: str, path: str) -> str:
    return os.path.relpath(path, vault).replace(os.sep, "/")


def _inside(vault: str, path: str) -> bool:
    v = os.path.normcase(os.path.abspath(vault))
    p = os.path.normcase(os.path.abspath(path))
    return p == v or p.startswith(v + os.sep)


def note_path(module: Module, week: int) -> str:
    return os.path.join(module.week_dir(week), _N["file"].format(module=module.title, week=week))


def index_path(module: Module) -> str:
    return os.path.join(module.folder, _N["index_file"].format(module=module.title))


def _links(vault: str, module: Module, week: int | None) -> str:
    links = []
    if week is not None and os.path.isfile(os.path.join(module.week_dir(week),
                                                        _P["week_note"].format(module=module.title, week=week))):
        links.append(_N["week_link"].format(module=module.title, week=week))
    if os.path.isfile(os.path.join(module.folder, _P["hub_note"].format(module=module.title))):
        links.append(_N["hub_link"].format(module=module.title))
    if week is not None:  # ingest writes the index in the same run, after the notes
        links.append(_N["index_link"].format(module=module.title))
    return _N["link_sep"].join(links)


def render(vault: str, module: Module, week: int, result: dict, sources: list,
           today: dt.date, name: str | None = None, provenance: dict | None = None,
           missing: list | None = None, chunks: int = 0) -> str:
    """The whole note. `sources` are full paths of the files it was read from;
    `missing` the chunk numbers (of `chunks`) the model never answered for."""
    name = name or _N["name"].format(slug=module.slug, week=week)
    ctx = {"module": module.title, "code": module.code, "week": week, "slug": module.slug,
           "today": today.isoformat(), "name": name, "tutor": tutor_name()}
    lines = [line.format(**ctx) for line in _N["front"]]
    links = _links(vault, module, week)
    if links:
        lines.append(_N["links_line"].format(links=links))
    lines += [line.format(**ctx) for line in _N["generated_callout"]]
    if missing:
        lines += [line.format(failed=len(missing), chunks=chunks,
                              list=_N["list_sep"].join(str(n) for n in missing)) for line in _N["incomplete_callout"]]
    lines += [_N["sources_heading"], ""]
    for src in sources:
        base = os.path.basename(src)
        if _inside(vault, src):
            lines.append(_N["source_link"].format(path=_rel(vault, src), name=base))
        else:
            lines.append(_N["source_plain"].format(name=base))
        info = (provenance or {}).get(src, {})
        for key, pages in (("note_warning", info.get("ocr_pages", [])),
                           ("incomplete_warning", info.get("pending_pages", []) + info.get("capped_pages", []))):
            if pages:
                lines += ["", CONFIG["extract"]["ocr"][key].format(
                    name=base, pages=_N["list_sep"].join(str(n) for n in sorted(pages))), ""]
    lines += ["", _N["outcomes_heading"], ""]
    lines += [_N["outcome"].format(text=t) for t in result["outcomes"]] or [_N["empty"]]
    lines += ["", _N["methods_heading"], ""]
    lines += [_N["method"].format(
        name=m["name"],
        equation=_N["method_equation"].format(equation=m["equation"]) if m.get("equation") else "",
        use=_N["method_use"].format(use=m["use"]) if m.get("use") else "") for m in result["methods"]] or [_N["empty"]]
    lines += ["", _N["examples_heading"], ""]
    if result["examples"]:
        for n, ex in enumerate(result["examples"], 1):
            lines.append(_N["example"].format(n=n, problem=ex["problem"]))
            lines += [_N["example_step"].format(n=i, text=s) for i, s in enumerate(ex["steps"], 1)]
            lines.append("")
    else:
        lines += [_N["empty"], ""]
    lines += [_N["check_heading"], ""]
    lines += [_N["check"].format(text=t) for t in result["check"]] or [_N["empty"]]
    lines += ["", _N["topics_heading"], ""]
    lines += [_N["topic"].format(
        name=t["name"],
        prerequisites=_N["topic_prerequisites"].format(list=_N["list_sep"].join(t["prerequisites"]))
        if t.get("prerequisites") else "") for t in result["topics"]] or [_N["empty"]]
    return "\n".join(lines).rstrip("\n") + "\n"


def write(path: str, text: str, written: dict) -> tuple:
    """Write `text` at `path` unless a file there isn't hers. Returns
    (path_written, kept_his). `written` maps path -> fingerprint of what she
    last wrote there and is updated in place."""
    kept = False
    if os.path.exists(path) and not is_ours(path, written):
        copy = copy_path(path)
        # The copy must not share the original's frontmatter name either.
        text = _rename(text)
        if os.path.exists(copy) and not is_ours(copy, written):
            raise FileExistsError(f"{copy} exists and isn't Denisse's either")
        path, kept = copy, True
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    written[path] = fingerprint(text)
    return path, kept


def _rename(text: str, back: bool = False) -> str:
    """'name: x' in the frontmatter -> 'name: x<copy_name_suffix>'; `back`
    takes the suffix off again (a copy folded back into its note)."""
    head, sep, rest = text.partition("\n---")
    if not sep:
        return text
    lines = head.splitlines()
    suffix = _N["copy_name_suffix"]
    for i, line in enumerate(lines):
        if line.startswith("name:"):
            line = line.rstrip()
            if not back:
                lines[i] = line + suffix
            elif line.endswith(suffix):
                lines[i] = line[:-len(suffix)]
            break
    return "\n".join(lines) + sep + rest


def unrename(text: str) -> str:
    """A copy's text under its note's own name."""
    return _rename(text, back=True)


def render_index(vault: str, module: Module, lectures: dict, topic_map: dict, today: dt.date,
                 extra_links: list | None = None) -> str:
    """The module's tutor index: a link per tutor note and the topic map.
    `lectures` is state.lectures[slug]: week -> {note, copy, ...};
    `extra_links` (the tutor's own notes) go beside the module hub link."""
    ctx = {"module": module.title, "code": module.code, "slug": module.slug, "today": today.isoformat(),
           "name": _N["index_name"].format(slug=module.slug), "tutor": tutor_name()}
    hub = _N["hub_link"].format(module=module.title) if os.path.isfile(
        os.path.join(module.folder, _P["hub_note"].format(module=module.title))) else ""
    hub = _N["link_sep"].join([x for x in [hub] + list(extra_links or []) if x])
    lines = [line.format(hub_link=hub, **ctx) for line in _N["index_front"]]
    weeks = sorted(int(w) for w, rec in lectures.items() if rec.get("note"))
    for w in weeks:
        rec = lectures[str(w)]
        copy = ""
        if rec.get("copy"):
            stem = os.path.splitext(os.path.basename(rec["copy"]))[0]
            copy = _N["index_week_copy"].format(copy=stem, tutor=tutor_name())
        lines.append(_N["index_week"].format(module=module.title, week=w, copy=copy))
    if not weeks:
        lines.append(_N["index_none"])
    lines += _N["index_topics_heading"]
    for t in topic_map.get("topics", []):
        lines.append(_N["index_topic"].format(
            name=t["name"], weeks=_N["list_sep"].join(str(w) for w in t["lectures"]),
            prerequisites=_N["index_topic_prerequisites"].format(list=_N["list_sep"].join(t["prerequisites"]))
            if t.get("prerequisites") else "",
            coursework=_N["index_topic_coursework"].format(list=_N["list_sep"].join(t["coursework"]))
            if t.get("coursework") else ""))
    if not topic_map.get("topics"):
        lines.append(_N["empty"])
    return "\n".join(lines).rstrip("\n") + "\n"
