"""scripts/make_orb_svg.py: the README orb SVG. Pure string building; main() writes to a
temp path here, never to assets/orb.svg.

    python tests/test_make_orb_svg.py
"""
import contextlib
import io
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import floating_orb as fo  # noqa: E402
import make_orb_svg as m  # noqa: E402

SVG_NS = "{http://www.w3.org/2000/svg}"


class OrbSvgTests(unittest.TestCase):
    def render(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "sub" / "orb.svg"
            with mock.patch.object(m, "OUT", str(out)), contextlib.redirect_stdout(io.StringIO()) as buf:
                m.main()
            return out.read_bytes().decode("utf-8"), buf.getvalue()

    def test_hexc(self):
        self.assertEqual(m.hexc((0, 0, 0)), "#000000")
        self.assertEqual(m.hexc((255, 16, 1)), "#ff1001")
        self.assertEqual(m.hexc([1, 2, 3]), "#010203")

    def test_output_is_well_formed_svg(self):
        svg, _ = self.render()
        root = ET.fromstring(svg)
        self.assertEqual(root.tag, SVG_NS + "svg")
        total = fo.ORB_SIZE + fo.GLOW_PAD * 2
        self.assertEqual(root.get("viewBox"), f"0 0 {total} {total}")
        self.assertEqual(root.get("width"), str(m.DISPLAY_PX))

    def test_output_is_deterministic(self):
        a, _ = self.render()
        b, _ = self.render()
        self.assertEqual(a, b)

    def test_uses_orb_palette_and_timing(self):
        svg, said = self.render()
        for rgb in (fo.ACCENT, fo.ACCENT_BRIGHT, fo.ACCENT_DEEP):
            self.assertIn(m.hexc(rgb), svg)
        breath_s = fo.BREATH_FRAMES * fo.TICK_MS / 1000
        self.assertIn(f'dur="{breath_s}s"', svg)
        self.assertIn(f"{breath_s}s breath", said)

    def test_ids_referenced_are_defined(self):
        svg, _ = self.render()
        for ref, ident in (("url(#core)", 'id="core"'), ("url(#glow)", 'id="glow"'),
                           ("url(#soft)", 'id="soft"'), ("url(#sphere)", 'id="sphere"')):
            self.assertIn(ref, svg)
            self.assertIn(ident, svg)

    def test_file_is_lf_only_and_ends_with_newline(self):
        svg, _ = self.render()
        self.assertNotIn("\r", svg)
        self.assertTrue(svg.endswith("</svg>\n"))

    def test_import_has_no_side_effect(self):
        self.assertTrue(callable(m.main))
        self.assertTrue(m.OUT.endswith("orb.svg"))


if __name__ == "__main__":
    unittest.main()
