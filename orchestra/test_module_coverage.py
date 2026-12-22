"""Every orchestra/*.py module must be imported by at least one test file.

The runner merges code on the strength of the test gate, so a module no test
imports can change without anything noticing. Add a test, or (rarely) an entry
to UNTESTED with the reason.

    .venv\\Scripts\\python.exe -m unittest orchestra.test_module_coverage -v
"""
import ast
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = "orchestra"
# Where test files live, relative to the repo root.
TEST_DIRS = ("orchestra", "scripts", "tests")

# module name -> why no test imports it. Keep it short; shrink it, never grow it.
UNTESTED = {}


def modules(package_dir):
    """Non-test modules in a package folder (test_*, __init__ and __main__ excluded)."""
    return sorted(p.stem for p in Path(package_dir).glob("*.py")
                  if not p.name.startswith("test_") and p.stem not in ("__init__", "__main__"))


def imported_names(path, package=PACKAGE):
    """Module names a file imports from the package, whether as `import m` (the tests put
    orchestra/ on sys.path), `import orchestra.m`, `from orchestra import m` or
    importlib.import_module("orchestra.m"). A name imported from some other package
    (`from datetime import time`) does not count."""
    names = set()

    def add(dotted):
        parts = dotted.split(".")
        names.add(parts[1] if parts[0] == package and len(parts) > 1 else parts[0])

    for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            add(node.module or "")
            if node.level or node.module == package:
                names.update(alias.name for alias in node.names)
        elif (isinstance(node, ast.Call) and node.args
              and getattr(node.func, "attr", getattr(node.func, "id", "")) == "import_module"
              and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            add(node.args[0].value)
    return names


def untested(root, package=PACKAGE, test_dirs=TEST_DIRS):
    """Modules of root/package that no root/<test_dirs>/test_*.py imports."""
    root = Path(root)
    seen = set()
    for d in test_dirs:
        for test in (root / d).glob("test_*.py"):
            seen |= imported_names(test, package)
    return [m for m in modules(root / package) if m not in seen]


# Subpackages whose modules each need a test that imports them.
SUBPACKAGES = ("exams", "local_team")


def imported_submodules(path, package):
    """Names a file imports from `orchestra.<package>`: `from orchestra.<package> import m`,
    `from orchestra.<package>.m import x`, `import orchestra.<package>.m`, or a relative
    `from . import m` / `from .m import x`."""
    prefix = f"{PACKAGE}.{package}"
    names = set()
    for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(prefix + "."):
                    names.add(alias.name[len(prefix) + 1:].split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == prefix or (node.level and not mod):
                names.update(alias.name for alias in node.names)
            elif mod.startswith(prefix + "."):
                names.add(mod[len(prefix) + 1:].split(".")[0])
            elif node.level and mod:
                names.add(mod.split(".")[0])
    return names


def untested_in_subpackage(root, package, test_dirs=TEST_DIRS):
    """Modules of root/orchestra/<package> that no test file imports."""
    root = Path(root)
    seen = set()
    for d in test_dirs:
        for test in (root / d).rglob("test_*.py"):
            seen |= imported_submodules(test, package)
    return [m for m in modules(root / PACKAGE / package) if m not in seen]


class ModuleCoverageTest(unittest.TestCase):
    def test_every_subpackage_module_is_imported_by_a_test(self):
        for package in SUBPACKAGES:
            with self.subTest(package=package):
                missing = untested_in_subpackage(REPO, package)
                self.assertEqual(missing, [], f"no test file imports orchestra.{package}.{missing}. "
                                              "Add a test for the new module.")

    def test_every_module_is_imported_by_a_test(self):
        missing = sorted(set(untested(REPO)) - set(UNTESTED))
        self.assertEqual(missing, [], f"no test file imports: {missing}. Add a test, "
                                      "or an entry to UNTESTED with the reason.")

    def test_allowlist_has_no_stale_entries(self):
        real = set(modules(REPO / PACKAGE))
        now_untested = set(untested(REPO))
        for name, reason in UNTESTED.items():
            self.assertIn(name, real, f"{name} no longer exists; remove it from UNTESTED")
            self.assertIn(name, now_untested, f"{name} is tested now; remove it from UNTESTED")
            self.assertTrue(reason.strip(), f"{name} needs a reason")


class ScannerTest(unittest.TestCase):
    """The scan itself, on a throwaway tree."""

    def make_tree(self, tmp, tests):
        root = Path(tmp)
        (root / PACKAGE).mkdir()
        for name in ("alpha", "beta", "__init__", "test_alpha"):
            (root / PACKAGE / f"{name}.py").write_text("", encoding="utf-8")
        (root / PACKAGE / "test_alpha.py").write_text(tests, encoding="utf-8")
        return root

    def test_new_untested_module_fails_the_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_tree(tmp, "from orchestra import alpha\n")
            self.assertEqual(untested(root), ["beta"])

    def test_each_import_form_counts(self):
        forms = ["import orchestra.beta", "from orchestra import beta", "from orchestra.beta import x",
                 "import beta", "from beta import x",
                 "import importlib\nimportlib.import_module('orchestra.beta')"]
        for form in forms:
            with self.subTest(form=form), tempfile.TemporaryDirectory() as tmp:
                root = self.make_tree(tmp, "import alpha\n" + form + "\n")
                self.assertEqual(untested(root), [])

    def test_a_mention_in_a_string_or_comment_is_not_an_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_tree(tmp, "import alpha\n# beta\nX = 'beta'\n")
            self.assertEqual(untested(root), ["beta"])

    def test_subpackage_scan_flags_an_untested_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / PACKAGE / "sub"
            sub.mkdir(parents=True)
            for name in ("one", "two", "three", "four"):
                (sub / f"{name}.py").write_text("", encoding="utf-8")
            (sub / "test_x.py").write_text(
                "from orchestra.sub import one\n"
                "from orchestra.sub.two import y\n"
                "import orchestra.sub.three\n", encoding="utf-8")
            self.assertEqual(untested_in_subpackage(tmp, "sub", ("orchestra",)), ["four"])


if __name__ == "__main__":
    unittest.main()
