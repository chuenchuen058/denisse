"""Gate slots: at most `gate_slots` test gates run at the same time on this laptop.

Why (17 Dec 2026): with parallel lanes, up to six finished tasks reached their gate or merge
check together. Each runs scripts/run_checks.py --fast, which itself runs 8 modules at a time,
so ~48 test processes fought for the CPU and every one of them blew the 600 s gate timeout
(three good branches parked as "broken" at 13:59-14:00). Alone, the same suite takes ~135 s.

A slot is a lock file .review/<gate_slot_name>-<n>.lock (O_EXCL create, owner pid inside).
A slot whose owner is gone, or older than gate_slot_stale_s, is taken over. A gate waits up to
gate_slot_wait_s for a free slot (checking every gate_slot_poll_s); the wait is not counted in
the gate's own timeout. If no slot frees in time it runs anyway (never a deadlock) and says so.
Config: config.json gate_slot* keys (mirrored in config_defaults.json).
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

try:
    from orchestra.vaultlock import pid_alive
except ImportError:  # runner.py runs with orchestra/ itself on sys.path
    from vaultlock import pid_alive

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("ORCHESTRA_REPO", HERE.parent))
KEYS = ("gate_slots", "gate_slot_name", "gate_slot_wait_s", "gate_slot_stale_s", "gate_slot_poll_s")


def settings() -> dict:
    """The gate_slot* keys: config.json, falling back to config_defaults.json key by key."""
    out = {}
    for name in ("config_defaults.json", "config.json"):  # later wins
        try:
            data = json.loads((HERE / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out.update({k: data[k] for k in KEYS if k in data})
    return out


def _try_take(path: Path, stale_s: float) -> str | None:
    """Create the slot's lock file. Returns the owner line written to it, or None if it is held."""
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            pid = path.read_text(encoding="utf-8").split()[0]
        except (OSError, IndexError):
            pid = ""
        try:
            old = time.time() - path.stat().st_mtime > stale_s
        except OSError:
            old = True
        if pid_alive(pid) and not old:
            return None
        try:
            path.unlink()
        except OSError:
            return None
        return _try_take(path, stale_s)
    except OSError:
        return None
    mine = f"{os.getpid()} {time.time():.0f}\n"
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(mine)
    return mine


def _release(path: Path, mine: str) -> None:
    """Free the slot, unless it is no longer ours: a gate that outlived gate_slot_stale_s had its
    slot taken over, and deleting the new owner's lock would let one more gate in."""
    try:
        if path.read_text(encoding="utf-8") == mine:
            path.unlink()
    except OSError:
        pass


@contextmanager
def slot(cfg: dict | None = None, lock_dir: Path | None = None, log=None):
    """Hold one gate slot for the block. Yields the slot number, or None when it ran without one."""
    c = {**settings(), **(cfg or {})}  # a key the caller leaves out is the config's, not a number here
    n = max(1, int(c["gate_slots"]))
    d = Path(lock_dir) if lock_dir else REPO / ".review"
    d.mkdir(parents=True, exist_ok=True)
    name = str(c["gate_slot_name"])
    wait_s = float(c["gate_slot_wait_s"])
    stale_s = float(c["gate_slot_stale_s"])
    poll_s = float(c["gate_slot_poll_s"])
    end = time.monotonic() + wait_s
    held = None
    while held is None:
        for i in range(n):
            p = d / f"{name}-{i}.lock"
            mine = _try_take(p, stale_s)
            if mine:
                held = (i, p, mine)
                break
        if held is None:
            if time.monotonic() >= end:
                if log:
                    log(f"gate slots: none free after {wait_s:.0f}s; running without one")
                break
            time.sleep(poll_s)
    try:
        yield held[0] if held else None
    finally:
        if held:
            _release(held[1], held[2])
