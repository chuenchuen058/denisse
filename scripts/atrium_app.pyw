"""Atrium hub as an app (Chuen, 12 Nov 2026: "an app for my hub so it stays live all the time").

Double-click (or a desktop shortcut to `pythonw scripts\atrium_app.pyw`):
  1. if `python -m atrium live` isn't answering, start it hidden (it died with the
     11 Nov 18:47 restart and nothing brought it back);
  2. open the page in its own app window (Edge/Chrome --app), not a browser tab.
The probe and the hidden start are atrium/live_probe.py, the ones Orchestra's runner uses on
its tick (orchestra/runner.py atrium_live_step). Host, port and the browsers to try come from
atrium/config.json ("live", "app"); nothing is hardcoded here.
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # a shortcut's working directory is anywhere
from atrium import conf, live_probe  # noqa: E402


def browser(app):
    for cand in app.get("browsers", []):
        path = os.path.expandvars(cand)
        found = path if os.path.isfile(path) else shutil.which(path)
        if found:
            return found
    return None


def main():
    app = conf.load().get("app", {})
    timeout = app.get("probe_timeout_s")  # None: the probe's own ("live" -> "probe" timeout_s)
    if not live_probe.answering(timeout):
        if not live_probe.listening(timeout):  # a hub that is up but slow is waited for, not doubled
            live_probe.start_hidden()
        deadline = time.time() + app.get("start_wait_s", 20)
        while time.time() < deadline and not live_probe.answering(timeout):
            time.sleep(0.5)
    page = live_probe.url()
    exe = browser(app)
    if exe:
        subprocess.Popen([exe, f"--app={page}"] + list(app.get("browser_args", [])))
    else:
        os.startfile(page)


if __name__ == "__main__":
    main()
