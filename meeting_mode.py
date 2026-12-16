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
{"summary", "action_points"}; default a local_llm job). Words, folder names,
limits and the prompt live in meeting_mode.json (AGENTS.md Rule 0), checked
against meeting_mode.defaults.json.

Not wired into the tray or the brain's tools yet: this is the engine.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

import json_config

CONFIG_ENV_VAR = "DENISSE_MEETING_MODE_CONFIG"
CONFIG_FILE = Path(__file__).with_name("meeting_mode.json")
DEFAULTS_FILE = Path(__file__).with_name("meeting_mode.defaults.json")

IDLE, ASKING, CONSENTED, RECORDING, SAVED = "idle", "asking", "consented", "recording", "saved"


class ConsentError(RuntimeError):
    pass


def load_config(path=None) -> dict:
    return json_config.load("meeting_mode", path or os.environ.get(CONFIG_ENV_VAR) or CONFIG_FILE,
                            DEFAULTS_FILE)


def _safe_name(text: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip(" .") or "meeting"


def _parse_summary(raw: str) -> dict:
    """The model's JSON reply -> {"summary", "action_points"}; tolerant of prose around it."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    summary = data.get("summary") if isinstance(data, dict) else None
    actions = data.get("action_points") if isinstance(data, dict) else None
    if not isinstance(actions, list):
        actions = []
    return {"summary": summary.strip() if isinstance(summary, str) else (raw or "").strip(),
            "action_points": [str(a).strip() for a in actions if str(a).strip()]}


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
        if self.state == RECORDING:
            self.stop()

    def stop(self) -> Path:
        """End the recording, transcribe, summarise and write the note. Returns its path."""
        if self.state != RECORDING:
            raise ConsentError("no meeting is being recorded")
        if self._timer is not None:
            self._timer.cancel()
        self.state = SAVED  # set first: a second stop (timer + user) can't run this twice
        audio = self.recorder.stop()
        try:
            transcript = (self.transcriber(audio) or "").strip()
            result = self.summariser(transcript, self.title) if transcript else {
                "summary": "", "action_points": []}
        finally:
            if audio and not self.cfg["recording"]["keep_audio"]:
                try:
                    os.remove(audio)
                except OSError:
                    pass
        return self.write_note(transcript, result)

    # -- notes -------------------------------------------------------------
    def vault_dir(self) -> str:
        if self._vault_dir:
            return str(self._vault_dir)
        import settings
        return settings.vault()

    def write_note(self, transcript: str, result: dict) -> Path:
        n = self.cfg["notes"]
        when = self.started_at or self.clock()
        folder = Path(self.vault_dir()) / n["folder"]
        folder.mkdir(parents=True, exist_ok=True)
        stem = _safe_name(f"{when.strftime(n['file_format'])} {self.title}")
        path, i = folder / f"{stem}.md", 2
        while path.exists():  # never overwrite an earlier note
            path = folder / f"{stem} ({i}).md"
            i += 1
        actions = result.get("action_points") or []
        lines = ["---", f"title: {json.dumps(self.title)}",
                 f"date: {when.strftime(n['date_format'])}", f"tags: [{n['tag']}]"]
        if self.people:
            lines.append("participants: " + json.dumps(self.people))
        lines.append(f"consent_given: {self.consented_at.strftime(n['date_format'])}")
        lines += ["---", "", f"# {self.title}", "", f"## {n['heading_summary']}", "",
                  result.get("summary") or "", "", f"## {n['heading_actions']}", ""]
        lines += [f"- [ ] {a}" for a in actions] or [n["no_actions"]]
        lines += ["", f"## {n['heading_transcript']}", "", transcript, ""]
        path.write_text("\n".join(lines), encoding="utf-8")
        return path
