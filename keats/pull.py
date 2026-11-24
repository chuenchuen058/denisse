"""File a pull, checkpoint explicit paths, and report every completed attempt."""
from contextlib import contextmanager
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from . import conf
from .browser import session
from .scan import discover, eligible


@contextmanager
def exclusive(profile, config):
    """OS lock released on process exit; a crash does not leave a stale lock."""
    profile.mkdir(parents=True, exist_ok=True)
    with (profile / config["paths"]["lock"]).open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def clean(name, config):
    c = config["naming"]
    for rule in c["clean"]:
        name = re.sub(rule["pattern"], rule["replacement"], name)
    name = name.strip(c["trim"])
    if re.search(c["reserved"], name):
        name = c["reserved_prefix"] + name
    if not name:
        raise ValueError("Empty cleaned filename")
    return name


def title(folder, config):
    for pattern in config["naming"]["title_remove"]:
        folder = re.sub(pattern, "", folder)
    return clean(folder, config)


def destination_name(resource, config):
    c = config["naming"]
    original = Path(resource.original)
    if original.suffix.lower() not in c["preserve_extensions"]:
        for rule in c["rules"]:
            if re.search(rule["pattern"], resource.label + " " + original.stem):
                return clean(rule["stem"] + original.suffix, config)
    return clean(resource.original, config)


def unique(path, reserved, config):
    candidate, n = path, config["naming"]["collision_start"]
    while candidate.exists() or candidate in reserved:
        candidate = path.with_name(config["naming"]["collision"].format(
            stem=path.stem, suffix=path.suffix, number=n))
        n += 1
    reserved.add(candidate)
    return candidate


def atomic_json(path, data):
    # The temporary file is beside the target so os.replace stays on one filesystem.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def record(vault, config, now, count, dry, seconds, error, touched):
    from atrium import handoff
    from scripts.vault_git import commit_owned
    suffix = config["output"]["dry_suffix"] if dry else ""
    line = config["output"]["handoff"].format(count=count, dry=suffix, seconds=seconds,
                                             status=str(error) if error else "complete")
    note = handoff.path(now.date().isoformat(), vault=vault)
    conf.inside(vault, note.relative_to(vault), config)
    if not handoff.remember(config["output"]["handoff_agent"], [line], vault=vault, now=now):
        raise RuntimeError("Handoff was not written")
    touched.append(note)
    files = sorted({p.relative_to(vault).as_posix() for p in touched})
    return commit_owned(vault, files, config["output"]["commit"].format(
        count=count, date=now.date().isoformat()))


def notify(count, config):
    c = config["schedule"]
    script = Path(__file__).resolve().parents[1] / c["toast_script"]
    subprocess.run([c["powershell"], "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                    "-Title", config["output"]["toast_title"],
                    "-Message", config["output"]["toast"].format(count=count)],
                   check=True, capture_output=True, timeout=c["toast_timeout_s"],
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def start_ingest(vault, profile, modules, config):
    command = [part.format(python=sys.executable, vault=str(vault), modules=json.dumps(modules))
               for part in config["ingest"]["worker_command"]]
    with (profile / config["ingest"]["log"]).open("a", encoding="utf-8") as log:
        subprocess.Popen(command,
                         cwd=Path(__file__).resolve().parents[1], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Budget:
    """The browser, under the pull's total time budget (browser.budget_s): checked before every
    request, and handed to the browser so no single request waits past it (Chrome._ms)."""

    def __init__(self, inner, config, clock, started):
        self.inner, self.config, self.clock, self.started = inner, config, clock, started
        self.budget = float(config["browser"]["budget_s"])
        self.end = started + self.budget
        try:
            inner.deadline, inner.clock = self.end, clock
        except AttributeError:
            pass

    def check(self):
        if self.clock() >= self.end:
            raise TimeoutError(self.config["output"]["budget"].format(
                seconds=self.clock() - self.started, budget=int(self.budget)))

    def fetch(self, url):
        self.check()
        return self.inner.fetch(url)

    def download(self, url, destination):
        self.check()
        return self.inner.download(url, destination)


class RunLog:
    """This run, line by line, in the profile folder (paths.log, rewritten each run, so the Atrium
    page's tail is the latest pull), and its state (paths.state: running, done, failed or login,
    with the pid). Opened only under the pull lock: a refused second pull cannot wipe it. A line
    that cannot be written never fails the pull."""

    def __init__(self, profile, config, say=None):
        self.config, self.say = config, say
        self.state_path = profile / config["paths"]["state"]
        self.handle = (profile / config["paths"]["log"]).open("w", encoding="utf-8", newline="\n")

    def line(self, event, **fields):
        o = self.config["output"]
        try:
            text = o["log"][event].format(**fields)
            self.handle.write(f"{dt.datetime.now().strftime(o['log_time'])} {text}\n")
            self.handle.flush()
        except (OSError, KeyError, ValueError, IndexError):
            pass

    def state(self, **fields):
        try:
            atomic_json(self.state_path, fields)
        except OSError:
            pass

    def close(self):
        try:
            self.handle.close()
        except OSError:
            pass


def load_cache(profile, config):
    try:
        data = json.loads((profile / config["paths"]["resolved"]).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(profile, config, cache):
    try:
        atomic_json(profile / config["paths"]["resolved"], cache)
    except OSError:
        pass


def check_magic(payload, resource, config):
    """A file whose type has known first bytes (checks.magic, e.g. %PDF) must start with them:
    a login or error page saved under a .pdf name is not filed."""
    suffix = Path(resource.original).suffix.lower()
    want = ((config.get("checks") or {}).get("magic") or {}).get(suffix)
    if not want:
        return
    want = want.encode("latin-1")
    with payload.open("rb") as handle:
        start = handle.read(max(len(want), 16))
    if not start.startswith(want):
        raise ValueError(config["output"]["not_magic"].format(
            suffix=suffix, start=start[:16].decode("latin-1"), original=resource.original))


def atomic_text(path, text):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                     delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(text)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def front_matter(text):
    """The top-level key: value lines of a note's front matter (values as written)."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    out = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key.strip() and not key[:1].isspace() and not key.startswith("-"):
            out[key.strip()] = value.strip()
    return out


def find_note(week_dir, module, number, config):
    """(path, exists): the week folder's note, by its configured name or else the one .md whose
    name matches note.note_match. Not there: the configured name, to create."""
    named = week_dir / config["paths"]["note"].format(module=module, week=number)
    if named.is_file():
        return named, True
    pattern = config["note"].get("note_match")
    if pattern and week_dir.is_dir():
        hits = [p for p in week_dir.glob("*.md") if re.search(pattern.format(week=number), p.name)]
        if len(hits) == 1:
            return hits[0], True
    return named, False


def latest_note(module_dir, module, number, config):
    """The module's highest-numbered other week note, or None."""
    shape = re.escape(config["paths"]["week"]).replace(re.escape("{week}"), r"(\d+)")
    weeks = []
    try:
        for child in module_dir.iterdir():
            match = re.fullmatch(shape, child.name)
            if child.is_dir() and match and int(match.group(1)) != number:
                weeks.append((int(match.group(1)), child))
    except OSError:
        return None
    for n, folder in sorted(weeks, reverse=True):
        path, exists = find_note(folder, module, n, config)
        if exists:
            return path
    return None


def new_note(note, module_dir, module, number, keats_number, links, now, config):
    """A week note from the template; front matter keys in note.inherit come from the module's
    latest week note; a KEATS number that is not the vault's is said in a callout."""
    inherited = ""
    previous = latest_note(module_dir, module, number, config)
    if previous is not None:
        try:
            fm = front_matter(previous.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError):
            fm = {}
        inherited = "".join(f"{key}: {fm[key]}\n" for key in config["note"].get("inherit", []) if fm.get(key))
    callouts = ""
    if keats_number and keats_number != number and config["note"].get("offset_callout"):
        callouts = config["note"]["offset_callout"].format(keats=keats_number, week=number) + "\n"
    text = config["note"]["template"].format(
        name_yaml=json.dumps(note.stem, ensure_ascii=False), module=module, week=number,
        previous=number - 1, next=number + 1, date=now.date().isoformat(), links="\n".join(links),
        inherited=inherited, callouts=callouts)
    with note.open("x", encoding="utf-8", newline="\n") as output:
        output.write(text)


def add_links(note, entries, config):
    """Add the links whose path the note does not mention yet: after the last list line under
    note.files_heading, or in a new such section at the end. Nothing in the note is replaced.
    Returns how many were added."""
    raw = note.read_text(encoding="utf-8-sig")
    new = [link for path, link in entries if path not in raw]
    if not new:
        return 0
    newline = "\r\n" if "\r\n" in raw else "\n"
    rows = raw.replace("\r\n", "\n").split("\n")
    heading = config["note"]["files_heading"]
    at = next((i for i, row in enumerate(rows) if row.strip() == heading), None)
    if at is None:
        body = "\n".join(rows).rstrip("\n") + "\n\n" + heading + "\n\n" + "\n".join(new) + "\n"
    else:
        end = at + 1
        while end < len(rows) and not rows[end].startswith("#"):
            end += 1
        items = [i for i in range(at + 1, end) if rows[i].lstrip().startswith(("- ", "* "))]
        if items:
            rows[items[-1] + 1:items[-1] + 1] = new
        else:
            rows[at + 1:at + 1] = ["", *new]
        body = "\n".join(rows)
    if note.read_text(encoding="utf-8-sig") != raw:  # edited meanwhile: that edit stands
        raise RuntimeError("Week note changed while links were being added: " + note.name)
    atomic_text(note, body.replace("\n", newline))
    return len(new)


def contract(vault, config):
    """scripts/vault_contract.py on this vault: {"errors": n or None, "text": for the log}."""
    c = config.get("contract") or {}
    if not c.get("on"):
        return None
    o = config["output"]
    command = [part.format(python=sys.executable) for part in c["command"]]
    env = dict(os.environ, DENISSE_VAULT=str(vault), PYTHONIOENCODING="utf-8")
    try:
        result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=env,
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                stdin=subprocess.DEVNULL, timeout=c["timeout_s"],
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"errors": None, "text": o["contract_failed"].format(why=exc)}
    match = re.search(c["count_pattern"], result.stdout or "")
    if not match:
        return {"errors": None, "text": o["contract_failed"].format(why=f"exit {result.returncode}")}
    errors = int(match.group(1))
    return {"errors": errors, "text": o["contract"].format(errors=errors)}


def run(config, vault, *, dry=False, ingest=False, unattended=False, week=None,
        browser_factory=session, recorder=record, notifier=notify, ingester=start_ingest,
        checker=contract, say=print, clock=time.monotonic):
    """One pull. Never waits for a person: no window, no picker; an expired session fails at once
    with the login message. dry: resolve and report only; nothing in the vault is written. week:
    only files for that vault week (and last_sync stays where it was)."""
    started, now = clock(), dt.datetime.now()
    vault, profile = Path(vault).resolve(), conf.profile(config)
    manifest_path = conf.inside(vault, config["paths"]["manifest"], config)
    o = config["output"]
    added, planned, touched, reserved, weeks = [], [], [], set(), {}
    failure, checked = None, None
    with exclusive(profile, config):
        log = RunLog(profile, config)
        log.state(state="running", pid=os.getpid(), started=now.isoformat(timespec="seconds"),
                  dry=dry, week=week)
        log.line("start", dry=o["dry_suffix"] if dry else "",
                 week=o["week_suffix"].format(week=week) if week is not None else "")
        try:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                if (not isinstance(manifest.get("courses"), dict) or not manifest["courses"]
                        or not isinstance(manifest.get("captured"), list)
                        or not all(isinstance(n, str) for n in manifest["captured"])):
                    raise ValueError("Manifest needs courses mapping and captured filename list")
                captured = set(manifest["captured"])
                cache = load_cache(profile, config)
                try:
                    with browser_factory(config, unattended=unattended, say=say) as raw:
                        browser = Budget(raw, config, clock, started)
                        # Discover all courses before writing, so parser/login errors cannot
                        # make a partially scanned run appear complete.
                        resources = list(discover(browser, manifest, config, cache=cache, log=log.line))
                        for resource in resources:
                            if resource.original in captured or not eligible(resource, config):
                                continue
                            if week is not None and resource.week != week:
                                continue
                            folder = conf.inside(vault, manifest_path.parent.relative_to(vault) / resource.module, config)
                            week_dir = conf.inside(vault, folder.relative_to(vault) /
                                                   config["paths"]["week"].format(week=resource.week), config)
                            target = unique(conf.inside(vault, week_dir.relative_to(vault) /
                                            destination_name(resource, config), config), reserved, config)
                            planned.append(target)
                            if dry:
                                log.line("planned", path=target.relative_to(vault).as_posix())
                            else:
                                # Stage outside Downloads; auto_organize cannot race this file.
                                with tempfile.TemporaryDirectory(dir=profile) as staging:
                                    payload = Path(staging) / target.name
                                    browser.download(resource.url, payload)
                                    if not payload.is_file() or not payload.stat().st_size:
                                        raise ValueError("Empty download: " + resource.original)
                                    check_magic(payload, resource, config)
                                    week_dir.mkdir(parents=True, exist_ok=True)
                                    with target.open("xb") as output, payload.open("rb") as source:
                                        try:
                                            shutil.copyfileobj(source, output)
                                        except Exception:
                                            output.close()
                                            target.unlink()
                                            raise
                                touched.append(target)
                                added.append(resource.original)
                                weeks.setdefault(week_dir, (folder, resource.module, resource.week,
                                                            resource.keats_week, []))[4].append(target)
                                log.line("file", path=target.relative_to(vault).as_posix())
                            captured.add(resource.original)
                finally:
                    save_cache(profile, config, cache)
            except Exception as exc:
                failure = exc
            try:
                if not dry:
                    if added or failure is None:
                        # Read again immediately before editing: retain concurrent edits and
                        # unknown manifest metadata; captured remains original names. First, so a
                        # note that cannot be written never leaves filed files uncaptured.
                        latest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                        latest["captured"] = list(dict.fromkeys([*latest["captured"], *added]))
                        if failure is None and week is None:
                            latest["last_sync"] = now.date().isoformat()
                        atomic_json(manifest_path, latest)
                        touched.append(manifest_path)
                    for week_dir, (folder, module_folder, number, keats_number, files) in weeks.items():
                        module = title(module_folder, config)
                        entries = [(p.relative_to(vault).as_posix(), config["note"]["link"].format(
                            path=p.relative_to(vault).as_posix(), label=p.stem)) for p in files]
                        note, exists = find_note(week_dir, module, number, config)
                        conf.inside(vault, note.relative_to(vault), config)
                        try:
                            if exists:
                                n = add_links(note, entries, config)
                                if n:
                                    touched.append(note)
                                    log.line("note_added", n=n, path=note.relative_to(vault).as_posix())
                            else:
                                new_note(note, folder, module, number, keats_number,
                                         [link for _, link in entries], now, config)
                                touched.append(note)
                                log.line("note_new", path=note.relative_to(vault).as_posix())
                        except Exception as exc:  # one note's trouble: said, the others still written
                            failure = failure or exc
                    if added:
                        checked = checker(vault, config)
                        if checked:
                            log.line("contract", text=checked["text"])
                            if checked["errors"] and (config.get("contract") or {}).get("fail_on_errors"):
                                failure = failure or RuntimeError(checked["text"])
                seconds = clock() - started
                count = len(planned) if dry else len(added)
                if added:
                    try:
                        notifier(len(added), config)
                    except Exception as exc:
                        failure = failure or exc
                if not dry:  # a dry run writes nothing in the vault: no handoff line, no commit
                    recorder(vault, config, now, count, dry, seconds, failure, touched)
            except Exception as exc:
                if failure:
                    raise RuntimeError(f"{failure}; finalizing pull also failed: {exc}") from exc
                raise
            if failure:
                raise failure
            if not dry and (ingest or config["ingest"]["enabled"]):
                ingester(vault, profile, [title(m, config) for m in manifest["courses"].values()], config)
        except Exception as exc:
            from .scan import LoginRequired
            log.line("failed", error=exc)
            log.state(state="login" if isinstance(exc, LoginRequired) else "failed", pid=os.getpid(),
                      started=now.isoformat(timespec="seconds"), dry=dry, week=week,
                      finished=dt.datetime.now().isoformat(timespec="seconds"),
                      count=len(planned) if dry else len(added), said=str(exc),
                      contract=checked["text"] if checked else None)
            log.close()
            raise
        result = {"count": count, "seconds": clock() - started,
                  "dry": dry, "files": [str(p) for p in planned]}
        summary = o["summary"].format(**{**result, "dry": o["dry_suffix"] if dry else ""})
        log.line("done", count=count, dry=o["dry_suffix"] if dry else "", seconds=result["seconds"])
        log.state(state="done", pid=os.getpid(), started=now.isoformat(timespec="seconds"), dry=dry,
                  week=week, finished=dt.datetime.now().isoformat(timespec="seconds"), count=count,
                  said=summary, contract=checked["text"] if checked else None)
        log.close()
        say(summary)
        if checked:
            say("  " + checked["text"])
        for path in planned:
            say(o["file"].format(path=path.relative_to(vault).as_posix()))
        return result


