"""Run the whole offline test suite: every test_*.py in the repo, in parallel.

    .venv\\Scripts\\python.exe scripts\\run_checks.py           # everything
    .venv\\Scripts\\python.exe scripts\\run_checks.py --fast    # skip "slow" modules
    .venv\\Scripts\\python.exe scripts\\run_checks.py invest    # only paths containing "invest"

No Ollama, microphone, network or API keys are used. Each module runs in its
own process with a temp vault (DENISSE_VAULT) and rules file, and
scripts/checks_sandbox/sitecustomize.py refuses -- and fails the module for --
any access to Chuen's real vault or memory folders and any network connection
(Ollama included). A test that needs one of those must skip with a reason.

Markers, put on a line of their own in a test module:

    # checks: slow                      skipped by --fast
    # checks: desktop <what it opens>   opens real windows on the desktop; run only with
                                        --desktop (never from Orchestra's unattended runs:
                                        Chuen, 11 Nov 2026, 'dead bubble' popups on a loop)
    # checks: quarantine <reason>       never run; listed with its reason

Exit status is non-zero if any module fails, times out or tries the guard.
Real-model evals (eval/run_eval.py) and the healthcheck stay separate.
"""
import argparse
from html import escape
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
SANDBOX_SITE = ROOT / "scripts" / "checks_sandbox"
# seconds per module. orchestra/test_runner.py takes ~3 min alone on a laptop on battery
# (5 Nov 2026), so 150 s killed it there while CI passed; RUN_CHECKS_TIMEOUT_S overrides.
TIMEOUT = int(os.environ.get("RUN_CHECKS_TIMEOUT_S") or 420)
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", "models", "memory"}
# Set for every module by a run without --fast. A test too slow for a plain
# `unittest discover` gate (orchestra's soak) skips unless it is set.
SLOW_ENV = "RUN_CHECKS_SLOW"
CONFIG = json.loads((ROOT / "scripts" / "run_checks.json").read_text(encoding="utf-8"))
CEILING_ENV = "RUN_CHECKS_MODULE_CEILING_S"
RETRIES_ENV = "RUN_CHECKS_RETRIES"  # --retries default; CI sets it so a load-only flake doesn't email Chuen
MARKER = re.compile(r"^#\s*checks:\s*(slow|quarantine|desktop)\b[ \t]*(.*)$", re.M)
HOME = Path(os.path.expanduser("~"))
# Never touched by a test: the real vault, Claude's memory, and the tray's
# memory folders (this checkout's, and the main checkout's when this is a
# worktree of it).
FORBIDDEN = [HOME / "OneDrive - King's College London" / "Denisse",
             HOME / ".claude", ROOT / "memory", HOME / "GitHub" / "denisse" / "memory"]


def discover(root=ROOT):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        found += [Path(dirpath) / f for f in sorted(filenames)
                  if f.startswith("test_") and f.endswith(".py")]
    return found


def command(path):
    """Modules inside a top-level package (atrium, learner) import their
    package by name, so they run with -m from the repo root; the rest are
    scripts (orchestra/ has no __init__.py, so orchestra/exams is too)."""
    parts = [path.stem]
    d = path.parent
    while (d / "__init__.py").exists() and d != ROOT:
        parts.insert(0, d.name)
        d = d.parent
    if len(parts) > 1 and d == ROOT:
        return [sys.executable, "-m", ".".join(parts)]
    return [sys.executable, str(path)]


def markers(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    return {kind: reason.strip() for kind, reason in MARKER.findall(text)}


def summary_line(out):
    """The module's own verdict: unittest's last line or a check script's tally."""
    ran = re.findall(r"^Ran (\d+) tests?", out, re.M)
    verdict = re.findall(r"^(OK|FAILED|NO TESTS RAN)\b.*$", out, re.M)
    if ran:
        line = f"{ran[-1]} tests"
        tail = re.findall(r"^(?:OK|FAILED|NO TESTS RAN)\b(.*)$", out, re.M)
        extra = tail[-1].strip() if tail else ""
        return f"{line} {verdict[-1] if verdict else ''} {extra}".strip()
    tally = re.findall(r"^.*\b\d+/\d+\b.*(?:passed|ok|OK).*$", out, re.M)
    if tally:
        return tally[-1].strip()[:60]
    lines = [l for l in out.strip().splitlines() if l.strip()]
    return lines[-1].strip()[:60] if lines else ""


def test_count(out):
    """Read unittest's count or the custom scripts' passed/total tally."""
    ran = re.findall(r"^Ran (\d+) tests?\b", out, re.M)
    if ran:
        return int(ran[-1])
    tally = re.findall(r"^.*\b\d+/(\d+)\b.*(?:passed|ok|OK).*$", out, re.M)
    return int(tally[-1]) if tally else None


def failed_line(rows):
    """The last line of a red run: which modules did not pass, and how. Orchestra's runner
    keeps only the last lines of a gate's output for its park reason and STATE_NOW, and the
    table above is sorted by name, so without this the reason quoted a passing module and
    the count, never the module that failed (4 tasks parked that way on 9 Nov 2026)."""
    bad = [f"{r['suite']} ({r['status']})" for r in rows if not r["passed"]]
    return "not passed: " + ", ".join(bad) if bad else ""


def github_summary(rows):
    """Append a failures-first summary when running inside GitHub Actions."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    ordered = sorted(rows, key=lambda r: (r["passed"], r["suite"]))
    lines = ["", "## Offline regression checks", "",
             "| Module | Result | Seconds | Test count |",
             "| --- | --- | ---: | ---: |"]
    for row in ordered:
        suite = escape(row["suite"]).replace("|", "&#124;")
        count = test_count(row.get("output", ""))
        lines.append(f"| <code>{suite}</code> | {row['status']} | {row['seconds']:.1f} | "
                     f"{count if count is not None else '-'} |")
    lines += ["", "Test count is `-` when the module did not report a count (including skipped modules).", ""]
    for row in ordered:
        if row["passed"]:
            continue
        excerpt = "\n".join(row.get("output", "").splitlines()[:20])
        lines += ["<details>", f"<summary>{escape(row['suite'])} — {row['status']} (first 20 lines)</summary>",
                  "", f"<pre>{escape(excerpt or '(no output captured)')}</pre>", "", "</details>", ""]
    with Path(path).open("a", encoding="utf-8") as summary:
        summary.write("\n".join(lines) + "\n")


def run_one(path, env, guard_dir):
    rel = path.relative_to(ROOT).as_posix()
    log = guard_dir / (rel.replace("/", "__") + ".guard")
    started = time.monotonic()
    try:
        run = subprocess.run(command(path), cwd=ROOT, env={**env, "DENISSE_CHECKS_GUARD": str(log)},
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=TIMEOUT,
                             stdin=subprocess.DEVNULL)
        out, code = (run.stdout or "") + (run.stderr or ""), run.returncode
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")) \
            + f"\n[run_checks] killed after {TIMEOUT}s\n"
        code = 124
    seconds = round(time.monotonic() - started, 1)
    refusals = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    if code == 124:
        status = "TIMEOUT"
    elif refusals:
        status = "GUARD"
    else:
        status = "PASS" if code == 0 else "FAIL"
    detail = summary_line(out)
    if refusals:
        detail = f"{len(refusals)} refused: {refusals[0][:70]}"
    return {"suite": rel, "status": status, "passed": status == "PASS", "exit_code": code,
            "seconds": seconds, "detail": detail, "output": out, "refusals": refusals}



def quiet_hard_errors() -> None:
    """Windows only: no "git.exe - Application Error (0xc0000142)" pop-ups from the many child
    processes this starts (tests, gates, lanes). The error mode is inherited by every child, so a
    child that fails to start (Windows ran short of desktop heap under load) just exits with an
    error code the caller already handles, instead of opening a dialog Chuen has to click (13 Nov 2026)."""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
        k.SetErrorMode(k.SetErrorMode(0) | 0x0001 | 0x0002 | 0x8000)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("only", nargs="*", help="run only modules whose path contains one of these")
    parser.add_argument("--fast", action="store_true", help="skip modules marked '# checks: slow'")
    parser.add_argument("--desktop", action="store_true",
                        help="also run modules marked '# checks: desktop' (they open real windows)")
    parser.add_argument("--jobs", "-j", type=int, default=min(8, os.cpu_count() or 2))
    parser.add_argument("--verbose", "-v", action="store_true", help="print every module's output")
    parser.add_argument("--report", type=Path, help="optional JSON summary, without transcripts")
    parser.add_argument("--retries", type=int, default=int(os.environ.get(RETRIES_ENV) or 0),
                        help="re-run a failed module alone up to N times; passing then counts as FLAKY "
                             f"(still listed). Default ${RETRIES_ENV} or 0")
    return parser


def skipped_row(rel, status, detail):
    return {"suite": rel, "status": status, "passed": True, "exit_code": None,
            "seconds": 0.0, "detail": detail}


def select_modules(args, paths):
    """Split paths into (rows for modules that are not run, paths to run)."""
    rows, todo = [], []
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        if args.only and not any(o.replace("\\", "/") in rel for o in args.only):
            continue
        mark = markers(path)
        if "quarantine" in mark:
            rows.append(skipped_row(rel, "QUARANTINED", mark["quarantine"] or "(no reason given)"))
        elif "desktop" in mark and not args.desktop:
            rows.append(skipped_row(rel, "SKIP-DESKTOP", "opens real windows; run with --desktop"))
        elif args.fast and "slow" in mark:
            rows.append(skipped_row(rel, "SKIP-SLOW", "marked slow; run without --fast"))
        else:
            todo.append(path)
    return rows, todo


def build_env(sandbox, fast):
    """The environment every module runs in: temp vault and rules, no keys, no real hosts."""
    (sandbox / "vault").mkdir()
    (sandbox / "guard").mkdir()
    rules = sandbox / "rules.json"
    rules.write_text("{}", encoding="utf-8")
    pythonpath = os.pathsep.join([str(SANDBOX_SITE)] + (
        [os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []))
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": pythonpath,
           "DENISSE_CHECKS_FORBID": os.pathsep.join(str(p) for p in FORBIDDEN),
           "DENISSE_VAULT": str(sandbox / "vault"), "DENISSE_RULES_FILE": str(rules),
           "DENISSE_REPLY_PREFERENCES": str(sandbox / "reply_preferences.json"),
           "DENISSE_TOOL_ROUTER": "1", "DENISSE_SKILLS_CORE": "1",
           "DENISSE_INSTINCTS": "1", "DENISSE_VAULT_SEARCH": "1",
           "DENISSE_STYLE_EXAMPLES": "1", "INWORLD_API_KEY": "",
           "SPOTIFY_CLIENT_ID": "", "SPOTIFY_CLIENT_SECRET": "",
           "OLLAMA_HOST": "http://127.0.0.1:11434"}
    env.pop("DENISSE_CHECKS_GUARD_MODE", None)
    if not fast:  # a full run also runs the tests that skip themselves unless asked
        env[SLOW_ENV] = "1"
    # A GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE inherited from a hook or a lane session makes
    # any git a test runs (fixture or code under test) act on that repo -- on 9 Nov 2026 the
    # real one. Fixtures also go through testing_git.hermetic_git; this covers the rest.
    for k in [k for k in env if k.upper().startswith("GIT_")]:
        del env[k]
    return env


def run_all(todo, env, guard_dir, args, rows):
    with ThreadPoolExecutor(max(1, args.jobs)) as pool:
        futures = [pool.submit(run_one, p, env, guard_dir) for p in todo]
        for f in futures:
            r = f.result()
            rows.append(r)
            if args.verbose or not r["passed"]:
                print(f"\n--- {r['suite']} ({r['status']}, exit {r['exit_code']}) ---", flush=True)
                print(r["output"].rstrip()[-6000:], flush=True)
                for line in r["refusals"]:
                    print(f"[guard] {line}", flush=True)


def retry_failed(rows, env, guard_dir, retries):
    """A module that fails while 8 others load the machine is re-run alone (17 Dec 2026: four
    timing tests failed on CI only under load, each failure emailing Chuen). Passing alone
    is reported as FLAKY, never hidden; failing every time stays a FAIL."""
    for _ in range(max(0, retries)):
        again = [r for r in rows if not r["passed"] and r["status"] != "TIMEOUT"]
        if not again:
            break
        for old in again:
            print(f"\n[run_checks] re-running {old['suite']} alone", flush=True)
            r = run_one(ROOT / old["suite"], env, guard_dir)
            if r["passed"]:
                r["status"], r["detail"] = "FLAKY", f"failed under load ({old['detail']}), passed alone"
                rows[rows.index(old)] = r
            else:
                print(r["output"].rstrip()[-3000:], flush=True)


def print_table(rows, wall, jobs):
    width = max(len(r["suite"]) for r in rows)
    print(f"\n{'module':<{width}}  {'result':<11} {'secs':>6}  detail")
    print(f"{'-' * width}  {'-' * 11} {'-' * 6}  {'-' * 30}")
    for r in rows:
        print(f"{r['suite']:<{width}}  {r['status']:<11} {r['seconds']:>6.1f}  {r['detail']}")
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"\n{len(rows)} modules: " + ", ".join(f"{n} {k.lower()}" for k, n in sorted(counts.items()))
          + f" -- {wall}s wall, {jobs} at a time", flush=True)
    line = failed_line(rows)
    if line:
        print(line, flush=True)


def ceiling_seconds():
    return float(os.environ.get(CEILING_ENV) or CONFIG["module_ceiling_seconds"])


def slowest_lines(rows, shown=None, ceiling=None):
    """(lines, over): the slowest modules that ran, and those over the ceiling. A suite that
    quietly grows slow is caught here (the 3-minute orchestra goal was missed unnoticed)."""
    shown = CONFIG["slowest_shown"] if shown is None else shown
    ceiling = ceiling_seconds() if ceiling is None else ceiling
    ran = sorted((r for r in rows if r["exit_code"] is not None), key=lambda r: -r["seconds"])
    lines = [f"slowest {min(shown, len(ran))} modules:"] + [
        f"  {r['seconds']:>6.1f}s  {r['suite']}" for r in ran[:shown]]
    return lines, [r for r in ran if r["seconds"] > ceiling]


def retime_over(rows, over, env, guard_dir, ceiling=None):
    """Re-run each over-ceiling module alone; only one still over the ceiling alone stays over.
    Why (22 Dec 2026): about 20 lane branches parked as FAIL with every module passing; the only
    cause was a `too slow:` line, measured while --jobs modules loaded the laptop at once.
    A module that is fast alone is load, not a slow suite; it is listed, never hidden."""
    ceiling = ceiling_seconds() if ceiling is None else ceiling
    still = []
    for old in over:
        print(f"\n[run_checks] re-timing {old['suite']} alone ({old['seconds']}s under load)", flush=True)
        r = run_one(ROOT / old["suite"], env, guard_dir)
        if not r["passed"]:
            rows[rows.index(old)] = r
        elif r["seconds"] > ceiling:
            still.append(old)
        else:
            old["detail"] = (old.get("detail") or "") + f" [{old['seconds']}s under load, {r['seconds']}s alone]"
    return still


def write_report(path, rows, fast, wall):
    report = {"kind": "offline-regressions", "python": sys.version.split()[0],
              "platform": sys.platform, "fast": fast, "wall_seconds": wall,
              "passed_suites": sum(r["status"] == "PASS" for r in rows),
              "total_suites": len(rows),
              "results": [{k: v for k, v in r.items() if k not in ("output",)} for r in rows]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main():
    quiet_hard_errors()
    parser = build_parser()
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("these suites import the Windows desktop modules; use Python 3.12 on Windows")

    rows, todo = select_modules(args, discover())
    if not todo:
        print("run_checks: no test modules selected -- that is not a pass", flush=True)
        return 1

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="denisse-checks-") as tmp:
        sandbox = Path(tmp)
        env = build_env(sandbox, args.fast)
        run_all(todo, env, sandbox / "guard", args, rows)
        retry_failed(rows, env, sandbox / "guard", args.retries)
        lines, over = slowest_lines(rows)
        if args.fast and over and args.jobs > 1:
            over = retime_over(rows, over, env, sandbox / "guard")
    wall = round(time.monotonic() - started, 1)

    rows.sort(key=lambda r: r["suite"])
    lines, _ = slowest_lines(rows)
    print(os.linesep + os.linesep.join(lines), flush=True)
    if over:
        names = ", ".join(f"{r['suite']} ({r['seconds']}s)" for r in over)
        print(f"{'too slow' if args.fast else 'over the ceiling (warning, not --fast)'}: "
              f"{names}; ceiling {ceiling_seconds():g}s (scripts/run_checks.json)", flush=True)
    print_table(rows, wall, args.jobs)
    github_summary(rows)
    if args.report:
        write_report(args.report, rows, args.fast, wall)
    return 1 if any(not r["passed"] for r in rows) or (args.fast and over) else 0


if __name__ == "__main__":
    raise SystemExit(main())
