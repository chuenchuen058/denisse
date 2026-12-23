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
from .browser import Deadline, session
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
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:  # the OS says only "Permission denied"; say what holds it
            raise OSError(config["output"]["busy"]) from exc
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


def _atomic(path, write, newline=None):
    """write(handle) into a temporary file, then os.replace it over path. The temporary file is
    beside the target so the replace stays on one filesystem; a write that fails leaves the target
    as it was and no temporary file in the vault."""
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline=newline,
                                         dir=path.parent, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            write(handle)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_json(path, data):
    def write(handle):
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    _atomic(path, write)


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
    """The browser, under the pull's Deadline (browser.budget_s from the pull's start): checked
    before every request. The same Deadline is handed to the session, so Chrome's start, the
    sign-in check and every wait inside a request (a download's start and finish) stop at it too."""

    def __init__(self, inner, deadline):
        self.inner, self.deadline = inner, deadline
        if getattr(inner, "deadline", None) is None:  # a browser made without it still gets it
            try:
                inner.deadline = deadline
            except AttributeError:
                pass

    def check(self):
        self.deadline.check()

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
    """text as it is: no newline translation, so a note keeps the line endings it is given."""
    _atomic(path, lambda handle: handle.write(text), newline="")


def read_note(path):
    """A note's text with its own line endings (read_text would turn every CRLF into LF, and the
    note would be written back with all its lines changed)."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return handle.read()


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


def week_note(module_dir, module, number, config):
    """The path of a week's note if that week's folder and note exist, else None."""
    folder = module_dir / config["paths"]["week"].format(week=number)
    if not folder.is_dir():
        return None
    path, exists = find_note(folder, module, number, config)
    return path if exists else None


def next_link(module_dir, module, number, config):
    """note.next_link for week `number` when that week's note exists, else "" (no link to a week not out yet)."""
    text = config["note"].get("next_link", "")
    return text.format(module=module, next=number) if text and week_note(module_dir, module, number, config) else ""


def link_back(module_dir, module, number, config):
    """Now that week `number` exists, add note.next_link to the previous week's nav line if it lacks it.
    Only that line gains text; nothing in the note is replaced."""
    text = config["note"].get("next_link", "")
    previous = week_note(module_dir, module, number - 1, config) if text else None
    if previous is None:
        return
    link = text.format(module=module, next=number)
    try:
        raw = read_note(previous)
    except (OSError, UnicodeDecodeError):
        return
    target = link.strip(" \u00b7")
    if target in raw:
        return
    marker = config["note"]["nav_marker"]
    lines = raw.split("\n")
    for i, line in enumerate(lines):
        if marker in line:
            end = "\r" if line.endswith("\r") else ""
            lines[i] = line.rstrip() + link + end
            atomic_text(previous, "\n".join(lines))
            return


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
        inherited=inherited, callouts=callouts,
        next_link=next_link(module_dir, module, number + 1, config))
    with note.open("x", encoding="utf-8", newline="\n") as output:
        output.write(text)
    link_back(module_dir, module, number, config)


def add_links(note, entries, config):
    """Add the links whose path the note does not mention yet: after the last list line under
    note.files_heading, or in a new such section at the end. Nothing in the note is replaced.
    Returns how many were added."""
    raw = read_note(note)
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
    if read_note(note) != raw:  # edited meanwhile: that edit stands
        raise RuntimeError("Week note changed while links were being added: " + note.name)
    atomic_text(note, body.replace("\n", newline))
    return len(new)


def pending_entries(manifest, config):
    """The manifest's files still owed a week-note link (note.pending_key), well-formed ones only:
    {"path": vault-relative file, "module": module folder, "week": vault week, "keats_week": n}."""
    value = manifest.get(config["note"]["pending_key"])
    if not isinstance(value, list):
        return []
    return [e for e in value if isinstance(e, dict) and isinstance(e.get("path"), str)
            and isinstance(e.get("module"), str) and type(e.get("week")) is int
            and (e.get("keats_week") is None or type(e.get("keats_week")) is int)]


def set_pending(manifest, add, settled, config):
    """The manifest's pending list with add appended (once per path) and settled paths removed;
    entries this run does not understand are kept as they are. An empty list drops the key."""
    key = config["note"]["pending_key"]
    old = manifest.get(key)
    rows = list(old) if isinstance(old, list) else []
    have = {e.get("path") for e in rows if isinstance(e, dict)}
    rows += [e for e in add if e["path"] not in have]
    rows = [e for e in rows if not (isinstance(e, dict) and e.get("path") in settled)]
    if rows:
        manifest[key] = rows
    else:
        manifest.pop(key, None)


def reconcile(vault, manifest_path, entries, now, config, log, touched):
    """Give each entry's file its link in its week's note (added to an existing note, or a new note).
    Returns (settled paths, notes written, first failure). Settled: linked, or the file is no longer
    there (nothing to link). A note that fails leaves its entries pending for the next pull; the
    others are still written. Links already in a note are not added twice (add_links)."""
    groups = {}
    for e in entries:
        groups.setdefault((e["module"], e["week"]), []).append(e)
    settled, wrote, failure = set(), 0, None
    base = manifest_path.parent.relative_to(vault)
    for (module_folder, number), group in groups.items():
        try:
            folder = conf.inside(vault, base / module_folder, config)
            week_dir = conf.inside(vault, folder.relative_to(vault) /
                                   config["paths"]["week"].format(week=number), config)
            files, gone = [], []
            for e in group:
                path = conf.inside(vault, e["path"], config)
                if path.parent != week_dir:  # not where a pull files it: left for a person
                    log.line("note_skipped", path=e["path"])
                elif path.is_file():
                    files.append((e["path"], path))
                else:
                    gone.append(e["path"])
            for rel in gone:
                settled.add(rel)
                log.line("note_gone", path=rel)
            if not files:
                continue
            module = title(module_folder, config)
            keats_number = next((e["keats_week"] for e in group if e.get("keats_week") is not None), None)
            links = [(p.relative_to(vault).as_posix(), config["note"]["link"].format(
                path=p.relative_to(vault).as_posix(), label=p.stem)) for _, p in files]
            note, exists = find_note(week_dir, module, number, config)
            conf.inside(vault, note.relative_to(vault), config)
            if exists:
                n = add_links(note, links, config)
                if n:
                    touched.append(note)
                    wrote += 1
                    log.line("note_added", n=n, path=note.relative_to(vault).as_posix())
            else:
                new_note(note, folder, module, number, keats_number,
                         [link for _, link in links], now, config)
                touched.append(note)
                wrote += 1
                log.line("note_new", path=note.relative_to(vault).as_posix())
            settled.update(rel for rel, _ in files)
        except Exception as exc:  # one note's trouble: said, kept pending, the others still written
            failure = failure or exc
            log.line("note_pending", module=module_folder, week=number, error=exc)
    return settled, wrote, failure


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


def load_manifest(manifest_path):
    """The vault's KEATS manifest, read and checked: a courses mapping and a captured name list."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if (not isinstance(manifest, dict)
            or not isinstance(manifest.get("courses"), dict) or not manifest["courses"]
            or not isinstance(manifest.get("captured"), list)
            or not all(isinstance(n, str) for n in manifest["captured"])):
        raise ValueError("Manifest needs courses mapping and captured filename list")
    return manifest


class Pull:
    """One pull's running tally: what it planned, filed, wrote and still owes a week-note link,
    its first failure and the vault contract's verdict. Shared by the steps of run()."""

    def __init__(self):
        self.planned, self.added, self.touched, self.owed, self.reserved = [], [], [], [], set()
        self.failure, self.checked = None, None


def plan_target(vault, manifest_path, resource, reserved, config):
    """(week folder, file path) a resource is filed at: inside the vault, never an existing name."""
    folder = conf.inside(vault, manifest_path.parent.relative_to(vault) / resource.module, config)
    week_dir = conf.inside(vault, folder.relative_to(vault) /
                           config["paths"]["week"].format(week=resource.week), config)
    target = unique(conf.inside(vault, week_dir.relative_to(vault) /
                    destination_name(resource, config), config), reserved, config)
    return week_dir, target


def file_download(browser, resource, target, week_dir, profile, config):
    """Download into a staging folder, check it, and copy it to target (never overwriting)."""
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


def collect(pull, vault, profile, manifest_path, manifest, captured, config, log, *, dry, week,
            unattended, browser_factory, say, clock, started):
    """Discover every course in KEATS, then plan (dry) or file each new eligible resource."""
    cache = load_cache(profile, config)
    try:
        deadline = Deadline(config, clock, started)
        with browser_factory(config, unattended=unattended, say=say, deadline=deadline) as raw:
            browser = Budget(raw, deadline)
            # Discover all courses before writing, so parser/login errors cannot
            # make a partially scanned run appear complete.
            resources = list(discover(browser, manifest, config, cache=cache, log=log.line))
            for resource in resources:
                if resource.original in captured or not eligible(resource, config):
                    continue
                if week is not None and resource.week != week:
                    continue
                week_dir, target = plan_target(vault, manifest_path, resource, pull.reserved, config)
                pull.planned.append(target)
                if dry:
                    log.line("planned", path=target.relative_to(vault).as_posix())
                else:
                    file_download(browser, resource, target, week_dir, profile, config)
                    pull.touched.append(target)
                    pull.added.append(resource.original)
                    pull.owed.append({"path": target.relative_to(vault).as_posix(),
                                      "module": resource.module, "week": resource.week,
                                      "keats_week": resource.keats_week})
                    log.line("file", path=target.relative_to(vault).as_posix())
                captured.add(resource.original)
    finally:
        save_cache(profile, config, cache)


def settle(pull, vault, manifest_path, earlier, week, now, config, log, checker):
    """After the downloads (not dry): capture the filed files in the manifest with their links owed,
    write the week-note links (this run's and earlier pulls'), clear what settled, run the contract."""
    if pull.added or pull.failure is None:
        # Read again immediately before editing: retain concurrent edits and
        # unknown manifest metadata; captured remains original names. First, so a
        # note that cannot be written never leaves filed files uncaptured.
        latest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        latest["captured"] = list(dict.fromkeys([*latest["captured"], *pull.added]))
        # The new files' links are owed in the same write that captures them: a
        # note that then fails (or a crash) is retried by the next pull.
        set_pending(latest, pull.owed, set(), config)
        if pull.failure is None and week is None:
            latest["last_sync"] = now.date().isoformat()
        atomic_json(manifest_path, latest)
        pull.touched.append(manifest_path)
    if earlier:
        log.line("note_retry", n=len(earlier))
    have = {e["path"] for e in earlier}
    settled, wrote, trouble = reconcile(
        vault, manifest_path, [*earlier, *(e for e in pull.owed if e["path"] not in have)],
        now, config, log, pull.touched)
    pull.failure = pull.failure or trouble
    if settled:
        try:  # not cleared: the next pull finds the links there and adds none
            latest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            set_pending(latest, [], settled, config)
            atomic_json(manifest_path, latest)
            pull.touched.append(manifest_path)
        except Exception as exc:
            pull.failure = pull.failure or exc
    if pull.added or wrote:
        pull.checked = checker(vault, config)
        if pull.checked:
            log.line("contract", text=pull.checked["text"])
            if pull.checked["errors"] and (config.get("contract") or {}).get("fail_on_errors"):
                pull.failure = pull.failure or RuntimeError(pull.checked["text"])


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
    pull, earlier = Pull(), []
    with exclusive(profile, config):
        log = RunLog(profile, config)
        log.state(state="running", pid=os.getpid(), started=now.isoformat(timespec="seconds"),
                  dry=dry, week=week)
        log.line("start", dry=o["dry_suffix"] if dry else "",
                 week=o["week_suffix"].format(week=week) if week is not None else "")
        try:
            try:
                manifest = load_manifest(manifest_path)
                # Links an earlier pull filed the file for but could not write: retried below
                # even when KEATS cannot be reached (no download needed). week: that week's only.
                earlier = [e for e in pending_entries(manifest, config)
                           if week is None or e["week"] == week]
                collect(pull, vault, profile, manifest_path, manifest, set(manifest["captured"]),
                        config, log, dry=dry, week=week, unattended=unattended,
                        browser_factory=browser_factory, say=say, clock=clock, started=started)
            except Exception as exc:
                pull.failure = exc
            try:
                if not dry:
                    settle(pull, vault, manifest_path, earlier, week, now, config, log, checker)
                seconds = clock() - started
                count = len(pull.planned) if dry else len(pull.added)
                if pull.added:
                    try:
                        notifier(len(pull.added), config)
                    except Exception as exc:
                        pull.failure = pull.failure or exc
                if not dry:  # a dry run writes nothing in the vault: no handoff line, no commit
                    recorder(vault, config, now, count, dry, seconds, pull.failure, pull.touched)
            except Exception as exc:
                if pull.failure:
                    raise RuntimeError(f"{pull.failure}; finalizing pull also failed: {exc}") from exc
                raise
            if pull.failure:
                raise pull.failure
            if not dry and (ingest or config["ingest"]["enabled"]):
                ingester(vault, profile, [title(m, config) for m in manifest["courses"].values()], config)
        except Exception as exc:
            from .scan import LoginRequired
            log.line("failed", error=exc)
            log.state(state="login" if isinstance(exc, LoginRequired) else "failed", pid=os.getpid(),
                      started=now.isoformat(timespec="seconds"), dry=dry, week=week,
                      finished=dt.datetime.now().isoformat(timespec="seconds"),
                      count=len(pull.planned) if dry else len(pull.added), said=str(exc),
                      contract=pull.checked["text"] if pull.checked else None)
            log.close()
            raise
        return report(pull, vault, count, dry, week, now, config, log, say, clock() - started)


def report(pull, vault, count, dry, week, now, config, log, say, seconds):
    """A finished pull: its last log line and state, the summary said, and the result returned."""
    o = config["output"]
    result = {"count": count, "seconds": seconds, "dry": dry, "files": [str(p) for p in pull.planned]}
    summary = o["summary"].format(**{**result, "dry": o["dry_suffix"] if dry else ""})
    log.line("done", count=count, dry=o["dry_suffix"] if dry else "", seconds=result["seconds"])
    log.state(state="done", pid=os.getpid(), started=now.isoformat(timespec="seconds"), dry=dry,
              week=week, finished=dt.datetime.now().isoformat(timespec="seconds"), count=count,
              said=summary, contract=pull.checked["text"] if pull.checked else None)
    log.close()
    say(summary)
    if pull.checked:
        say("  " + pull.checked["text"])
    for path in pull.planned:
        say(o["file"].format(path=path.relative_to(vault).as_posix()))
    return result
