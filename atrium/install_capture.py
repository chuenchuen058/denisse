# Adds the Atrium capture hook to Claude Code's user settings (atrium/config.json "hook";
# shipped: ~/.claude/settings.json). Backs the file up, keeps every existing key, and only
# adds the configured hook entries (shipped: Stop, PreCompact, SessionEnd) if they aren't
# there yet. Safe to run twice.
import json, os, shutil, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import settings  # noqa: E402  (the repo root, found from this file)
from atrium import conf  # noqa: E402
c = conf.section("hook")
s = Path(settings.home()) / c["settings_file"]
data = json.loads(s.read_text(encoding="utf-8-sig")) if s.exists() else {}
if s.exists():
    shutil.copyfile(s, str(s) + time.strftime(c["backup_suffix"]))
# Forward slashes and no `cd`: Claude Code on Windows may run hooks through Git Bash,
# where `cd /d` fails silently (found 2 Nov 2026).
repo = Path(settings.repo()).as_posix()
cmd = c["command"].format(repo=repo)
hooks = data.setdefault("hooks", {})
for ev, matcher in c["events"].items():
    lst = hooks.setdefault(ev, [])
    for group in lst.copy():
        entries = group.get("hooks", [])
        if entries:
            entries[:] = [h for h in entries if c["legacy_marker"] not in h.get("command", "")]
            if not entries:
                lst.remove(group)
    if not any(c["marker"] in h.get("command", "") for e in lst for h in e.get("hooks", [])):
        lst.append({"matcher": matcher, "hooks": [{"type": "command", "command": cmd, "timeout": c["timeout"]}]})
s.parent.mkdir(parents=True, exist_ok=True)
tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=s.parent, delete=False)
try:
    with tmp:
        json.dump(data, tmp, indent=2)
    os.replace(tmp.name, s)
finally:
    Path(tmp.name).unlink(missing_ok=True)
print("hooks now:", {k: len(v) for k, v in data["hooks"].items()}, "| other keys kept:", [k for k in data if k != "hooks"])
