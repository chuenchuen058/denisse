"""orb_controls.OrbControls teardown, with stand-ins for Tk: no window is opened."""
import os
import sys
import tkinter as tk
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import orb_controls  # noqa: E402


def gone(*_args):
    raise tk.TclError("application has been destroyed")


class Close(unittest.TestCase):
    def dock(self, **parts):
        """An OrbControls with only what close() touches; `done` lists what ran."""
        self.done = []
        d = orb_controls.OrbControls.__new__(orb_controls.OrbControls)
        d._closed, d._job = False, "after#1"
        d.root = SimpleNamespace(after_cancel=lambda job: self.done.append(("cancel", job)))
        d._painter = SimpleNamespace(close=lambda: self.done.append("painter"))
        d.tip = SimpleNamespace(destroy=lambda: self.done.append("tip"))
        d.win = SimpleNamespace(destroy=lambda: self.done.append("win"))
        for name, value in parts.items():
            setattr(d, name, value)
        return d

    def test_close_releases_everything_once(self):
        d = self.dock()
        d.close()
        self.assertEqual(self.done, [("cancel", "after#1"), "painter", "tip", "win"])
        self.assertTrue(d._closed)
        self.assertIsNone(d._job)
        self.assertIsNone(d._painter)
        d.close()
        self.assertEqual(self.done.count("painter"), 1)
        self.assertEqual(self.done.count(("cancel", "after#1")), 1)

    def test_a_dead_root_still_releases_the_painter_and_windows(self):
        d = self.dock(root=SimpleNamespace(after_cancel=gone))
        d.close()
        self.assertEqual(self.done, ["painter", "tip", "win"])

    def test_one_window_already_gone_does_not_keep_the_other(self):
        d = self.dock(tip=SimpleNamespace(destroy=gone))
        d.close()
        self.assertEqual(self.done, [("cancel", "after#1"), "painter", "win"])

    def test_follow_after_close_does_nothing(self):
        d = self.dock(orb=SimpleNamespace(win=SimpleNamespace(winfo_exists=gone)))
        d.close()
        d._follow()   # a tick already queued when close() ran
        self.assertIsNone(d._job)

    def test_follow_closes_when_the_orb_window_is_gone(self):
        d = self.dock(orb=SimpleNamespace(win=SimpleNamespace(winfo_exists=gone)),
                      root=SimpleNamespace(after_cancel=gone))
        d._follow()
        self.assertTrue(d._closed)
        self.assertEqual(self.done, ["painter", "tip", "win"])


if __name__ == "__main__":
    unittest.main()
