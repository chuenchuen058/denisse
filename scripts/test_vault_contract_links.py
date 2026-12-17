"""vault_contract's link check on path-qualified links with a #heading, run
against a throwaway vault (never the real one)."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vault_index_fix as fix  # noqa: E402  (its contract_scan runs vault_contract on a fixture)


def note(name, body=""):
    return f"---\nname: {name}\ndescription: d\nupdated: 2026-11-01\n---\n\n{body}\n"


class PathHeadingLinkTest(unittest.TestCase):
    def setUp(self):
        self.vault = tempfile.mkdtemp(prefix="vault_contract_links_")
        self.addCleanup(shutil.rmtree, self.vault, True)
        self.write("Atlas/Projects/Thing.md", note("Thing", "# Thing\n\n## Open questions\n- x\n"))

    def write(self, r, text):
        p = os.path.join(self.vault, r.replace("/", os.sep))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def errors_for(self, link):
        self.write("Atlas/Linker.md", note("Linker", link))
        ns = fix.contract_scan(os.path.abspath(self.vault))
        return [msg for r, msg in ns["errors"] if r == "Atlas/Linker.md"]

    def test_existing_heading_is_not_an_error(self):
        self.assertEqual(self.errors_for("[[Atlas/Projects/Thing#Open questions]]"), [])

    def test_missing_heading_is_an_error(self):
        errs = self.errors_for("[[Atlas/Projects/Thing#No such heading]]")
        self.assertEqual(len(errs), 1)
        self.assertIn("no such heading", errs[0])

    def test_missing_file_is_still_an_error(self):
        errs = self.errors_for("[[Atlas/Projects/Missing#Open questions]]")
        self.assertEqual(len(errs), 1)
        self.assertIn("no such file", errs[0])

    def test_heading_link_counts_as_linked(self):
        self.write("Atlas/Linker.md", note("Linker", "[[Atlas/Projects/Thing#Open questions]]"))
        ns = fix.contract_scan(os.path.abspath(self.vault))
        self.assertIn("Atlas/Projects/Thing.md", ns["linked"])


if __name__ == "__main__":
    unittest.main()
