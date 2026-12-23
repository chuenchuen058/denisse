"""layered.py: the painter's guards around its raw memory copy. Windows only;
no window is created and no GDI call is made (user32/gdi32 are mocked).

    .venv\\Scripts\\python.exe scripts\\test_layered.py
"""
import ctypes
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

if sys.platform == "win32":
    import layered  # noqa: E402


@unittest.skipUnless(sys.platform == "win32", "layered.py is Win32 only")
class Painter(unittest.TestCase):
    def painter(self, w=2, h=2):
        p = object.__new__(layered.LayeredPainter)
        p.hwnd, p.w, p.h, p.nbytes = 1, w, h, w * h * 4
        self.buffer = ctypes.create_string_buffer(p.nbytes)
        p.bits = ctypes.cast(self.buffer, ctypes.c_void_p)
        p.mem, p.dib, p.old = 11, 12, 13
        p.blend = layered.BLENDFUNCTION(layered.AC_SRC_OVER, 0, 255, layered.AC_SRC_ALPHA)
        return p

    def test_a_frame_of_the_right_size_is_copied_and_shown(self):
        p = self.painter()
        with mock.patch.object(layered, "user32") as user32:
            user32.UpdateLayeredWindow.return_value = 1
            self.assertTrue(p.show(bytes(range(16))))
        self.assertEqual(self.buffer.raw, bytes(range(16)))

    def test_a_frame_of_the_wrong_size_is_refused(self):
        # memmove copies nbytes whatever it is given: a short frame read past its end.
        p = self.painter()
        with mock.patch.object(layered, "user32") as user32:
            user32.UpdateLayeredWindow.return_value = 1
            self.assertFalse(p.show(b""))
            self.assertFalse(p.show(bytes(15)))
            self.assertFalse(p.show(bytes(17)))
            user32.UpdateLayeredWindow.assert_not_called()

    def test_close_frees_once_and_show_after_close_is_refused(self):
        p = self.painter()
        with mock.patch.object(layered, "gdi32") as gdi32, mock.patch.object(layered, "user32") as user32:
            p.close()
            p.close()
            gdi32.DeleteObject.assert_called_once_with(12)
            gdi32.DeleteDC.assert_called_once_with(11)
            self.assertFalse(p.show(bytes(16)))
            user32.UpdateLayeredWindow.assert_not_called()

    def test_no_bitmap_raises_instead_of_painting_to_nowhere(self):
        win = mock.MagicMock()
        win.wm_frame.return_value = "0x1"
        with mock.patch.object(layered, "gdi32") as gdi32, mock.patch.object(layered, "user32") as user32:
            user32.GetWindowLongW.return_value = 0
            gdi32.CreateCompatibleDC.return_value = 11
            gdi32.CreateDIBSection.return_value = None
            with self.assertRaises(OSError):
                layered.LayeredPainter(win, (2, 2))
            gdi32.DeleteDC.assert_called_once_with(11)


if __name__ == "__main__":
    unittest.main()
