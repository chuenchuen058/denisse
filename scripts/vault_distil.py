"""Distil the day's Calendar logs into short, sourced updates in the Atlas notes they are about.

Chuen, 3 Dec 2026: the vault grows, but only in Calendar/ (chats, sessions, hand-offs); Atlas/,
the real knowledge, barely changes. This nightly step reads the logs created or changed since its
last successful run, asks the local model which existing Atlas note each concrete fact is about,
checks every fact against its log, and appends one dated line per fact under a section of that
note, ending with a link to the log:

    - 2026-12-02: public demo case 240 rebuilt READY ([[2026-12-02 claude hub]])

What it never does: create a note (a subject with no note is reported as a suggested new note),
rewrite or delete text, write to a note whose `protection:` is locked or missing, write outside
the target roots, or keep a fact whose quote, numbers or words are not in its log. Every folder,
limit, wording, model and section name is in vault_distil.json beside this file (AGENTS.md Rule 0).

    python scripts/vault_distil.py --dry-run          # print the planned lines, write nothing
    python scripts/vault_distil.py                    # write, report to the handoff, no commit
    python scripts/vault_distil.py --commit           # ... and commit the changed notes

nightly.py runs it (written and committed) after the related links. run() never touches the
state file on a dry run or when a model call failed, so a bad night is simply read again.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
for _p in (str(HERE), str(REPO), str(REPO / "orchestra")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import link_related_logs as lr  # noqa: E402  phrase matching and the Related block, shared

CFG_PATH = HERE / "vault_distil.json"
CFG = json.loads(CFG_PATH.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ note text

def split_fm(text: str) -> tuple[str, str]:
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    return (m.group(1), text[m.end():]) if m else ("", text)


def fm_value(fm: str, key: str) -> str | None:
    m = re.search(rf"^{re.escape(key)}:\s*(.*?)\s*$", fm, re.M)
    return m.group(1).strip().strip("'\"") if m else None


def protection(text: str, cfg: dict = CFG) -> str:
    fm, _ = split_fm(text)
    return (fm_value(fm, cfg["protection_key"]) or cfg["protection_missing"]).lower()


def writable(text: str, cfg: dict = CFG) -> bool:
    return protection(text, cfg) in cfg["writable"]


def under(rel: str, roots) -> bool:
    return any(rel == r or rel.startswith(r.rstrip("/") + "/") for r in roots)


def norm(s: str) -> str:
    return re.sub(r"[\s*_`>]+", " ", s).strip().lower()


def read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None


def all_notes(vault: Path) -> list[str]:
    out = []
    for p in vault.rglob("*.md"):
        r = p.relative_to(vault).as_posix()
        if not r.split("/")[0].startswith("."):  # never .obsidian/, .git/, .trash/
            out.append(r)
    return out


# ------------------------------------------------------------------ logs

def is_log(rel: str, cfg: dict = CFG) -> bool:
    return under(rel, cfg["log_roots"]) or any(fnmatch.fnmatch(rel, g) for g in cfg["log_globs"])


def log_text(raw: str) -> str:
    """The log as read: its auto Related block removed, so a re-linked log is not 'changed'."""
    return lr.strip_block(raw)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def log_date(rel: str, text: str, mtime: float, cfg: dict = CFG) -> str:
    m = re.search(cfg["date_regex"], rel.rsplit("/", 1)[-1])
    if not m:
        m = re.search(cfg["date_regex"], split_fm(text)[0])
    return m.group(1) if m else dt.datetime.fromtimestamp(mtime).strftime(cfg["date_format"])


def select_logs(vault: Path, notes: list[str], state: dict, now: dt.datetime, cfg: dict = CFG,
                baseline: dict | None = None) -> list[dict]:
    """Logs to read tonight, oldest first: changed since the window start, or left over last time,
    and not already read in this exact form.

    First run (no state): other nightly passes rewrite many logs' Related blocks, so a log's
    mtime says little; only logs whose own date is within first_run_days are read, and every
    other log's current hash goes into `baseline`, so from then on only new text counts."""
    first = not state.get("last_success")
    if first:
        since = now - dt.timedelta(days=cfg["first_run_days"])
    else:
        since = dt.datetime.fromisoformat(state["last_success"])
    since = max(since, now - dt.timedelta(days=cfg["max_window_days"]))
    pending = set(state.get("pending", []))
    seen = state.get("read", {})
    out = []
    for r in notes:
        if not is_log(r, cfg):
            continue
        p = vault / r
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if dt.datetime.fromtimestamp(mtime) < since and r not in pending:
            continue
        raw = read(p)
        if raw is None:
            continue
        text = log_text(raw)
        h = digest(text)
        if seen.get(r) == h:
            continue
        when = log_date(r, text, mtime, cfg)
        if first and when < since.strftime(cfg["date_format"]):
            if baseline is not None:
                baseline[r] = h
            continue
        out.append({"rel": r, "text": text, "hash": h, "mtime": mtime, "date": when})
    return sorted(out, key=lambda x: (x["mtime"], x["rel"]))


# ------------------------------------------------------------------ targets

def targets(vault: Path, notes: list[str], texts: dict, cfg: dict = CFG) -> dict:
    """{rel: set of names} for every existing note the updates may go into."""
    code_re = re.compile(cfg["code_prefix_regex"])
    skip_stem = re.compile(cfg["skip_target_stem_regex"])
    out = {}
    for r in notes:
        if not under(r, cfg["target_roots"]) or under(r, cfg["skip_target_roots"]) or is_log(r, cfg):
            continue
        if any(fnmatch.fnmatch(r, g) for g in cfg["skip_target_globs"]):
            continue
        stem = r.rsplit("/", 1)[-1][:-3]
        if skip_stem.match(stem):
            continue
        text = texts.get(r)
        if text is None:
            text = texts[r] = read(vault / r) or ""
        out[r] = {stem, *lr.fm_list(split_fm(text)[0], "aliases")}
    # A folder's name (a module, a project) points at that folder's main note.
    by_dir: dict = {}
    for r in out:
        if "/" in r:
            by_dir.setdefault(r.rsplit("/", 1)[0], []).append(r)
    for d, members in by_dir.items():
        folder = d.rsplit("/", 1)[-1]
        name = code_re.sub("", folder).lower()

        def rank(r):
            stem = r.rsplit("/", 1)[-1][:-3].lower()
            if stem in (folder.lower(), name):
                return (0, 0)
            for i, suf in enumerate(cfg["folder_note_suffixes"]):
                if stem == f"{name} {suf}":
                    return (1, i)
            return (9, 0)
        best = min(members, key=rank)
        if rank(best)[0] < 9:
            out[best] |= {folder, code_re.sub("", folder)}
    return {r: {n.strip() for n in names if len(n.strip()) >= cfg["min_phrase_len"]}
            for r, names in out.items()}


def candidates(batch: list[dict], tgts: dict, cfg: dict = CFG) -> list[str]:
    """Targets named in the batch's logs, most mentioned first, capped."""
    body = "\n".join(split_fm(x["text"])[1] for x in batch)
    score = Counter()
    for r, names in tgts.items():
        n = sum(len(lr.phrase_re(p).findall(body)) for p in names)
        if n:
            score[r] = n
    return [r for r, _ in score.most_common(cfg["max_candidates"])]


def batches(logs: list[dict], cfg: dict = CFG) -> list[list[dict]]:
    out, cur, size = [], [], 0
    for x in logs:
        x["cut"] = split_fm(x["text"])[1][:cfg["max_log_chars"]]
        if cur and size + len(x["cut"]) > cfg["batch_chars"]:
            out.append(cur)
            cur, size = [], 0
        cur.append(x)
        size += len(x["cut"])
    if cur:
        out.append(cur)
    return out


# ------------------------------------------------------------------ the model

def prompt(batch: list[dict], cands: list[str], tgts: dict, cfg: dict = CFG) -> tuple[str, str]:
    try:
        import settings
        user = settings.user_name() or cfg["user_default"]
    except Exception:  # noqa: BLE001 -- a name is a nicety, never a reason to fail
        user = cfg["user_default"]
    notes = "\n".join(cfg["note_entry"].format(id=f"N{i + 1}", names="; ".join(sorted(tgts[r])))
                      for i, r in enumerate(cands)) or "-"
    logs = "\n\n".join(cfg["log_entry"].format(id=f"L{i + 1}", name=x["rel"].rsplit("/", 1)[-1][:-3],
                                               date=x["date"], text=x["cut"])
                       for i, x in enumerate(batch))
    return (cfg["system"].format(user=user),
            cfg["prompt"].format(max_chars=cfg["max_line_chars"], max_facts=cfg["max_facts_per_log"],
                               notes=notes, logs=logs))


def local_ask(system: str, user: str, cfg: dict = CFG) -> str:
    import local_llm
    import model_config
    r = local_llm.chat(job=cfg["job"], model=cfg["model"] or model_config.model("chat"),
                       messages=[{"role": "system", "content": system},
                                 {"role": "user", "content": user}],
                       format="json", options=dict(cfg["options"]))
    return r["message"]["content"]


def fallback_allowed(cfg: dict = CFG, now: dt.datetime | None = None) -> str | None:
    """None when the Claude fallback may run now, else why not. Any doubt is a no."""
    fb = cfg["claude_fallback"]
    if not fb.get("on"):
        return "off in config"
    try:
        import allowance
        ocfg = json.loads((REPO / "orchestra" / "config.json").read_text(encoding="utf-8"))
        data = allowance.load(REPO / ".review" / ocfg["allowance_file"])
        return allowance.hold(ocfg, data, fb["lane"], now or dt.datetime.now(), weight=fb["weight"])
    except Exception as exc:  # noqa: BLE001
        return f"allowance unreadable ({type(exc).__name__})"


def claude_ask(system: str, user: str, cfg: dict = CFG) -> str | None:
    import delegate
    ok, text, _engine, _fails = delegate.run(system + "\n\n" + user, engines=cfg["claude_fallback"]["engines"])
    return text if ok else None


def _objects(text: str) -> list[dict]:
    """Every complete, valid {...} object one level inside text (strings respected)."""
    out, depth, start, quoted, esc = [], 0, None, False, False
    for k, ch in enumerate(text):
        if quoted:
            esc, quoted = (False, quoted) if esc else (ch == "\\", ch != '"')
            continue
        if ch == '"':
            quoted = True
        elif ch == "{":
            depth += 1
            if depth == 1:
                start = k
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                with contextlib.suppress(ValueError):
                    obj = json.loads(text[start:k + 1])
                    if isinstance(obj, dict):
                        out.append(obj)
    return out


def parse(reply: str | None) -> dict | None:
    """The model's {"facts": [...], "new_subjects": [...]}. A reply cut off by the token cap, or
    with one malformed fact, keeps every fact object that is complete and valid on its own."""
    if not reply:
        return None
    i, j = reply.find("{"), reply.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        data = json.loads(reply[i:j + 1])
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("facts", []), list):
        data.setdefault("facts", [])
        return data
    k = reply.find("[", i)
    facts = _objects(reply[k + 1:]) if k >= 0 else []
    return {"facts": facts, "new_subjects": []} if facts else None


# ------------------------------------------------------------------ support

def supported(text: str, quote: str, source: str, cfg: dict = CFG) -> bool:
    """The no-invent check: the quote is in the log, every number in the line is in the log,
    and most of the line's words are in the log."""
    s = cfg["support"]
    src = norm(source)
    q = norm(quote or "")
    if len(q) < s["min_quote_chars"] or q not in src:
        return False
    for n in re.findall(s["number_regex"], text):
        if n not in src:
            return False
    words = [w.lower() for w in re.findall(s["word_regex"], text)]
    if not words:
        return False
    have = set(w.lower() for w in re.findall(s["word_regex"], source))
    return sum(w in have for w in words) / len(words) >= s["min_word_share"]


# ------------------------------------------------------------------ writing

def link_name(rel: str, stems: Counter) -> str:
    stem = rel.rsplit("/", 1)[-1][:-3]
    return stem if stems[stem] == 1 else rel[:-3]


def add_lines(text: str, lines: list[str], today: str, cfg: dict = CFG) -> str:
    """text with each new line added at the end of `section` (made at the end if missing). Only
    adds: a line already present is skipped, and nothing else changes except `updated:` for a
    protection in bump_updated. Unwritable text comes back unchanged."""
    if not writable(text, cfg):
        return text
    new = [l for l in lines if l not in text]
    if not new:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    head = cfg["section"]
    level = len(head) - len(head.lstrip("#"))
    lines_all = text.split(nl)
    try:
        start = next(i for i, l in enumerate(lines_all) if l.strip() == head)
    except StopIteration:
        out = text.rstrip("\r\n") + nl + nl + head + nl + nl.join(new) + nl
    else:
        end = len(lines_all)
        for i in range(start + 1, len(lines_all)):
            m = re.match(r"^(#{1,6})\s", lines_all[i])
            if m and len(m.group(1)) <= level:
                end = i
                break
        at = end
        while at > start + 1 and not lines_all[at - 1].strip():
            at -= 1
        out = nl.join(lines_all[:at] + new + lines_all[at:])
        if end == len(lines_all) and not out.endswith(nl):
            out += nl
    if protection(text, cfg) in cfg["bump_updated"]:
        fm, _ = split_fm(out)
        if fm and fm_value(fm, cfg["updated_key"]) is not None:
            new_fm = re.sub(rf"^({re.escape(cfg['updated_key'])}:).*$", rf"\g<1> {today}", fm, count=1, flags=re.M)
            out = out.replace(fm, new_fm, 1)
    return out


def add_handoff(text: str, line: str, cfg: dict = CFG) -> str:
    if not text or not writable(text, cfg) or line in text:
        return text
    saved = dict(cfg, section=cfg["handoff_section"], bump_updated=[])
    return add_lines(text, [line], "", saved)


# ------------------------------------------------------------------ the run

def state_path(cfg: dict = CFG) -> Path:
    return REPO / cfg["state_file"]


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _model_answer(batch, cands, tgts, ask, fallback, cfg, now, res):
    """One batch -> parsed reply, or None. A model call that raises sets res["failed"]."""
    system, user = prompt(batch, cands, tgts, cfg)
    try:
        data = parse(ask(system, user))
    except Exception as exc:  # noqa: BLE001 -- the server, the lease, a timeout
        res["failed"] = f"{type(exc).__name__}: {exc}"
        return None
    if data is None and fallback is not False:
        why = fallback_allowed(cfg, now)
        if why is None and res["fallback_calls"] < cfg["claude_fallback"]["max_calls"]:
            res["fallback_calls"] += 1
            try:
                data = parse((fallback or (lambda s, u: claude_ask(s, u, cfg)))(system, user))
            except Exception:  # noqa: BLE001
                data = None
    return data


def _collect_subjects(data, names_lower, suggested):
    """New subject names the model proposed that no note has and we haven't already listed."""
    for subj in data.get("new_subjects") or []:
        if isinstance(subj, str) and subj.strip() and subj.strip().lower() not in names_lower \
                and subj.strip().lower() not in {s.lower() for s in suggested}:
            suggested.append(subj.strip())


def _plan_fact(f, batch, cands, stems, texts, per_target, res, cfg):
    """Check one fact from the model; append it to res["planned"] or count why not."""
    if not isinstance(f, dict):
        return
    li, ni = str(f.get("log", "")), str(f.get("note", ""))
    try:
        src = batch[int(li.lstrip("Ll")) - 1]
        tgt = cands[int(ni.lstrip("Nn")) - 1]
    except (ValueError, IndexError):
        res["unsupported"] += 1
        return
    if f.get("sensitive") is True:
        res["sensitive"] += 1
        return
    text = re.sub(r"\s+", " ", str(f.get("text", ""))).strip().rstrip(".")
    if (not text or len(text) > cfg["max_line_chars"]
            or not supported(text, str(f.get("quote", "")), src["text"], cfg)):
        res["unsupported"] += 1
        return
    source = link_name(src["rel"], stems)
    if set(cfg["unlinkable_chars"]) & set(source):
        res["unsupported"] += 1
        return
    ttext = texts.get(tgt) or ""
    if not writable(ttext, cfg):
        res["locked"][tgt] += 1
        return
    if per_target[tgt] >= cfg["max_updates_per_target"]:
        return
    line = cfg["line"].format(date=src["date"], text=text, source=source)
    if line in ttext or any(p["line"] == line for p in res["planned"]):
        return
    per_target[tgt] += 1
    res["planned"].append({"target": tgt, "line": line, "source": src["rel"]})


def _plan_batches(todo, tgts, texts, stems, ask, fallback, cfg, now, started, res):
    """Ask the model about each batch and plan its facts. Returns (logs read, suggested subjects)."""
    names_lower = {n.lower() for ns in tgts.values() for n in ns}
    read_ok, suggested = [], []
    per_target = Counter()
    calls = 0
    for batch in batches(todo, cfg):
        if calls >= cfg["max_calls_per_night"] or time.monotonic() - started > cfg["max_minutes"] * 60:
            res["left"] += [x["rel"] for x in batch]
            continue
        cands = candidates(batch, tgts, cfg)
        calls += 1
        data = _model_answer(batch, cands, tgts, ask, fallback, cfg, now, res)
        if res["failed"]:
            res["left"] += [x["rel"] for x in batch]
            break
        if data is None:  # no usable answer: these logs are read again next night
            res["left"] += [x["rel"] for x in batch]
            continue
        res["logs"] += len(batch)
        read_ok += batch
        _collect_subjects(data, names_lower, suggested)
        for f in data["facts"]:
            _plan_fact(f, batch, cands, stems, texts, per_target, res, cfg)
    return read_ok, suggested


def _report_line(res, now, cfg, written, notes, suggested):
    return cfg["handoff_line"].format(
        time=now.strftime(cfg["time_format"]), logs=res["logs"], written=written,
        notes=notes, locked=sum(res["locked"].values()), sensitive=res["sensitive"],
        unsupported=res["unsupported"],
        suggested=", ".join(suggested[:cfg["max_suggested_in_report"]]) or "none")


def _write_vault(vault, by_target, read_ok, suggested, res, now, today, lock, commit, say, cfg):
    """Apply the plan under the vault lock: notes, the handoff line, optionally a commit.
    Returns the handoff's new digest if it was one of the logs read, else None."""
    import vaultlock
    guard = lock if lock is not None else vaultlock.VaultLock()
    handoff_hash = None
    handoff = cfg["handoff"].format(date=today)
    with guard:
        for tgt, lines in by_target.items():
            before = (vault / tgt).read_bytes().decode("utf-8-sig") if (vault / tgt).exists() else ""
            if vaultlock.replace_if_unchanged(vault / tgt, lambda old, l=lines: add_lines(old, l, today, cfg)):
                after = (vault / tgt).read_bytes().decode("utf-8-sig")
                res["written"] += sum(1 for l in lines if l in after and l not in before)
                res["changed"].append(tgt)
        report = _report_line(res, now, cfg, res["written"], len(res["changed"]), suggested)
        res["report"] = report
        hpath = vault / handoff
        wrote_handoff = hpath.exists() and vaultlock.replace_if_unchanged(
            hpath, lambda old: add_handoff(old, report, cfg))
        if wrote_handoff and handoff in {x["rel"] for x in read_ok}:
            # The handoff is a log too: what was read plus our own report line is not news.
            handoff_hash = digest(log_text(read(hpath) or ""))
        if commit and (res["changed"] or wrote_handoff):
            from vault_git import BackupError, commit_owned_many
            paths = res["changed"] + ([handoff] if wrote_handoff else [])
            try:
                sha = commit_owned_many(str(vault), paths, cfg["commit_message"].format(
                    updates=res["written"], notes=len(res["changed"])))
                res["commit"] = sha[:7] if sha else "none"
            except BackupError as exc:
                say(f"  commit failed: {exc}")
                res["commit"] = "failed"
    return handoff_hash


def _save_state(sfile, state, baseline, read_ok, handoff_hash, handoff, res, now):
    seen = dict(state.get("read", {}), **baseline)
    seen.update({x["rel"]: x["hash"] for x in read_ok})
    if handoff_hash:
        seen[handoff] = handoff_hash
    new_state = {"last_success": now.isoformat(timespec="seconds"), "read": seen,
                 "pending": sorted(set(res["left"]))}
    sfile.parent.mkdir(parents=True, exist_ok=True)
    tmp = sfile.with_suffix(sfile.suffix + ".tmp")
    tmp.write_text(json.dumps(new_state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, sfile)


def run(vault, *, apply: bool = True, commit: bool = False, ask=None, fallback=None,
        now: dt.datetime | None = None, state_file: Path | None = None, lock=None,
        cfg: dict = CFG, say=print) -> dict:
    """Read, route, check and (with apply) write. Returns the counts and every planned line.
    ask(system, user) -> reply text is the local model; fallback likewise (Claude), used only
    when the config and the allowance allow it. A model call that raises marks the run failed:
    nothing more is asked and the state file is left as it was."""
    vault = Path(vault)
    now = now or dt.datetime.now()
    today = now.strftime(cfg["date_format"])
    sfile = Path(state_file) if state_file else state_path(cfg)
    state = load_state(sfile)
    ask = ask or (lambda s, u: local_ask(s, u, cfg))
    started = time.monotonic()

    notes = all_notes(vault)
    stems = Counter(r.rsplit("/", 1)[-1][:-3] for r in notes)
    texts: dict = {}
    tgts = targets(vault, notes, texts, cfg)
    baseline: dict = {}
    logs = select_logs(vault, notes, state, now, cfg, baseline)
    res = {"logs": 0, "planned": [], "written": 0, "changed": [], "locked": Counter(),
           "sensitive": 0, "unsupported": 0, "suggested": [], "failed": None, "left": [],
           "commit": "none", "fallback_calls": 0}
    todo = logs[:cfg["max_logs_per_night"]]
    res["left"] = [x["rel"] for x in logs[cfg["max_logs_per_night"]:]]
    read_ok, suggested = _plan_batches(todo, tgts, texts, stems, ask, fallback, cfg, now, started, res)
    res["suggested"] = suggested

    by_target: dict = {}
    for p in res["planned"]:
        by_target.setdefault(p["target"], []).append(p["line"])
    res["report"] = _report_line(res, now, cfg, len(res["planned"]), len(by_target), suggested)
    if not apply:
        return res

    handoff_hash = _write_vault(vault, by_target, read_ok, suggested, res, now, today, lock,
                                commit, say, cfg)
    if res["failed"] is None:
        _save_state(sfile, state, baseline, read_ok, handoff_hash, cfg["handoff"].format(date=today),
                    res, now)
    return res


def nightly_step(vault, say, *, apply: bool = True, commit: bool = True) -> dict:
    """nightly.py's stage: never raises, so a failure here doesn't stop the rest of the night."""
    say("== distil ==")
    try:
        res = run(vault, apply=apply, commit=commit, say=say)
    except Exception as exc:  # noqa: BLE001 -- logged, never fatal
        say(f"  distil failed: {type(exc).__name__}: {exc}")
        return {"logs": 0, "written": 0, "changed": [], "commit": "failed", "failed": str(exc)}
    say("  " + res["report"].lstrip("- "))
    if not apply:
        for p in res["planned"]:
            say(f"  would add to {p['target']}: {p['line']}")
    for tgt, n in sorted(res["locked"].items()):
        say(f"  not written (protection): {tgt} ({n})")
    if res["failed"]:
        say(f"  model failed, state not advanced: {res['failed']}")
    if res["left"]:
        say(f"  {len(res['left'])} log(s) left for the next night")
    if res["commit"] != "none":
        say(f"  commit {res['commit']}")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--vault", help="vault folder (default: settings.vault())")
    ap.add_argument("--dry-run", action="store_true", help="print the planned lines, write nothing")
    ap.add_argument("--commit", action="store_true", help="commit the changed notes in the vault repo")
    a = ap.parse_args(argv)
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if a.vault:
        vault = a.vault
    else:
        import settings
        vault = settings.vault()
    res = nightly_step(vault, print, apply=not a.dry_run, commit=a.commit and not a.dry_run)
    return 1 if res.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
