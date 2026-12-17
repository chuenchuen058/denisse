"""scripts/vault_theme.py against a throwaway fixture vault (DENISSE_VAULT), never the real one."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACCENT = "#a855f7"  # vault_theme.ACCENT; the module runs on import, so it is not imported here


def run(vault, *args):
    return subprocess.run([sys.executable, str(HERE / "vault_theme.py"), *args],
                          env={**os.environ, "DENISSE_VAULT": str(vault)},
                          capture_output=True, text=True, encoding="utf-8")


class VaultTheme(unittest.TestCase):
    def test_dry_run_changes_nothing_and_write_applies(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            obs = vault / ".obsidian"
            (obs / "plugins" / "color-folders-files").mkdir(parents=True)
            (vault / "Atlas").mkdir()
            graph, folders, appearance = (obs / "graph.json", obs / "plugins" /
                                          "color-folders-files" / "data.json", obs / "appearance.json")
            graph.write_text(json.dumps({"colorGroups": []}), encoding="utf-8")
            folders.write_text(json.dumps({"styles": {}}), encoding="utf-8")
            appearance.write_text("{}", encoding="utf-8")

            r = run(vault)
            self.assertEqual(r.returncode, 0, r.stderr)  # its palette asserts (distinct, ink contrast) ran
            self.assertIn("dry run", r.stdout)
            self.assertEqual(json.loads(graph.read_text(encoding="utf-8")), {"colorGroups": []})
            self.assertEqual(json.loads(appearance.read_text(encoding="utf-8")), {})

            r = run(vault, "--write")
            self.assertEqual(r.returncode, 0, r.stderr)
            groups = json.loads(graph.read_text(encoding="utf-8"))["colorGroups"]
            self.assertEqual([g["query"] for g in groups], ['path:"Atlas"'])  # only folders that exist
            styles = json.loads(folders.read_text(encoding="utf-8"))["styles"]
            self.assertEqual(list(styles), ["Atlas"])
            self.assertEqual(json.loads(appearance.read_text(encoding="utf-8"))["accentColor"], ACCENT)


if __name__ == "__main__":
    unittest.main()
