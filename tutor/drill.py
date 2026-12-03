"""Code drills for the computational modules (Chuen, 16 Nov 2026).

    python -m tutor drill MODULE [--week N]           a snippet with one planted bug, or a half-written function
    python -m tutor drill MODULE --submit FILE|-      run his code against the hidden tests, explain failures

The code comes from the module's own Week N folder (.py files and ```python blocks in
notes), cut into functions with ast. The hidden tests are written by the engine as
call/expected pairs and kept only if they pass on the ORIGINAL function; a bug drill is kept
only if the planted version fails one. His code runs ONLY in a fresh temp folder, in a child
python (-I) whose audit hook refuses processes, sockets and file changes outside that folder,
with a timeout. Nothing is executed in the vault or the repo. Every word and limit is
tutor.json "drill".
"""
from __future__ import annotations

import ast
import datetime as dt
import glob
import json
import os
import random
import re
import subprocess
import sys
import tempfile

from . import cards, conf, don, errlog, model, rules
from .conf import CONFIG, Module, Paths

_D = CONFIG["drill"]
_S = _D["say"]


class DrillError(Exception):
    """A drill that cannot be set or run; str() is the line to say."""


# -- the week's code -----------------------------------------------------------------------

def _week_dirs(module: Module, week) -> list:
    pattern = _D["week_glob"].format(week=week) if week else _D["any_week_glob"]
    return [p for p in sorted(glob.glob(os.path.join(glob.escape(module.folder), "**", pattern), recursive=True))
            if os.path.isdir(p)]


def _blocks(text: str) -> list:
    out, cur = [], None
    for line in text.splitlines():
        if cur is None and line.strip().lower().startswith(_D["fence"]):
            cur = []
        elif cur is not None and line.strip().startswith(_D["fence_end"]):
            out.append("\n".join(cur))
            cur = None
        elif cur is not None:
            cur.append(line)
    return out


def code_sources(module: Module, week=None) -> list:
    """[(origin, python source)]: the week's .py files and python blocks of its notes."""
    found = []
    for folder in _week_dirs(module, week):
        for pattern in _D["code_globs"]:
            for path in sorted(glob.glob(os.path.join(glob.escape(folder), "**", pattern), recursive=True)):
                try:
                    with open(path, encoding="utf-8") as f:
                        found.append((os.path.relpath(path, module.folder), f.read()))
                except (OSError, UnicodeDecodeError):
                    continue
        for pattern in _D["note_globs"]:
            for path in sorted(glob.glob(os.path.join(glob.escape(folder), "**", pattern), recursive=True)):
                try:
                    with open(path, encoding="utf-8") as f:
                        blocks = _blocks(f.read())
                except (OSError, UnicodeDecodeError):
                    continue
                found += [(os.path.relpath(path, module.folder), b) for b in blocks]
    return found


def functions(source: str) -> list:
    """[ast.FunctionDef] of the right size, top level, with a return and no decorators."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    out = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.decorator_list:
            continue
        n = node.end_lineno - node.lineno + 1
        if _D["min_lines"] <= n <= _D["max_lines"] and any(isinstance(x, ast.Return) for x in ast.walk(node)):
            out.append(node)
    return out


def _imports(source: str) -> str:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return ""
    lines = source.splitlines()
    return "\n".join("\n".join(lines[n.lineno - 1:n.end_lineno]) for n in tree.body
                     if isinstance(n, (ast.Import, ast.ImportFrom)))


# -- turning a function into a drill --------------------------------------------------------

def plant_bug(source: str, func: ast.FunctionDef, rng: random.Random) -> list:
    """Every way to plant one bug in `func`: [(buggy source of the function, what was done)]."""
    text = ast.get_source_segment(source, func) or ""
    swaps = {m["from"]: m for m in _D["mutations"]}
    sites = []
    for node in ast.walk(func):
        if isinstance(node, ast.BinOp) and type(node.op).__name__ in swaps:
            sites.append(("op", node, swaps[type(node.op).__name__]))
        elif isinstance(node, ast.Compare) and node.ops and type(node.ops[0]).__name__ in swaps:
            sites.append(("cmp", node, swaps[type(node.ops[0]).__name__]))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "range" and len(node.args) == 1:
            sites.append(("range", node, _D["range_mutation"]))
    rng.shuffle(sites)
    out = []
    for kind, node, m in sites:
        clone = ast.parse(text).body[0]
        target = next((n for n in ast.walk(clone) if type(n) is type(node) and
                       (n.lineno, n.col_offset) == (node.lineno - func.lineno + 1, node.col_offset)), None)
        if target is None:
            continue
        if kind == "op":
            target.op = getattr(ast, m["to"])()
        elif kind == "cmp":
            target.ops[0] = getattr(ast, m["to"])()
        else:
            target.args[0] = ast.BinOp(left=target.args[0], op=ast.Sub(), right=ast.Constant(value=1))
        ast.fix_missing_locations(clone)
        out.append((ast.unparse(clone), m["say"]))
    return out


def stub(source: str, func: ast.FunctionDef) -> str:
    """The function with its body removed: signature and docstring kept."""
    text = ast.get_source_segment(source, func) or ""
    clone = ast.parse(text).body[0]
    doc = ast.get_docstring(clone)
    body = ([ast.Expr(ast.Constant(value=doc))] if doc else []) + [ast.parse("# TODO: complete this function\npass").body[0]]
    clone.body = body
    ast.fix_missing_locations(clone)
    return ast.unparse(clone)


# -- the sandbox ----------------------------------------------------------------------------

_RUNNER = r'''
import json, math, os, sys
ROOT = os.path.realpath(os.getcwd())
BLOCKED = tuple(json.loads(os.environ["DRILL_BLOCKED"]))
def _inside(p):
    try:
        return os.path.realpath(os.fspath(p)).startswith(ROOT)
    except Exception:
        return False
def hook(event, args):
    if any(event == b or event.startswith(b + ".") for b in BLOCKED):
        raise RuntimeError("blocked: " + event)
    if event == "open" and len(args) > 1 and args[1] and any(c in str(args[1]) for c in "wax+") and not _inside(args[0]):
        raise RuntimeError("blocked: writing outside the drill folder")
sys.addaudithook(hook)
spec = json.load(open("spec.json", encoding="utf-8"))
ns = {}
out = {"load_error": None, "results": []}
try:
    exec(compile(open("solution.py", encoding="utf-8").read(), "solution.py", "exec"), ns)
except BaseException as exc:
    out["load_error"] = type(exc).__name__ + ": " + str(exc)
if out["load_error"] is None:
    def same(a, b):
        try:
            import numpy as np
            if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
                return bool(np.allclose(a, b, rtol=spec["rel"], atol=spec["abs"]))
        except ImportError:
            pass
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return math.isclose(a, b, rel_tol=spec["rel"], abs_tol=spec["abs"])
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
            return all(same(x, y) for x, y in zip(a, b))
        return a == b
    try:
        import numpy as np
        ns.setdefault("np", np)
    except ImportError:
        pass
    for t in spec["tests"]:
        row = {"call": t["call"], "expected": t["expected"], "ok": False, "got": None, "error": None}
        try:
            want = eval(t["expected"], dict(ns))
            got = eval(t["call"], ns)
            row["got"] = repr(got)
            row["ok"] = same(got, want)
        except BaseException as exc:
            row["error"] = type(exc).__name__ + ": " + str(exc)
        out["results"].append(row)
json.dump(out, open("result.json", "w", encoding="utf-8"))
'''


def run_in_sandbox(code: str, tests: list, timeout_s: float | None = None) -> dict:
    """{load_error, results: [{call, expected, ok, got, error}]} or {timeout: True}. Everything happens
    in a new temp folder; the child python is isolated (-I) and its audit hook refuses what blocked lists."""
    timeout_s = timeout_s or _D["timeout_s"]
    with tempfile.TemporaryDirectory(prefix="don-drill-") as tmp:
        for name, text in (("runner.py", _RUNNER), ("solution.py", code),
                           ("spec.json", json.dumps({"tests": tests, "rel": _D["float_rel_tol"], "abs": _D["float_abs_tol"]}))):
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                f.write(text)
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")}
        env["DRILL_BLOCKED"] = json.dumps(_D["blocked"])
        try:
            subprocess.run([sys.executable, "-I", "runner.py"], cwd=tmp, env=env, timeout=timeout_s,
                           capture_output=True, check=False)
        except subprocess.TimeoutExpired:
            return {"timeout": True}
        try:
            with open(os.path.join(tmp, "result.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {"load_error": "the code stopped before the tests ran", "results": []}


def passed(out: dict) -> bool:
    return not out.get("timeout") and not out.get("load_error") and bool(out.get("results")) \
        and all(r["ok"] for r in out["results"])


# -- setting a drill ------------------------------------------------------------------------

def _ask_tests(module: Module, source: str, calls) -> list:
    c = don.ctx(module)
    system = _D["system"].format(**c)
    user = _D["user"].format(source=source, schema=_D["schema"], min_tests=_D["min_tests"], max_tests=_D["max_tests"], **c)
    data = cards._ask(cards.engine_call(_D["engine"], calls), system, user, _D["schema"])
    return [{"call": str(t["call"]), "expected": str(t["expected"])} for t in (data.get("tests") or [])[:_D["max_tests"] * 2]
            if isinstance(t, dict) and t.get("call") and t.get("expected") is not None]


def state_name(module: Module) -> str:
    return _D["state_file"].format(slug=module.slug)


def set_drill(paths: Paths, module: Module, week=None, calls: dict | None = None, rng=None,
              today: dt.date | None = None) -> dict:
    """Build and keep an open drill. Raises DrillError (a line to say)."""
    today = today or dt.date.today()
    rng = rng or random.Random()
    sources_ = code_sources(module, week)
    wk = f" week {week}" if week else ""
    candidates = [(origin, src, fn) for origin, src in sources_ for fn in functions(src)]
    if not candidates:
        raise DrillError(_S["no_code"].format(module=module.title, week=wk))
    rng.shuffle(candidates)
    for origin, src, fn in candidates[:_D["max_candidates"]]:
        original = ast.get_source_segment(src, fn)
        header = _imports(src)
        full = (header + "\n\n" if header else "") + original
        try:
            tests = _ask_tests(module, original, calls)
        except model.ModelError:
            continue
        out = run_in_sandbox(full, tests)
        good = [t for t, r in zip(tests, out.get("results", [])) if r["ok"]]
        if out.get("timeout") or out.get("load_error") or len(good) < _D["min_tests"]:
            continue
        mode = rng.choice(_D["modes"])
        if mode == "bug":
            for buggy, what in plant_bug(src, fn, rng):
                res = run_in_sandbox((header + "\n\n" if header else "") + buggy, good)
                if not res.get("timeout") and not res.get("load_error") and not all(r["ok"] for r in res.get("results", [])):
                    shown, bug = buggy, what
                    break
            else:
                mode = "complete"
        if mode == "complete":
            shown, bug = stub(src, fn), ""
        item = {"mode": mode, "origin": origin, "week": week, "function": fn.name, "code": shown,
                "header": header, "bug": bug, "tests": good, "date": today.isoformat()}
        data = don.load_json(paths, state_name(module)) or {}
        data.update(module=module.title, code=module.code, open=item, history=data.get("history", []))
        don.save_json(paths, state_name(module), data)
        return item
    raise DrillError(_S["no_drill"].format(module=module.title, week=wk))


def show(item: dict, module: Module, module_arg: str) -> str:
    return _S[item["mode"]].format(module=module.title, origin=item["origin"], code=item["code"], module_arg=module_arg)


# -- running his code ------------------------------------------------------------------------

def check(paths: Paths, module: Module, submitted: str, today: dt.date | None = None, say=print) -> dict:
    """Run his code against the open drill's hidden tests (in a temp folder) and explain. Returns
    {passed, failures, touched}. Raises DrillError when no drill is open."""
    today = today or dt.date.today()
    data = don.load_json(paths, state_name(module)) or {}
    item = data.get("open")
    if not item:
        raise DrillError(_S["no_open"].format(module=module.title, module_arg=module.title))
    code = (item["header"] + "\n\n" if item.get("header") and item["header"] not in submitted else "") + submitted
    out = run_in_sandbox(code, item["tests"])
    failures = []
    if out.get("timeout"):
        say(_S["timeout"].format(seconds=_D["timeout_s"]))
        failures.append(_S["timeout"].format(seconds=_D["timeout_s"]))
    elif out.get("load_error"):
        say(_S["fail_load"].format(error=out["load_error"]))
        failures.append(_S["fail_load"].format(error=out["load_error"]))
    else:
        bad = [r for r in out["results"] if not r["ok"]]
        if not bad:
            say(_S["pass"].format(n=len(out["results"])))
        else:
            say(_S["fail"].format(failed=len(bad), n=len(out["results"])))
            for r in bad:
                line = (_S["fail_error"].format(call=r["call"], error=r["error"]) if r["error"]
                        else _S["fail_line"].format(call=r["call"], got=r["got"], expected=r["expected"]))
                say(line)
                failures.append(line.strip())
    ok = passed(out)
    touched = []
    if not ok:
        if item.get("bug"):
            say(_S["reveal"].format(bug=item["bug"]))
        say(_S["kept_open"])
        e = errlog.add(paths, module, [{"source": "drill", "label": item["function"], "week": item.get("week"),
                                         "text": CONFIG["errors"]["drill_entry"].format(origin=item["origin"], what=f)}
                                        for f in failures], today)
        if e:
            touched.append(e)
            say(_S["logged"].format(n=len(failures)))
    else:
        data["open"] = None
        data["history"] = (data.get("history", []) + [{"date": today.isoformat(), "function": item["function"],
                                                      "mode": item["mode"], "origin": item["origin"]}])[-_D["history_keep"]:]
        touched.append(don.save_json(paths, state_name(module), data))
    return {"passed": ok, "failures": failures, "touched": touched}


def run_cli(paths: Paths, module_text: str, week=None, submit=None, calls=None, say=print, stdin=None) -> int:
    modules = conf.modules(paths)
    module = conf.find_module(module_text, modules) if module_text else None
    if module is None:
        say(_S["no_module"].format(text=module_text or ""))
        return 1
    try:
        if submit:
            if submit == "-":
                code = (stdin or sys.stdin).read()
            else:
                try:
                    with open(submit, encoding="utf-8") as f:
                        code = f.read()
                except OSError:
                    say(_S["no_file"].format(path=submit))
                    return 1
            result = check(paths, module, code, say=say)
            don.commit(paths, result["touched"], "drill", module, say=lambda *_a: None)
            rules.handoff(paths, "drill", module=module.title, outcome="pass" if result["passed"] else "fail")
            return 0 if result["passed"] else 1
        item = set_drill(paths, module, week, calls)
    except DrillError as exc:
        say(str(exc))
        return 1
    say(show(item, module, module.title))
    return 0
