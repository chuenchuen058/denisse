"""guard.py extra write roots (config lane_extra_write_roots, e.g. the Obsidian vault; Chuen, 16 Dec 2026).

    .venv\\Scripts\\python.exe -m unittest orchestra.test_guard_extra_roots -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "hooks"))
import guard  # noqa: E402


class ExtraRootsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.wt = self.tmp / "wt"
        self.main = self.tmp / "main"
        self.vault = self.tmp / "vault"
        for d in (self.wt, self.main, self.vault / ".obsidian", self.vault / "Atlas"):
            d.mkdir(parents=True)

    def write(self, path, env):
        with mock.patch.dict(os.environ, env, clear=False):
            return guard.decide({"tool_name": "Write", "tool_input": {"file_path": str(path)}, "cwd": str(self.wt)},
                                str(self.wt), str(self.main))

    def env(self, roots=None, deny=None):
        return {"ORCHESTRA_WRITABLE": os.pathsep.join(map(str, roots or [])),
                "ORCHESTRA_WRITABLE_DENY": os.pathsep.join(deny or [])}

    def test_vault_write_allowed_when_configured(self):
        self.assertIsNone(self.write(self.vault / "Atlas" / "Links.md", self.env([self.vault], [".obsidian"])))

    def test_vault_write_denied_without_config(self):
        self.assertIn("outside", self.write(self.vault / "Atlas" / "Links.md", self.env()))

    def test_denied_part_inside_root(self):
        why = self.write(self.vault / ".obsidian" / "workspace.json", self.env([self.vault], [".obsidian"]))
        self.assertIn(".obsidian", why)

    def test_main_checkout_still_denied(self):
        self.assertIn("outside", self.write(self.main / "x.py", self.env([self.vault])))

    def test_worktree_still_allowed(self):
        self.assertIsNone(self.write(self.wt / "x.py", self.env([self.vault])))

    def test_control_file_in_root_still_denied(self):
        why = self.write(self.vault / ".review" / "campaign.json", self.env([self.vault]))
        self.assertIn("campaign control", why)


if __name__ == "__main__":
    unittest.main()
