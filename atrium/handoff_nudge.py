"""Stop hook: when a Claude Code session's context gets large, make it write a checked
handoff (the `handoff` skill -> atrium/checked_handoff.py) before compaction drops detail.

How it decides: the context size is read from the transcript itself - the last assistant
message's usage (input + cache-read + cache-creation tokens), i.e. what the model really
had in context, not a byte guess. Once that reaches the nudge level, the hook answers the
Stop event with {"decision": "block", "reason": <instruction>}, so Claude carries on and
runs the handoff instead of stopping. Once per session per fill: it re-arms only after the
context falls back below the re-arm level (after /compact or /clear).

Never nudges a hook-driven continuation (stop_hook_active), never fails a session (errors
go to the capture log), and can be switched off with the env var named in config (for
headless `claude -p` runs). Levels, wording, state file: atrium/config.json
"handoff_nudge" (shipped values in config_defaults.json).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

from . import conf
from .context import VAULT


def cfg() -> dict:
    return conf.layered(("handoff_nudge",), ("handoff_nudge",))


def _messages(transcript: Path):
    """Each line's "message" object. A line that is not JSON, not an object, or whose message is
    not one (a bare string) is passed over: one odd line must not cost the session its nudge."""
    for line in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get("message") if isinstance(e, dict) else None
        if isinstance(msg, dict):
            yield msg


def context_tokens(transcript: Path, fields: list[str]) -> int | None:
    """Context size at the last assistant turn, from its usage block."""
    last = None
    for msg in _messages(transcript):
        if msg.get("role") == "assistant" and isinstance(msg.get("usage"), dict):
            last = msg["usage"]
    if last is None:
        return None
    return sum(int(last.get(f) or 0) for f in fields)


def model_of(transcript: Path) -> str:
    model = ""
    for msg in _messages(transcript):
        if isinstance(msg.get("model"), str) and msg["model"]:
            model = msg["model"]
    return model


def nudge_level(model: str, c: dict) -> int:
    for key, level in c["model_levels"].items():
        if key and key in model:
            return int(level)
    return int(c["nudge_at_tokens"])


def _state_path(c: dict, vault: Path) -> Path:
    return vault / c["state_file"]


def decide(event: dict, c: dict | None = None, vault: Path | None = None) -> dict | None:
    """The hook's JSON answer, or None to let Claude stop normally."""
    c = c or cfg()
    vault = Path(vault) if vault else VAULT
    if os.environ.get(c["off_env"]) in c["off_values"] or event.get("stop_hook_active"):
        return None
    tp = Path(event.get("transcript_path") or "")
    if not tp.is_file():
        return None
    used = context_tokens(tp, c["usage_fields"])
    if used is None:
        return None
    level = nudge_level(model_of(tp), c)
    sid = event.get("session_id") or tp.stem
    sp = _state_path(c, vault)
    try:
        state = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):  # a damaged file reads as no state, not as an error every Stop
        state = {}
    s = state.get(sid)
    if not isinstance(s, dict):
        s = {"armed": True}
    answer = None
    if used < level * c["rearm_ratio"]:
        s["armed"] = True
    elif used >= level and s.get("armed", True):
        s.update(armed=False, nudged_at=dt.datetime.now().isoformat(timespec="minutes"), tokens=used)
        project = Path(event.get("cwd") or ".").name
        answer = {"decision": "block",
                  "reason": c["reason"].format(tokens=used, level=level, project=project)}
    state[sid] = s
    if vault.is_dir():
        sp.parent.mkdir(parents=True, exist_ok=True)
        # Written whole, then swapped in: parallel sessions share this file, and one that read it
        # half-written took it for empty and re-armed every session's nudge.
        tmp = sp.with_name(f"{sp.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        try:
            os.replace(tmp, sp)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
    return answer


def main() -> int:
    try:
        answer = decide(json.load(sys.stdin))
        if answer:
            print(json.dumps(answer))
    except Exception as e:  # a hook must never break the session
        try:
            with (VAULT / conf.section("capture")["log_file"]).open("a", encoding="utf-8") as f:
                f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} handoff_nudge {e!r}\n")
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
