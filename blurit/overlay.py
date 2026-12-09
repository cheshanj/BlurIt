"""Fullscreen privacy overlay on every local monitor (Tkinter + Win32).

Each overlay window is:
* excluded from screen capture (SetWindowDisplayAffinity with
  WDA_EXCLUDEFROMCAPTURE, Windows 10 2004+), so RustDesk keeps streaming the
  real desktop underneath while people in the room see the overlay;
* click-through and never focused (WS_EX_LAYERED | WS_EX_TRANSPARENT |
  WS_EX_NOACTIVATE), so the remote user's clicks and typing reach the real
  windows below it;
* topmost, re-asserted twice a second.

All Tk calls happen on the main thread; other threads hand work over via
``call_soon``.
"""

from __future__ import annotations

import logging
import queue
import sys
import tkinter as tk

log = logging.getLogger(__name__)

WIN = sys.platform == "win32"


def enable_dpi_awareness() -> None:
    if not WIN:
        return
    import ctypes
    try:  # per-monitor v2: real pixel sizes on mixed-DPI setups
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def monitors() -> list[tuple[int, int, int, int]]:
    """(left, top, width, height) of every physical monitor."""
    if not WIN:
        return []
    import ctypes
    from ctypes import wintypes
    out = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(_h, _dc, rect, _lp):
        r = rect.contents
        out.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return 1

    ctypes.windll.user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return out


def capture_exclusion_supported() -> bool:
    if not WIN:
        return False
    return sys.getwindowsversion().build >= 19041  # Windows 10 2004


class _Win32:
    """Thin ctypes wrappers for the window style calls we need."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetAncestor.restype = wintypes.HWND
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]
        u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.u = u
        self.wintypes = wintypes

    def root_hwnd(self, widget: tk.Misc) -> int:
        return self.u.GetAncestor(widget.winfo_id(), 2)  # GA_ROOT

    def prepare(self, hwnd: int) -> bool:
        GWL_EXSTYLE = -20
        ex = self.u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        ex |= 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080 | 0x00000008
        #     LAYERED      TRANSPARENT  NOACTIVATE   TOOLWINDOW   TOPMOST
        self.u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex)
        self.u.SetLayeredWindowAttributes(hwnd, 0, 255, 0x2)  # LWA_ALPHA, opaque
        ok = bool(self.u.SetWindowDisplayAffinity(hwnd, 0x11))  # WDA_EXCLUDEFROMCAPTURE
        got = self.wintypes.DWORD()
        self.u.GetWindowDisplayAffinity(hwnd, self.ctypes.byref(got))
        if not ok or got.value != 0x11:
            log.error("could not exclude overlay from capture (err %s, affinity %s)",
                      self.ctypes.get_last_error(), got.value)
            return False
        return True

    def show(self, hwnd: int, rect) -> None:
        x, y, w, h = rect
        # HWND_TOPMOST, SWP_NOACTIVATE | SWP_SHOWWINDOW
        self.u.SetWindowPos(hwnd, -1, x, y, w, h, 0x0010 | 0x0040)
        self.u.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE

    def raise_(self, hwnd: int) -> None:
        # HWND_TOPMOST, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        self.u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)

    def hide(self, hwnd: int) -> None:
        self.u.ShowWindow(hwnd, 0)  # SW_HIDE


class _Screen:
    def __init__(self, root: tk.Tk, rect, cfg, win32: _Win32 | None):
        self.rect = rect
        self.win32 = win32
        x, y, w, h = rect
        self.top = top = tk.Toplevel(root, bg="#0b0d12")
        top.overrideredirect(True)
        if win32:
            top.attributes("-alpha", 0.0)  # invisible until we take over the window
        top.geometry(f"{w}x{h}+{x}+{y}")
        top.attributes("-topmost", True)
        frame = tk.Frame(top, bg="#0b0d12")
        frame.place(relx=0.5, rely=0.45, anchor="center")
        tk.Label(frame, text="\U0001F512", font=("Segoe UI Emoji", 48), fg="#e8e8e8",
                 bg="#0b0d12").pack()
        tk.Label(frame, text="Privacy screen on", font=("Segoe UI", 30, "bold"),
                 fg="#ffffff", bg="#0b0d12").pack(pady=(8, 4))
        tk.Label(frame, text=cfg.overlay_message, font=("Segoe UI", 15), fg="#b8bcc6",
                 bg="#0b0d12", justify="center").pack(pady=(0, 18))
        self.preview = tk.Label(frame, bg="#000000", bd=0)
        if cfg.show_camera_preview:
            self.preview.pack()
            tk.Label(frame, text="● LIVE camera", font=("Segoe UI", 11, "bold"),
                     fg="#ff5a5a", bg="#0b0d12").pack(pady=(6, 0))
        self.pin = tk.Label(top, text="", font=("Segoe UI", 11), fg="#6d7380", bg="#0b0d12")
        self.pin.place(relx=0.5, rely=0.96, anchor="center")
        top.update_idletasks()
        self.hwnd = None
        self.excluded = False
        if win32:
            self.hwnd = win32.root_hwnd(top)
            self.excluded = win32.prepare(self.hwnd)
            win32.hide(self.hwnd)
        else:
            top.withdraw()

    def set_preview(self, shown: bool):
        if shown == self.preview_shown:
            return
        self.preview_shown = shown
        if shown:
            self.preview.pack()
            self.live.pack(pady=(6, 0))
        else:
            self.preview.pack_forget()
            self.live.pack_forget()

    def show(self):
        if self.win32:
            self.win32.show(self.hwnd, self.rect)
        else:
            self.top.deiconify()

    def hide(self):
        if self.win32:
            self.win32.hide(self.hwnd)
        else:
            self.top.withdraw()

    def destroy(self):
        self.top.destroy()


class Overlay:
    def __init__(self, cfg, camera=None):
        self.cfg = cfg
        self.camera = camera
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("BlurIt")
        self._queue: queue.Queue = queue.Queue()
        self._visible = False
        self._screens: list[_Screen] = []
        self._layout = None
        self._pin_text = ""
        self._last_frame_id = -1
        self._photo = None
        self.win32 = _Win32() if WIN else None
        self.capture_excluded = capture_exclusion_supported()
        from .winutil import CursorHider
        self.cursor = CursorHider()
        self._rebuild()
        self.root.after(50, self._pump)
        self.root.after(500, self._keep_on_top)
        self.root.after(1000, self._check_layout)
        self.root.after(100, self._update_preview)

    # ---- thread-safe API --------------------------------------------------------
    def call_soon(self, fn, *args) -> None:
        self._queue.put((fn, args))

    def set_visible(self, visible: bool) -> None:
        self.call_soon(self._set_visible, visible)

    def set_pin_status(self, n_digits: int, wrong: bool, locked_for: int = 0) -> None:
        if locked_for:
            text = f"Too many wrong PINs. Try again in {locked_for} s."
        elif wrong:
            text = "Wrong PIN."
        elif n_digits:
            text = "PIN: " + "•" * n_digits
        else:
            text = "Owner: type your PIN and press Enter to unlock"
        self.call_soon(self._set_pin_text, text)

    def set_preview_visible(self, shown: bool) -> None:
        self.call_soon(self._set_preview, shown)

    def apply_cursor_setting(self) -> None:
        self.call_soon(self._apply_cursor)

    def refresh_cursor(self) -> None:
        """Re-apply pointer hiding (e.g. after another instance restored it)."""
        def again():
            self.cursor.hidden = not self.cursor.hidden  # force a real call
            self._apply_cursor()
        self.call_soon(again)

    def clear_pin_status(self) -> None:
        self.call_soon(self._set_pin_text, "")

    def run(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        def stop():
            self.cursor.close()
            self.root.quit()
        self.call_soon(stop)

    # ---- main-thread internals -------------------------------------------------
    def _pump(self):
        try:
            while True:
                fn, args = self._queue.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        self.root.after(50, self._pump)

    def _rebuild(self):
        rects = monitors() or [(0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())]
        old = self._screens
        self._layout = rects
        # build the new windows (and show them) before removing the old ones,
        # so a monitor change never leaves a gap
        self._screens = [_Screen(self.root, r, self.cfg, self.win32) for r in rects]
        if self.win32:
            self.capture_excluded = all(s.excluded for s in self._screens)
        for s in self._screens:
            s.pin.config(text=self._pin_text)
            if self._visible:
                s.show()
        for s in old:
            s.destroy()
        log.info("overlay ready on %d monitor(s); hidden from capture: %s",
                 len(rects), self.capture_excluded)

    def _check_layout(self):
        try:
            if WIN and monitors() != self._layout:
                log.info("display layout changed, rebuilding overlay")
                self._rebuild()
        finally:
            self.root.after(1000, self._check_layout)

    def _set_visible(self, visible: bool):
        if visible == self._visible:
            return
        self._visible = visible
        for s in self._screens:
            (s.show if visible else s.hide)()
        self._apply_cursor()
        log.info("privacy overlay %s", "SHOWN" if visible else "hidden")

    def _apply_cursor(self):
        self.cursor.set_hidden(self._visible and self.cfg.hide_cursor)

    def _set_preview(self, shown: bool):
        for s in self._screens:
            s.set_preview(shown)

    def _set_pin_text(self, text: str):
        self._pin_text = text
        for s in self._screens:
            s.pin.config(text=text)

    def _keep_on_top(self):
        if self._visible and self.win32:
            for s in self._screens:
                self.win32.raise_(s.hwnd)
        self.root.after(500, self._keep_on_top)

    def _update_preview(self):
        try:
            if self._visible and self.camera is not None and self.cfg.show_camera_preview:
                fid, frame = self.camera.latest()
                if frame is not None and fid != self._last_frame_id:
                    self._last_frame_id = fid
                    self._photo = self._to_photo(frame)
                    for s in self._screens:
                        s.preview.config(image=self._photo)
        except Exception:
            log.exception("preview update failed")
        self.root.after(100, self._update_preview)

    def _to_photo(self, frame):
        import cv2
        from PIL import Image, ImageTk
        h, w = frame.shape[:2]
        pw = self.cfg.preview_width
        small = cv2.resize(frame, (pw, int(h * pw / w)))
        small = cv2.flip(small, 1)  # mirror, so it feels like a mirror to onlookers
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        return ImageTk.PhotoImage(Image.fromarray(rgb))
