"""Real-Tk pet-chat smoke checks with synthetic history and no model/TTS calls.

Exercises movement, screen edges, scaling, voice/typed reply presentation,
reply actions and closing during a pending reply. Saves fixture screenshots
under ignored logs/. Run on a Windows desktop, not a headless CI worker.
"""
import copy
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import ImageGrab, ImageTk
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tray
from floating_orb import _make_orb_frame
from reminder_card import ThinkingBubble, _work_area


SCALES = (1, 1.25, 1.5, 2)
MIN_CHECKS = 80
POINTS_PER_INCH = 72
DPI = 96


def tk_scaling(scale):
    return DPI * scale / POINTS_PER_INCH


def exit_code(errors, checks, minimum=MIN_CHECKS):
    return 1 if errors or len(checks) < minimum else 0


def summary_line(checks, errors):
    return f'{len(checks)} Tk checks passed; callback errors: {errors}'


def widgets(widget):
    return [widget] + [child for w in widget.winfo_children() for child in widgets(w)]


def canvas_texts(canvas):
    return [canvas.itemcget(i, 'text') for i in canvas.find_all() if canvas.type(i) == 'text']


def orb_positions(area, size):
    """Corner positions the orb visits at each scale: default, top-left, top-right."""
    return iter(((area[2] - size - 35, area[3] - size - 80),
                 (area[0] + 12, area[1] + 12),
                 (area[2] - size - 12, area[1] + 12)))


class PetChatSmoke:
    """One smoke run: state shared by the per-scale steps, driven by Tk `after` callbacks."""

    def __init__(self, root):
        self.root = root
        self.errors, self.checks = [], []
        self.history = [{'role': 'user', 'content': 'Hi Denisse'},
                        {'role': 'assistant', 'content': "I'm here. What are we working on?"}]
        self.scales = iter(SCALES)
        self.popup = None
        self.output = Path('logs')
        self.output.mkdir(exist_ok=True)
        root.report_callback_exception = self.callback_error
        self._reset_tray()
        self._build_orb()

    def callback_error(self, *exc):
        self.errors.append(str(exc[1]))
        self.root.quit()

    def check(self, ok, name):
        if not ok:
            raise AssertionError(name)
        self.checks.append(name)

    def _reset_tray(self):
        tray.root = self.root
        tray._reminder_card = tray._study_bubble = tray._thinking_bubble = tray._reply_bubble = None
        tray._thinking_sources.clear()

    def _build_orb(self):
        self.orbwin = tk.Toplevel(self.root)
        self.orbwin.overrideredirect(True)
        self.orbwin.attributes('-topmost', True)
        self.orbwin.configure(bg=tray.POPUP_BG)
        self.orb_canvas = tk.Label(self.orbwin, bg=tray.POPUP_BG, bd=0)
        self.orb_canvas.pack(fill='both', expand=True)
        self.orb = SimpleNamespace(win=self.orbwin, total_px=88, react=Mock(), set_thinking=Mock())
        tray._floating_orb = self.orb

    def next_scale(self):
        try:
            self.scale = next(self.scales)
        except StopIteration:
            self.root.quit()
            return
        root, orb, scale = self.root, self.orb, self.scale
        root.tk.call('tk', 'scaling', tk_scaling(scale))
        del self.history[2:]  # each scale gets an independent synthetic exchange
        tray.DPI_SCALE = scale
        orb.total_px = round(88 * scale)
        self.orb_canvas.photo = ImageTk.PhotoImage(_make_orb_frame(orb.total_px, round(48 * scale), .6))
        self.orb_canvas.configure(image=self.orb_canvas.photo)
        self.area = _work_area(root.winfo_screenwidth(), root.winfo_screenheight())
        self.positions = orb_positions(self.area, orb.total_px)
        self.ox, oy = next(self.positions)
        self.orbwin.geometry(f'{orb.total_px}x{orb.total_px}+{self.ox}+{oy}')
        root.update_idletasks()
        self.popup = tray.ChatPopup()
        tray._chat_popup = self.popup
        self.popup._brain_ready(Mock(), None)
        root.after(160, self.inspect)

    def inspect(self):
        """Check layout at the current orb position, then move on to the next one."""
        popup, area, scale, orb = self.popup, self.area, self.scale, self.orb
        popup.win.update_idletasks()
        x, y = popup.win.winfo_x(), popup.win.winfo_y()
        w, h = popup.win.winfo_width(), popup.win.winfo_height()
        self.check(x >= area[0] and y >= area[1] and x+w <= area[2] and y+h <= area[3],
                   f'chat stays inside work area at {scale}')
        self.check(popup.entry.winfo_ismapped(), f'input visible at {scale}')
        self.check(popup.entry.winfo_rooty()+popup.entry.winfo_height() <= y+h,
                   f'input not clipped at {scale}')
        self.check(popup.entry.cget('state') == 'normal', f'input ready at {scale}')
        stop = next(w for w in widgets(popup.win)
                    if isinstance(w, tk.Button) and w.cget('text') == 'Stop voice')
        self.check(stop.winfo_width() >= stop.winfo_reqwidth(), f'stop button fits at {scale}')
        if scale == 1:
            ImageGrab.grab((x, y, min(area[2], self.ox+orb.total_px+8),
                            min(area[3], y+h))).save(self.output/'pet_chat_fixture.png')
        try:
            nx, ny = next(self.positions)
        except StopIteration:
            self.check_replies()
            return
        self.orbwin.geometry(f'{orb.total_px}x{orb.total_px}+{nx}+{ny}')
        self.root.after(140, self.inspect)

    def check_replies(self):
        """Voice/typed reply presentation, busy stop and closing the chat mid-reply."""
        popup, scale = self.popup, self.scale
        self.history.extend([{'role': 'user', 'content': 'A voice follow-up'},
                             {'role': 'assistant', 'content': 'Here is the voice answer.'}])
        tray._show_reply_main('Here is the voice answer.')
        self.check(canvas_texts(popup.canvas).count('Here is the voice answer.') == 1,
                   f'voice answer shown once at {scale}')
        self.check(tray._reply_bubble is None, f'no duplicate reply window at {scale}')
        tray._show_reply_main('Your timer is done.')
        self.check('Your timer is done.' in canvas_texts(popup.canvas), f'timer notice visible at {scale}')
        tray._show_reply_main('Here is the voice answer.', source='chat')
        popup.busy = True
        popup.entry.insert(0, 'shush')
        popup._send()
        self.check(popup.typing_label.cget('text') == 'Speech stopped', f'busy typed stop at {scale}')
        popup.close()
        self.check(tray._chat_popup is None, f'chat closes cleanly at {scale}')
        popup._brain_ready(Mock(), None)  # late connection completion is harmless
        self.deliver_closed_reply()

    def deliver_closed_reply(self):
        scale = self.scale
        long_reply = 'A complete reply remains in shared chat history. ' * 20
        bubble = ThinkingBubble(self.root, self.orb, on_reply=Mock(), on_stop=Mock())
        self.check(bubble.deliver(long_reply), f'closed-chat reply lands at {scale}')
        self.check(bubble.full_message == long_reply, f'full reply preserved at {scale}')
        labels = [w for w in widgets(bubble.win) if isinstance(w, tk.Label)]
        link = next(w for w in labels if w.cget('text') == 'Continue chat →')
        self.root.after(400, lambda: self.inspect_reply(bubble, link))

    def inspect_reply(self, bubble, link):
        scale = self.scale
        bubble.win.update_idletasks()
        self.check(link.winfo_ismapped(), f'continue link visible at {scale}')
        self.check(link.winfo_rootx()+link.winfo_width() <= bubble.win.winfo_x()+bubble.win.winfo_width(),
                   f'continue link fits at {scale}')
        if scale == 1:
            bx, by = bubble.win.winfo_x(), bubble.win.winfo_y()
            ImageGrab.grab((bx, by, bx+bubble.win.winfo_width(),
                            by+bubble.win.winfo_height())).save(self.output/'pet_reply_fixture.png')
        bubble.close()
        self.root.after(20, self.next_scale)

    def guarded_start(self):
        try:
            self.next_scale()
        except Exception as exc:
            self.errors.append(str(exc))
            self.root.quit()

    def run(self):
        history = self.history
        with patch.object(tray.conversation, 'replay', side_effect=lambda: copy.deepcopy(history)), \
             patch.object(tray.conversation, 'record'), patch.object(tray.ChatPopup, '_init_brain'), \
             patch.object(tray, 'get_status', return_value={'connected': True, 'model_ready': True}):
            self.root.after(0, self.guarded_start)
            self.root.after(20_000, self.root.quit)
            self.root.mainloop()


def main():
    root = tk.Tk()
    root.withdraw()
    smoke = PetChatSmoke(root)
    smoke.run()
    root.destroy()
    print(summary_line(smoke.checks, smoke.errors))
    return exit_code(smoke.errors, smoke.checks)


if __name__ == '__main__':
    raise SystemExit(main())
