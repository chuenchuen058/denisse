"""portfolio/build.py against a temp vault.

    .venv\\Scripts\\python.exe portfolio\\test_build.py
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build  # noqa: E402

CFG = json.loads((HERE / "portfolio.json").read_text(encoding="utf-8"))


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "v"
        self.vault.mkdir()

    def write(self, rel, text):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def run_build(self, projects):
        cfg = dict(CFG, projects=projects)
        out = Path(self.tmp.name) / "out"
        return build.build(out, vault=self.vault, cfg=cfg), out

    def test_numbers_from_section_table_and_frontmatter(self):
        self.write("a.md", "---\ndescription: \"Alpha <b>\"\n---\n# A\n\n## Measured (2 Dec)\n"
                   "- force 1.05 N\n- no digits here\n| gap | 5.3 ms |\n|---|---|\n\n## Other\n- 99 ignored\n")
        self.write("b.md", "---\nmeasured: [\"6.7 mm\", \"0.3 mm\"]\n---\nbody\n- 5 not counted\n")
        projects, out = self.run_build([{"name": "Alpha", "page": "a.md"}, {"name": "Beta", "page": "b.md"}])
        self.assertEqual(projects[0]["numbers"], ["force 1.05 N", "gap — 5.3 ms"])
        self.assertEqual(projects[1]["numbers"], ["6.7 mm", "0.3 mm"])
        html = (out / "alpha.html").read_text(encoding="utf-8")
        self.assertIn("force 1.05 N", html)
        self.assertIn("Alpha &lt;b&gt;", html)   # escaped

    def test_page_without_numbers_gets_placeholder(self):
        self.write("c.md", "---\ndescription: none\n---\n## Notes\n- 3 things\n")
        _, out = self.run_build([{"name": "Gamma", "page": "c.md"}])
        self.assertIn("No measured numbers yet", (out / "gamma.html").read_text(encoding="utf-8"))
        self.assertIn("no numbers yet", (out / "index.html").read_text(encoding="utf-8"))

    def test_missing_page_skipped(self):
        projects, out = self.run_build([{"name": "Ghost", "page": "nope.md"}])
        self.assertEqual(projects, [])
        self.assertFalse((out / "ghost.html").exists())
        self.assertTrue((out / "index.html").exists())

    def test_unicode_project_content_is_written_as_utf8(self):
        self.write("unicode.md", "---\ndescription: Résume\nmeasured: [\"5.2 µm\"]\n---\n")
        projects, out = self.run_build([{"name": "µProject", "page": "unicode.md"}])
        html = (out / "project.html").read_text(encoding="utf-8")
        self.assertIn("Résume", html)
        self.assertIn("5.2 µm", html)

    def test_configured_pages_exist_in_config(self):
        self.assertTrue(CFG["projects"])
        for p in CFG["projects"]:
            self.assertFalse(Path(p["page"]).is_absolute())


if __name__ == "__main__":
    unittest.main()
