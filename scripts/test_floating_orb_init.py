"""FloatingOrb.__init__ is split into setup helpers; this pins what it builds.

Headless: tk, the DPI probe and the PIL frame makers are mocked, so no window
opens. Checks the attribute set __init__ leaves behind (the same 27 as before
the split), that each setup helper is 40 lines or fewer, and that __init__ is
too.
"""
import ast
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import floating_orb as fo  # noqa: E402

EXPECTED_ATTRS = {
    "_breath_frames", "_bubble", "_bubble_hide_job", "_bubble_label", "_drag_start",
    "_dragging", "_frame_i", "_held", "_hovered", "_images", "_last_interaction",
    "_painter", "_phase", "_reaction", "_reaction_until", "_ring_frames", "_scale",
    "_thinking", "_tick_i", "_to_bgra", "_win_start", "canvas", "motion_enabled",
    "on_activate", "orb_px", "root", "total_px", "win",
}
MAX_LINES = 40


def _tiny(*_a):
    return fo.Image.new("RGBA", (4, 4))


class FloatingOrbInit(unittest.TestCase):
    def _build(self):
        with mock.patch.object(fo, "tk", mock.MagicMock()), \
             mock.patch.object(fo, "_dpi_scale", return_value=1.0), \
             mock.patch.object(fo, "_make_orb_frame", side_effect=_tiny), \
             mock.patch.object(fo, "_make_ring_frame", side_effect=_tiny), \
             mock.patch.dict(sys.modules, {"layered": mock.MagicMock()}), \
             mock.patch.object(fo.FloatingOrb, "_place_initial") as place, \
             mock.patch.object(fo.FloatingOrb, "_animate") as animate:
            orb = fo.FloatingOrb(mock.MagicMock(), lambda: None)
        return orb, place, animate

    def test_attributes_unchanged(self):
        orb, place, animate = self._build()
        self.assertEqual(set(vars(orb)), EXPECTED_ATTRS)
        place.assert_called_once()
        animate.assert_called_once()

    def test_layered_painter_path(self):
        orb, _, _ = self._build()
        self.assertIsNotNone(orb._painter)
        self.assertIsInstance(orb._ring_frames, int)

    def test_fallback_painter_keeps_the_ring_frame_count(self):
        """Without layered.py's painter the orb draws with Tk photos. Storing
        them under _ring_frames replaced the frame count _pet_frame wraps on,
        so the first tick raised TypeError and the orb never appeared."""
        broken = mock.MagicMock()
        broken.LayeredPainter.side_effect = OSError("no layered windows here")
        with mock.patch.object(fo, "tk", mock.MagicMock()), \
             mock.patch.object(fo, "ImageTk", mock.MagicMock()), \
             mock.patch.object(fo, "_dpi_scale", return_value=1.0), \
             mock.patch.object(fo, "_make_orb_frame", side_effect=_tiny), \
             mock.patch.object(fo, "_make_ring_frame", side_effect=_tiny), \
             mock.patch.dict(sys.modules, {"layered": broken}), \
             mock.patch.object(fo.FloatingOrb, "_place_initial"), \
             mock.patch.object(fo.FloatingOrb, "_animate"):
            orb = fo.FloatingOrb(mock.MagicMock(), lambda: None)
        self.assertIsNone(orb._painter)
        self.assertIsInstance(orb._ring_frames, int)
        self.assertEqual(len(orb._ring_photos), orb._ring_frames)
        orb._pet_frame("idle", 0.0)  # one animation tick's frame, no TypeError

    def test_a_damaged_position_file_is_ignored(self):
        import json
        import tempfile
        orb = object.__new__(fo.FloatingOrb)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "orb.json")
            with mock.patch.object(fo, "_position_file", return_value=path):
                for saved, want in (({"x": 10, "y": 20}, (10, 20)), ({"x": "left", "y": 20}, None),
                                    ({"x": 1.5, "y": 2}, None), ({"x": True, "y": 2}, None),
                                    ({"x": 3}, None), ([1, 2], None)):
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(saved, f)
                    self.assertEqual(orb._load_position(), want, saved)

    def test_helpers_are_short(self):
        tree = ast.parse(open(os.path.join(ROOT, "floating_orb.py"), encoding="utf-8").read())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FloatingOrb")
        setup = {"__init__", "_init_state", "_build_window", "_build_frames_and_painter",
                 "_build_bubble", "_bind_events"}
        found = {}
        for n in cls.body:
            if isinstance(n, ast.FunctionDef) and n.name in setup:
                found[n.name] = n.end_lineno - n.lineno + 1
        self.assertEqual(set(found), setup)
        for name, length in found.items():
            self.assertLessEqual(length, MAX_LINES, f"{name} is {length} lines")


if __name__ == "__main__":
    unittest.main()
