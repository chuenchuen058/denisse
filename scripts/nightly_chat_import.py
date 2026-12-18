"""Nightly step: import new Claude Code / Codex sessions into the vault.

Called from nightly.py as its own stage. Everything here is bounded:

  * sessions modified in the last SETTLE seconds are skipped -- they are
    probably still running, and importing half a session would record its ID
    as done. They are picked up whole on a later night.
  * at most CAP notes per night across all sources; the importer leaves the
    rest unrecorded, so the backlog drains over the following nights.
  * a claude.ai export dropped in ~/Downloads (claude-export*.zip or
    conversations.json) is imported from a temporary copy; its SHA-256 goes
    into the import state so the same file is never imported twice. The
    download itself is only ever read -- never moved or deleted.
  * the commit stages ONLY the notes written tonight plus the state file,
    by literal path, via vault_git.commit_owned.

Any failure is reported through `say` and swallowed: this step must never
stop the rest of the nightly.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for _p in (HERE, REPO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vault_git import BackupError, commit_owned  # noqa: E402

CAP = 200
SETTLE = 30 * 60
SESSION_SOURCES = (("claude-code", (".claude", "projects")),
                   ("codex", (".codex", "sessions")))
EXPORT_KEY = "claude-export-file:"
MESSAGE = "Nightly chat import"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def find_exports(downloads: Path, settled_before: float) -> list[Path]:
    """Top-level export files in Downloads, oldest first, finished downloading."""
    if not downloads.is_dir():
        return []
    found = [p for p in downloads.iterdir() if p.is_file() and (
        p.name.lower() == "conversations.json"
        or (p.name.lower().startswith("claude-export") and p.suffix.lower() == ".zip"))]
    return sorted((p for p in found if p.stat().st_mtime < settled_before),
                  key=lambda p: (p.stat().st_mtime, p.name))


def stage_export(export: Path, tmp: Path) -> Path:
    """Copy the export's conversations.json into tmp; return the copy.

    Only the one member is extracted, written under a fixed name, so a
    hostile archive path cannot land anywhere else (no zip-slip)."""
    target = tmp / "conversations.json"
    if export.suffix.lower() == ".zip":
        with zipfile.ZipFile(export) as z:
            members = [m for m in z.infolist() if not m.is_dir()
                       and m.filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
                       == "conversations.json"]
            if not members:
                raise ValueError("export zip has no conversations.json")
            # The shallowest one is the export's own; deeper ones are unexpected.
            member = min(members, key=lambda m: m.filename.count("/"))
            with z.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    else:
        shutil.copyfile(export, target)
    return target


def read_state(vault: Path, importer) -> dict:
    path = vault / importer.STATE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def record_export(vault: Path, importer, digest: str, name: str) -> None:
    path = importer.checked(vault, importer.STATE)
    state = read_state(vault, importer)
    state[EXPORT_KEY + digest] = f"{time.strftime('%Y-%m-%d')} {name}"
    importer.checked(vault, importer.STATE.parent).mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class _Night:
    """One night's bookkeeping: what was written, and whether state changed."""

    def __init__(self, importer, vault, settled, cap, apply, say):
        self.importer, self.vault, self.settled = importer, vault, settled
        self.cap, self.apply, self.say = cap, apply, say
        self.written: list[Path] = []
        self.state_changed = False
        self.failed = 0

    def take(self, source, path, label):
        remaining = self.cap - len(self.written)
        if remaining <= 0:
            self.say(f"  {label}: skipped, nightly cap of {self.cap} reached")
            return None
        # The importer prints one line per note; keep the nightly log to counts.
        with contextlib.redirect_stdout(io.StringIO()):
            notes = self.importer.import_chats(source, path, self.vault, apply=self.apply,
                                               limit=remaining, settled_before=self.settled)
        self.written.extend(notes)
        self.state_changed = self.state_changed or bool(notes)
        self.say(f"  {label}: {len(notes)} {'imported' if self.apply else 'would import'}")
        return notes, remaining


def import_sessions(night: _Night, home: Path) -> None:
    """Import each session source that has a directory; one failing never stops the rest."""
    for source, parts in SESSION_SOURCES:
        path = home.joinpath(*parts)
        if not path.is_dir():
            night.say(f"  {source}: no session directory")
            continue
        try:
            night.take(source, path, source)
        except Exception as exc:
            # Exception text may quote private chat content; the type is enough.
            night.failed += 1
            night.say(f"  {source}: import failed ({type(exc).__name__}); other sources continue")


def import_export(night: _Night, export: Path) -> bool:
    """Import one claude.ai export unless its hash is already recorded.

    Returns True when the export counts as imported tonight."""
    digest = sha256(export)
    if EXPORT_KEY + digest in read_state(night.vault, night.importer):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        staged = stage_export(export, Path(tmp))
        result = night.take("claude-export", staged, f"export {export.name}")
    if result is None:
        return False
    notes, remaining = result
    if len(notes) >= remaining:
        # Capped mid-file: leave the hash unrecorded so tomorrow finishes it.
        night.say(f"  export {export.name}: cap reached, rest tomorrow")
        return False
    if night.apply:
        record_export(night.vault, night.importer, digest, export.name)
        night.state_changed = True
    return True


def import_exports(night: _Night, downloads: Path) -> int:
    """Import every settled export in Downloads; returns how many were imported."""
    try:
        exports = find_exports(downloads, night.settled)
    except OSError as exc:
        night.failed += 1
        night.say(f"  downloads: could not scan ({type(exc).__name__})")
        return 0
    done = 0
    for export in exports:
        try:
            done += import_export(night, export)
        except Exception as exc:
            night.failed += 1
            night.say(f"  export {export.name}: import failed ({type(exc).__name__})")
    return done


def commit_night(night: _Night) -> str:
    """Commit tonight's notes plus the state file; returns the counts' commit value."""
    paths = [p.relative_to(night.vault).as_posix() for p in night.written]
    paths.append(night.importer.STATE.as_posix())
    try:
        sha = commit_owned(str(night.vault), paths, MESSAGE)
        night.say(f"  committed {sha[:7]}" if sha else "  nothing to commit")
        return sha[:7] if sha else "none"
    except BackupError:
        night.failed += 1
        night.say("  chat import commit failed; notes are on disk, uncommitted")
        return "failed"


def run(vault, *, home=None, downloads=None, now=None, cap=CAP, apply=True,
        commit=True, say=print) -> dict:
    """Run the import step. Returns counts; never raises."""
    counts = {"imported": 0, "exports": 0, "failed": 0, "commit": "none"}
    try:
        from atrium import import_chats as importer
        vault = Path(vault).resolve()
        home = Path(home) if home else Path.home()
        downloads = Path(downloads) if downloads else home / "Downloads"
        settled = (time.time() if now is None else now) - SETTLE
    except Exception as exc:  # an import error must not stop the nightly
        say(f"  chat import unavailable: {type(exc).__name__}")
        counts["failed"] += 1
        return counts

    night = _Night(importer, vault, settled, cap, apply, say)
    import_sessions(night, home)
    counts["exports"] = import_exports(night, downloads)
    counts["imported"] = len(night.written)
    if not night.written and not night.state_changed:
        say("  no new chats")
    if apply and commit and night.state_changed:
        counts["commit"] = commit_night(night)
    counts["failed"] += night.failed
    return counts
