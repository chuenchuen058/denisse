"""Frames of the Dive page (the animated full-screen dive at /dive), one per step of a dive.

    .venv/Scripts/python.exe atrium/design/dive_shots.py

Runs the page's own browser checks (atrium/test_dive_page.py: a temp vault and a fake model, no
real notes, no Ollama) with ATRIUM_DIVE_SHOTS set, so each step is saved as a PNG in dive/ next
to this file: the opening screen, a prompt with its countdown ring, a mark for the shallowest and
the deepest tier with its creature, a prompt that ran out of time, the day's last screen, the
calm (reduced motion) mark, and a prompt, a mark and the last screen at each checked size (laptop,
a phone on its side, a phone upright). Needs Playwright and Edge on this laptop.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = "ATRIUM_DIVE_SHOTS"  # read by atrium/test_dive_page.py at each frame


def load_tests(loader, tests, pattern):
    """The same as a test run: python -m unittest discover -s atrium/design -p dive_shots.py"""
    os.environ[ENV] = str(HERE / "dive")
    sys.path.insert(0, str(HERE.parent.parent))
    return loader.loadTestsFromName("atrium.test_dive_page")


def main() -> int:
    suite = load_tests(unittest.defaultTestLoader, None, None)
    return 0 if unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
