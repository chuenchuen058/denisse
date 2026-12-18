"""
Denisse remote health check.

The first thing a remote (phone-driven) Claude session should run before it
touches anything: one command, one compact report of every moving part the
remote workflow depends on.

    .venv\\Scripts\\python.exe scripts\\healthcheck.py

Add --ask to also do a real round trip through the local model (slower, but
proves the whole stack end to end rather than just its pieces).
Exit code is 0 only if every check passes.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

results: list[tuple[bool, str, str]] = []


def check(name: str):
    """Decorator: run a check, record pass/fail plus a one-line detail."""

    def wrap(fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        results.append((ok, name, detail))
        return fn

    return wrap


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=30
    ).stdout.strip()


# Tunables for the checks below (kept out of the function bodies).
IMPORT_MODULES = ["brain", "tools", "safety", "memory_store", "auto_organize", "obsidian_sync"]
TRAY_PROCESS = "pythonw.exe"
ROUND_TRIP_PROMPT = "In one short sentence, tell me what model you are."
ROUND_TRIP_WIDTH = 90


def _model_names() -> list[str]:
    import ollama

    return [m.get("model", m.get("name", "")) for m in ollama.list().get("models", [])]


def check_python() -> tuple[bool, str]:
    v = sys.version.split()[0]
    return v.startswith("3."), f"{v} at {sys.executable}"


def check_repo() -> tuple[bool, str]:
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    dirty = [ln for ln in git("status", "--porcelain").splitlines() if ln]
    head = git("log", "-1", "--format=%h %s")
    return bool(branch), f"{branch} | {len(dirty)} uncommitted | HEAD {head}"


def check_ollama_server() -> tuple[bool, str]:
    models = _model_names()
    return bool(models), f"{len(models)} model(s): {', '.join(models) or 'none'}"


def check_model_present() -> tuple[bool, str]:
    from brain import MODEL

    return any(MODEL in m for m in _model_names()), f"want {MODEL}"


def check_imports() -> tuple[bool, str]:
    import importlib

    bad = []
    for m in IMPORT_MODULES:
        try:
            importlib.import_module(m)
        except Exception as e:
            bad.append(f"{m}({type(e).__name__})")
    return not bad, "all clean" if not bad else "failed: " + ", ".join(bad)


def check_tools_registry() -> tuple[bool, str]:
    from tools import TOOL_FUNCTIONS

    return bool(TOOL_FUNCTIONS), f"{len(TOOL_FUNCTIONS)} tools registered"


def check_tray_process() -> tuple[bool, str]:
    out = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {TRAY_PROCESS}", "/NH"],
        capture_output=True, text=True, timeout=30,
    ).stdout
    n = out.lower().count(TRAY_PROCESS)
    return n > 0, f"{n} {TRAY_PROCESS} process(es) - tray is {'up' if n else 'DOWN'}"


def check_conversation() -> tuple[bool, str]:
    import conversation
    import memory_store

    stored = len(memory_store.load_history())
    shown = conversation.replay()
    leaked = [m for m in shown if m.get("role") == "tool" or m.get("tool_calls")]
    return not leaked, f"{stored} stored, {len(shown)} replayed (prose only)"


def check_voice_key() -> tuple[bool, str]:
    # Presence only, never the value.
    return True, "INWORLD_API_KEY " + ("set" if os.environ.get("INWORLD_API_KEY") else "absent (local fallback)")


def check_round_trip() -> tuple[bool, str]:
    from brain import Brain

    import safety

    reply, _ = Brain().respond(
        [{"role": "user", "content": ROUND_TRIP_PROMPT}],
        confirm=lambda name, args: name not in safety.RISKY_TOOLS,
    )
    one_line = " ".join(reply.split())[:ROUND_TRIP_WIDTH]
    return bool(reply.strip()), one_line


CHECKS = [
    ("python", check_python),
    ("repo", check_repo),
    ("ollama-server", check_ollama_server),
    ("model-present", check_model_present),
    ("imports", check_imports),
    ("tools-registry", check_tools_registry),
    ("tray-process", check_tray_process),
    ("conversation", check_conversation),
    ("voice-key", check_voice_key),
]


def run_checks(do_ask: bool) -> None:
    for name, fn in CHECKS:
        check(name)(fn)
    if do_ask:
        check("round-trip")(check_round_trip)


def main() -> int:
    parser = argparse.ArgumentParser(description="Denisse remote health check")
    parser.add_argument("--ask", action="store_true", help="also do a live model round trip")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    run_checks(args.ask)

    width = max(len(name) for _, name, _ in results)
    for ok, name, detail in results:
        print(f"[{'OK ' if ok else 'FAIL'}] {name.ljust(width)}  {detail}")

    failed = [name for ok, name, _ in results if not ok]
    print()
    print("all checks passed" if not failed else "FAILED: " + ", ".join(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
