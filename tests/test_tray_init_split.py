"""Pins the setup helpers split out of tray.ChatPopup.__init__ and tray.main,
and that no function in tray.py has grown past the size limit again.

No Tk, no Ollama: every UI/brain piece is stubbed.

    python tests/test_tray_init_split.py
"""
import ast
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tray

MAX_FUNCTION_LINES = 60
POPUP_HELPERS = ("_build_header", "_build_input_row", "_build_chat_canvas",
                 "_build_side_glow", "_init_state")
MAIN_HELPERS = ("_setup_background_audio", "_setup_hotkeys", "_setup_tray_icon",
                "_setup_delegate", "_setup_orb_and_study", "_setup_reminders_and_watchers")


class FunctionSize(unittest.TestCase):
    def test_no_function_in_tray_py_is_over_the_limit(self):
        tree = ast.parse((ROOT / "tray.py").read_text(encoding="utf8"))
        long = [(n.name, n.end_lineno - n.lineno + 1) for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.end_lineno - n.lineno + 1 > MAX_FUNCTION_LINES]
        self.assertEqual(long, [])


class PopupInit(unittest.TestCase):
    def test_init_runs_every_helper_in_order(self):
        calls = []
        popup_cls = tray.ChatPopup
        with mock.patch.object(tray, "tk"), \
             mock.patch.object(tray, "_work_area", return_value=(0, 0, 4000, 3000)), \
             mock.patch.object(popup_cls, "_follow_anchor"), \
             mock.patch.object(tray, "root", mock.MagicMock(), create=True), \
             mock.patch.multiple(
                 popup_cls,
                 **{name: mock.Mock(side_effect=lambda *a, _n=name, **k: calls.append(_n))
                    for name in POPUP_HELPERS}):
            popup_cls()
        self.assertEqual(calls, list(POPUP_HELPERS))


class MainSetup(unittest.TestCase):
    def test_main_runs_every_setup_helper_then_the_loop(self):
        calls = []
        fake_root = mock.MagicMock()
        fake_root.mainloop.side_effect = lambda: calls.append("mainloop")
        patches = {name: mock.Mock(side_effect=lambda *a, _n=name, **k: calls.append(_n))
                   for name in MAIN_HELPERS}
        patches["_setup_hotkeys"].side_effect = lambda: (calls.append("_setup_hotkeys"), "")[1]
        with mock.patch.object(tray.tk, "Tk", return_value=fake_root), \
             mock.patch.object(tray, "_resolve_font_family"), \
             mock.patch.object(tray, "_resolve_dpi_scale"), \
             mock.patch.object(tray, "_tray_icon", mock.MagicMock()), \
             mock.patch.object(tray, "root", None, create=True), \
             mock.patch.multiple(tray, **patches):
            tray.main()
        self.assertEqual(calls, list(MAIN_HELPERS) + ["mainloop"])


if __name__ == "__main__":
    unittest.main()
