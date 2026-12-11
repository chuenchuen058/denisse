"""A request, from outside the tray, that it close cleanly (Chuen, 9 Dec 2026: the Atrium hub's
Denisse switch, atrium/denisse_switch.py).

The hub writes a small JSON file naming the pids it found running tray.py; the tray polls for it
and, when its own pid is listed, deletes it and quits the way its menu's Quit does, so memory and
state files are never cut off mid-write. A file naming other pids was meant for another run and
is left alone. Where the file is and how often to look: tray.json "stop_request".
"""
import json
import os
import threading


def path(cfg: dict, base_dir: str) -> str:
    """The request file, cfg["file"] relative to base_dir (the repo) unless absolute."""
    p = os.path.expandvars(os.path.expanduser(str(cfg["file"])))
    return p if os.path.isabs(p) else os.path.join(base_dir, p)


def requested(file: str, pid: int) -> bool:
    """Whether file asks the process with this pid to close. Unreadable or malformed: no."""
    try:
        with open(file, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    pids = data.get("pids") if isinstance(data, dict) else None
    return isinstance(pids, list) and pid in pids


def take(file: str, pid: int) -> bool:
    """requested(), and the file deleted when it was, so the next tray does not read it too."""
    if not requested(file, pid):
        return False
    try:
        os.remove(file)
    except OSError:
        pass
    return True


def watch(file: str, every_s: float, on_request, stop: threading.Event | None = None,
          pid: int | None = None) -> threading.Thread:
    """Poll file every every_s on a daemon thread; call on_request() once when it names pid
    (this process by default), then stop looking."""
    stop = stop or threading.Event()
    me = os.getpid() if pid is None else pid

    def loop():
        while not stop.wait(every_s):
            if take(file, me):
                on_request()
                return

    t = threading.Thread(target=loop, daemon=True, name="stop-request")
    t.start()
    return t
