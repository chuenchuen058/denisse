"""
Denisse -- meeting mode: record and transcribe a meeting, then save notes and
action points to the vault.

Consent is a hard gate, not a courtesy. The only path to recording is
request() -> (shown to everyone) -> confirm(everyone_agreed=True) -> start().
start() refuses in any other state, and declining or never answering records
nothing. The consent text, the "recording started" banner and the refusal
are all shown through `notify`, so a recording is never silent.

The three heavy parts are injected so tests record nothing and call no
model: `recorder` (start()/stop() -> audio path), `transcriber` (audio path ->
text; default stt_whisper.transcribe_file) and `summariser` (transcript ->
{"description", "summary", "decisions", "actions"}; default a local_llm job).
Words, folder names, the note format, limits and the prompt live in
meeting_mode.json (AGENTS.md Rule 0), checked against
meeting_mode.defaults.json. The note is <folder>/<date> <title>.md with
frontmatter name, description, date, updated, people, tags and sections
Summary, Decisions, Actions (owner, due) and a link to the transcript, which
is its own note so the meeting note stays short.

Not wired into the tray or the brain's tools yet: this is the engine.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime
from pathlib import Path

import json_config

CONFIG_ENV_VAR = "DENISSE_MEETING_MODE_CONFIG"
CONFIG_FILE = Path(__file__).with_name("meeting_mode.json")
DEFAULTS_FILE = Path(__file__).with_name("meeting_mode.defaults.json")

log = logging.getLogger("denisse.meeting_mode")

IDLE, ASKING, CONSENTED, RECORDING, SAVED = "idle", "asking", "consented", "recording", "saved"


class ConsentError(RuntimeError):
    pass


def load_config(path=None) -> dict:
    return json_config.load("meeting_mode", path or os.environ.get(CONFIG_ENV_VAR) or CONFIG_FILE,
                            DEFAULTS_FILE)


def _safe_name(text: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip(" .") or "meeting"


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _parse_summary(raw: str) -> dict:
    """The model's JSON reply -> {"description", "summary", "decisions", "actions"}.

    Tolerant of prose around the JSON, a missing key, and an action given as
    plain text instead of {"task", "owner", "due"}.
    """
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    summary = data.get("summary")
    decisions = data.get("decisions")
    actions = data.get("actions")
    out_actions = []
    for a in actions if isinstance(actions, list) else []:
        if isinstance(a, dict):
            item = {"task": _text(a.get("task")), "owner": _text(a.get("owner")), "due": _text(a.get("due"))}
        else:
            item = {"task": str(a).strip(), "owner": "", "due": ""}
        if item["task"]:
            out_actions.append(item)
    return {"description": _text(data.get("description")),
            "summary": summary.strip() if isinstance(summary, str) else ("" if m and data else (raw or "").strip()),
            "decisions": [str(d).strip() for d in (decisions if isinstance(decisions, list) else [])
                          if str(d).strip()],
            "actions": out_actions}


def default_summariser(transcript: str, title: str, cfg: dict) -> dict:
    import local_llm
    import model_config
    s = cfg["summary"]
    prompt = s["prompt"].replace("{title}", title).replace("{transcript}", transcript[: s["max_chars"]])
    r = local_llm.chat(job=s["job"], model=model_config.model(s["model"]),
                       messages=[{"role": "user", "content": prompt}])
    msg = r["message"] if isinstance(r, dict) else r.message
    return _parse_summary(msg["content"] if isinstance(msg, dict) else msg.content)


def default_transcriber(audio_path: str) -> str:
    import stt_whisper
    return stt_whisper.transcribe_file(audio_path)


class Meeting:
    def __init__(self, recorder, notify, *, cfg=None, transcriber=None, summariser=None,
                 vault_dir=None, clock=datetime.now):
        self.cfg = cfg or load_config()
        self.recorder = recorder
        self.notify = notify  # callable(str): how consent and "recording" reach the screen
        self.transcriber = transcriber or default_transcriber
        self.summariser = summariser or (lambda t, title: default_summariser(t, title, self.cfg))
        self._vault_dir = vault_dir
        self.clock = clock
        self.state = IDLE
        self.title = ""
        self.people: list[str] = []
        self.consented_at = None
        self.started_at = None
        self._timer = None
        self._stop_lock = threading.Lock()

    # -- consent -----------------------------------------------------------
    def request(self, title: str = "", people=()) -> str:
        """Show the consent question. Starts nothing."""
        if self.state in (RECORDING,):
            raise ConsentError("a meeting is already being recorded")
        n = self.cfg["notes"]
        self.title = title.strip() or n["default_title"]
        self.people = [p.strip() for p in people if p and p.strip()]
        c = self.cfg["consent"]
        text = c["prompt"].replace("{title}", self.title).replace(
            "{people}", ", ".join(self.people) or c["no_people"])
        self.consented_at = None
        self.state = ASKING
        self.notify(text)
        return text

    def confirm(self, everyone_agreed: bool) -> bool:
        """The answer to request(). Only an explicit True moves on; False cancels."""
        if self.state != ASKING:
            raise ConsentError(self.cfg["consent"]["refused_no_consent"])
        if everyone_agreed is not True:
            return self.decline()
        self.consented_at = self.clock()
        self.state = CONSENTED
        return True

    def decline(self) -> bool:
        self.state, self.consented_at = IDLE, None
        self.notify(self.cfg["consent"]["declined"])
        return False

    # -- recording ---------------------------------------------------------
    def start(self) -> str:
        if self.state != CONSENTED or self.consented_at is None:
            msg = self.cfg["consent"]["refused_no_consent"]
            self.notify(msg)
            raise ConsentError(msg)
        banner = self.cfg["consent"]["recording_banner"].replace("{title}", self.title)
        self.notify(banner)  # shown before the first sample is taken
        self.recorder.start()
        self.started_at = self.clock()
        self.state = RECORDING
        limit = float(self.cfg["recording"]["max_minutes"]) * 60
        self._timer = threading.Timer(limit, self._auto_stop)
        self._timer.daemon = True
        self._timer.start()
        return banner

    def _auto_stop(self):
        try:
            self.stop()
        except ConsentError:
            pass  # stopped by hand just as the limit ran out
        except Exception:
            # On the timer's thread there is nobody to raise to.
            log.exception("meeting %r hit its time limit but could not be saved", self.title)

    def stop(self) -> Path:
        """End the recording, transcribe, summarise and write the note. Returns its path.

        The audio is the only copy of the meeting until it is transcribed, so a
        failed transcription leaves it on disk (and raises). A failed summary
        still writes the note, with the transcript and no summary."""
        # The limit timer and the user can both call this; only one may pass.
        with self._stop_lock:
            if self.state != RECORDING:
                raise ConsentError("no meeting is being recorded")
            self.state = SAVED
        if self._timer is not None:
            self._timer.cancel()
        audio = self.recorder.stop()
        transcript = (self.transcriber(audio) or "").strip()
        if audio and not self.cfg["recording"]["keep_audio"]:
            try:
                os.remove(audio)
            except OSError:
                pass
        try:
            result = self.summariser(transcript, self.title) if transcript else {}
        except Exception:
            log.exception("meeting %r: the summary failed; saving the transcript without one", self.title)
            result = {}
        return self.write_note(transcript, result)

    # -- notes -------------------------------------------------------------
    def vault_dir(self) -> str:
        if self._vault_dir:
            return str(self._vault_dir)
        import settings
        return settings.vault()

    def _free_stem(self, folders, stem: str) -> str:
        """stem, or "stem (2)", ... so neither the note nor its transcript overwrites an earlier one."""
        n, candidate, i = self.cfg["notes"], stem, 2
        while any((f / f"{candidate}{suffix}.md").exists()
                  for f, suffix in ((folders[0], ""), (folders[1], n["transcript_suffix"]))):
            candidate = f"{stem} ({i})"
            i += 1
        return candidate

    @staticmethod
    def _frontmatter(fields: dict) -> list:
        # json.dumps gives YAML-valid quoted strings and flow lists.
        return ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in fields.items()] + ["---"]

    def write_note(self, transcript: str, result: dict) -> Path:
        """Write <folder>/<date> <title>.md and, if anything was said, its transcript note."""
        n = self.cfg["notes"]
        result = result or {}
        when = self.started_at or self.clock()
        date = when.strftime(n["date_format"])
        vault = Path(self.vault_dir())
        folder, tfolder = vault / n["folder"], vault / n["transcript_folder"]
        folder.mkdir(parents=True, exist_ok=True)
        stem = self._free_stem((folder, tfolder),
                               _safe_name(f"{when.strftime(n['file_format'])} {self.title}"))
        description = (_text(result.get("description"))
                       or n["description"].replace("{title}", self.title).replace("{date}", date))

        if transcript:
            tfolder.mkdir(parents=True, exist_ok=True)
            tname = f"{stem}{n['transcript_suffix']}"
            tlines = self._frontmatter({
                "name": tname, "description": description, "date": date, "updated": date,
                "people": self.people, "tags": n["transcript_tags"],
                "consent_given": self.consented_at.strftime(n["consent_format"])})
            tlines += ["", f"# {tname}", "", f"[[{stem}]]", "", transcript, ""]
            (tfolder / f"{tname}.md").write_text("\n".join(tlines), encoding="utf-8")
            transcript_line = f"[[{tname}]]"
        else:
            transcript_line = n["no_transcript"]

        decisions = result.get("decisions") or []
        actions = [n["action_format"].replace("{task}", a["task"])
                   .replace("{owner}", a.get("owner") or n["no_owner"])
                   .replace("{due}", a.get("due") or n["no_due"])
                   for a in result.get("actions") or []]
        lines = self._frontmatter({"name": stem, "description": description, "date": date,
                                   "updated": date, "people": self.people, "tags": n["tags"]})
        lines += ["", f"# {self.title}", "",
                  f"## {n['heading_summary']}", "", _text(result.get("summary")) or n["no_summary"], "",
                  f"## {n['heading_decisions']}", ""]
        lines += [f"- {d}" for d in decisions] or [n["no_decisions"]]
        lines += ["", f"## {n['heading_actions']}", ""]
        lines += actions or [n["no_actions"]]
        lines += ["", f"## {n['heading_transcript']}", "", transcript_line, ""]
        path = folder / f"{stem}.md"
        path.write_text("\n".join(lines), encoding="utf-8")
        return path
