"""Rule 0 guard: fails when a git-tracked non-test module hardcodes a value.

    .venv\\Scripts\\python.exe scripts\\test_rule0.py
AGENTS.md Rule 0 says values live in config/data files. Agents kept adding
literals that rule forbids, so this walks every tracked non-test .py file with
`ast` and reports, in code only (docstrings and comments are not scanned):
local paths, email addresses and LLM model names in string literals; numeric
constants given to setting-like names or keywords; and lists of 4+ short
lowercase phrases. What counts, what is skipped and the allowlist all live in
test_rule0.json, not here. An allowlist entry is {file, fragment, reason}:
`fragment` must appear in the source line of the site.
"""
import ast
from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
HINT = "move it to config, or allowlist it with a reason"


def tracked_files():
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--", "*.py"], cwd=ROOT, check=True,
                             capture_output=True, text=True, encoding="utf-8").stdout
        names = [n for n in out.split("\0") if n]
    except (OSError, subprocess.CalledProcessError):
        names = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*.py")
                 if not {".git", ".venv", "venv", "__pycache__"} & set(p.parts)]
    return [n for n in sorted(names)
            if not any(fnmatchcase(n, g) or fnmatchcase(Path(n).name, g) for g in POLICY["skip_globs"])
            and (ROOT / n).is_file()]


def number(node):
    """The value of a numeric literal or constant arithmetic on literals, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
            and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = number(node.operand)
        return None if v is None else (-v if isinstance(node.op, ast.USub) else v)
    if isinstance(node, ast.BinOp):
        a, b = number(node.left), number(node.right)
        if a is None or b is None:
            return None
        try:
            return {ast.Add: a + b, ast.Sub: a - b, ast.Mult: a * b}.get(type(node.op))
        except Exception:
            return None
    return None


def target_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def scan(source, name="<src>"):
    """[(line, what)] for every site in `source` that breaks Rule 0, before the allowlist."""
    tree = ast.parse(source, name)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    strings = {k: re.compile(v) for k, v in POLICY["string_patterns"].items()}
    setting = re.compile(POLICY["setting_name_pattern"])
    allowed = set(POLICY["allowed_numbers"])
    phrase = POLICY["phrase_list"]
    item_re = re.compile(phrase["item_pattern"])
    found = []

    def check_setting(name_, value_node, line):
        v = number(value_node)
        if name_ and v is not None and v not in allowed and setting.search(name_):
            found.append((line, f"numeric constant {v} for setting-like name '{name_}'"))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            for kind, rx in strings.items():
                if rx.search(node.value):
                    found.append((node.lineno, f"{kind} in string literal {node.value[:60]!r}"))
                    break
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                check_setting(target_name(t), node.value, node.lineno)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and getattr(node, "value", None) is not None:
            check_setting(target_name(node.target), node.value, node.lineno)
        elif isinstance(node, ast.keyword) and node.arg:
            check_setting(node.arg, node.value, node.value.lineno)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = node.args
            pos = a.posonlyargs + a.args
            for arg, d in zip(pos[len(pos) - len(a.defaults):], a.defaults):
                check_setting(arg.arg, d, d.lineno)
            for arg, d in zip(a.kwonlyargs, a.kw_defaults):
                if d is not None:
                    check_setting(arg.arg, d, d.lineno)
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)) and len(node.elts) >= phrase["min_items"]:
            if all(isinstance(e, ast.Constant) and isinstance(e.value, str)
                   and len(e.value) <= phrase["max_item_length"] and item_re.match(e.value)
                   for e in node.elts):
                found.append((node.lineno, f"fixed phrase list of {len(node.elts)} items"))
    return sorted(set(found))


def allowed(rel, line_text):
    return any(e["file"] == rel and e["fragment"] in line_text for e in POLICY["allowlist"])


def violations():
    out, used = [], set()
    for rel in tracked_files():
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        try:
            sites = scan(text, rel)
        except SyntaxError as e:
            out.append(f"{rel}:{e.lineno}: does not parse, so Rule 0 was not checked")
            continue
        lines = text.splitlines()
        for line, what in sites:
            src = lines[line - 1] if line <= len(lines) else ""
            hit = [i for i, e in enumerate(POLICY["allowlist"]) if e["file"] == rel and e["fragment"] in src]
            if hit:
                used.update(hit)
                continue
            out.append(f"{rel}:{line}: {what} -- {HINT}")
    return out, [e for i, e in enumerate(POLICY["allowlist"]) if i not in used]


class Rule0(unittest.TestCase):
    def test_allowlist_entries_are_complete(self):
        for e in POLICY["allowlist"]:
            self.assertTrue(e.get("file") and e.get("fragment") and e.get("reason"), e)

    def test_no_new_hardcoded_values(self):
        out, stale = violations()
        for e in stale:
            print(f"note: allowlist entry no longer matches anything: {e['file']} {e['fragment']!r}")
        self.assertEqual(out, [], "\n" + "\n".join(out))

    def test_detects_each_kind(self):
        src = ('A = "C:\\\\Users\\\\x"\nB = "a@b.co"\nC = "llama3.1:8b"\n'
               'f(timeout=37)\nD = ["one", "two", "three", "four"]\nmax_n = 99\n'
               'def g(wait_s=5): "doc llama3 C:\\\\Users"\n')
        got = [w for _, w in scan(src)]
        for needle in ("local path", "email", "model name", "'timeout'", "phrase list", "'max_n'", "'wait_s'"):
            self.assertTrue(any(needle in w for w in got), (needle, got))
        self.assertEqual(len(got), 7, got)

    def test_ignores_small_numbers_and_docstrings(self):
        self.assertEqual(scan('"""llama3:8b C:\\\\Users"""\nf(timeout=1, retries=0, port=-1)\nsize = 2\n'), [])


if __name__ == "__main__":
    unittest.main()
