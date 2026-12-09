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

import datetime
import logging
import queue
import sys
import time
import tkinter as tk

from . import themes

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


CAMERA_LINE = "This area is monitored by camera. Nothing is recorded."


class _Screen:
    """One monitor's privacy screen, drawn on a canvas in the chosen design."""

    def __init__(self, root: tk.Tk, rect, cfg, win32: _Win32 | None, theme=None,
                 camera_ok: bool = False, h24: bool = True):
        self.rect = rect
        self.win32 = win32
        self.cfg = cfg
        self.theme = th = theme or themes.get(cfg.overlay_theme)
        self.h24 = h24
        x, y, w, h = rect
        self.w, self.h = w, h
        self.scale = sc = max(0.5, min(w, h) / 1080)
        self.top = top = tk.Toplevel(root, bg=th.bottom)
        top.overrideredirect(True)
        if win32:
            top.attributes("-alpha", 0.0)  # invisible until we take over the window
        top.geometry(f"{w}x{h}+{x}+{y}")
        top.attributes("-topmost", True)
        self.c = c = tk.Canvas(top, width=w, height=h, bg=th.bottom, highlightthickness=0, bd=0)
        c.place(x=0, y=0, width=w, height=h)
        self._draw_background()

        def font(px, bold=False, family="Segoe UI"):
            return (family, -max(8, round(px * sc))) + (("bold",) if bold else ())

        cx = w / 2
        wrap = int(w * 0.8)
        self.corner = th.layout in ("clock", "minimal")
        pw = cfg.preview_width * sc * (0.75 if self.corner else 1.0)
        self.preview_w = max(120, int(pw))
        self.preview_h = int(self.preview_w * 3 / 4)

        # items stacked in the middle, in order: (tag, gap below in px)
        self.stack: list[tuple[str, float]] = []
        if th.layout == "clock":
            now = datetime.datetime.now()
            t, d = themes.clock_text(now, h24)
            c.create_text(cx, 0, text=t, anchor="n", fill=th.title_color,
                          font=font(190, family="Segoe UI Light"), tags="time")
            c.create_text(cx, 0, text=d, anchor="n", fill=th.text_color, font=font(30), tags="date")
            c.create_text(cx, 0, text=f"{th.icon}  {th.title}" if th.icon else th.title, anchor="n",
                          fill=th.title_color, font=font(24, True), tags="title")
            c.create_text(cx, 0, text=cfg.overlay_message, anchor="n", fill=th.text_color,
                          font=font(19), justify="center", width=wrap, tags="message")
            c.create_text(cx, 0, text=CAMERA_LINE, anchor="n", fill=th.dim_color, font=font(17),
                          justify="center", width=wrap, tags="camline")
            self.stack = [("time", 6), ("date", 46), ("title", 10), ("message", 6), ("camline", 0)]
        elif th.layout == "minimal":
            c.create_text(cx, 0, text=th.title, anchor="n", fill=th.title_color, font=font(20), tags="title")
            self.stack = [("title", 0)]
        else:
            if th.icon:
                c.create_text(cx, 0, text=th.icon, anchor="n", fill=th.title_color,
                              font=font(64, family="Segoe UI Emoji"), tags="icon")
                self.stack.append(("icon", 14))
            c.create_text(cx, 0, text=th.title, anchor="n", fill=th.title_color, font=font(46, True),
                          tags="title")
            c.create_text(cx, 0, text=cfg.overlay_message, anchor="n", fill=th.text_color,
                          font=font(21), justify="center", width=wrap, tags="message")
            c.create_text(cx, 0, text=CAMERA_LINE, anchor="n", fill=th.text_color, font=font(18),
                          justify="center", width=wrap, tags="camline")
            self.stack += [("title", 12), ("message", 6), ("camline", 22), ("preview", 8), ("live", 0)]

        # camera preview: an outlined box with the picture centred in it
        c.create_rectangle(0, 0, self.preview_w + 4, self.preview_h + 4, fill="#000000",
                           outline=th.frame_color, width=2, tags=("preview", "pbox"))
        c.create_image(self.preview_w / 2 + 2, self.preview_h / 2 + 2, anchor="center",
                       tags=("preview", "pimg"))
        c.create_text(0, 0, text="\u25CF LIVE camera", anchor="n", fill=th.live_color,
                      font=font(15, True), tags="live")
        self.pin = c.create_text(cx, h - self.band - 34 * sc, text="", anchor="center", fill=th.dim_color,
                                 font=font(16), tags="pin")

        self.camera_ok = camera_ok
        self.show_preview = cfg.show_camera_preview
        self._layout()

        top.update_idletasks()
        self.hwnd = None
        self.excluded = False
        if win32:
            self.hwnd = win32.root_hwnd(top)
            self.excluded = win32.prepare(self.hwnd)
            win32.hide(self.hwnd)
        else:
            top.withdraw()

    # ---- drawing ---------------------------------------------------------------
    def _draw_background(self):
        c, th, w, h = self.c, self.theme, self.w, self.h
        if th.top != th.bottom:
            bands = 96
            for i in range(bands):
                y0, y1 = h * i / bands, h * (i + 1) / bands + 1
                c.create_rectangle(0, y0, w, y1, width=0, fill=themes.mix(th.top, th.bottom, i / (bands - 1)))
        self.band = 0
        if th.stripes:
            self.band = band = max(18, round(0.045 * min(w, h)))
            stripe = band * 0.8
            for y0 in (0, h - band):
                c.create_rectangle(0, y0, w, y0 + band, width=0, fill=th.stripes)
                x = -band
                while x < w + band:
                    c.create_polygon(x, y0 + band, x + band, y0, x + band + stripe, y0, x + stripe, y0 + band,
                                     width=0, fill="#15120a")
                    x += stripe * 2

    def _visible(self, tag: str) -> bool:
        if tag in ("preview", "live"):
            return self.camera_ok and self.show_preview
        if tag == "camline":
            return self.camera_ok
        return True

    def _layout(self):
        c, sc = self.c, self.scale
        for tag in ("preview", "live", "camline"):
            c.itemconfigure(tag, state="normal" if self._visible(tag) else "hidden")
        cx = self.w / 2
        y, placed, last_gap = 0.0, [], 0.0
        for tag, gap in self.stack:
            if not self._visible(tag):
                continue
            self._move_top_center(tag, cx, y)
            x0, y0, x1, y1 = c.bbox(tag)
            y = y1 + gap * sc
            last_gap = gap * sc
            placed.append(tag)
        total = y - last_gap
        target = self.h * (0.42 if self.theme.layout == "clock" else 0.45)
        for tag in placed:
            c.move(tag, 0, target - total / 2)
        if self.corner and self._visible("preview"):
            m = 0.035 * min(self.w, self.h)
            bw, bh = self.preview_w + 4, self.preview_h + 4
            self._move_top_center("preview", self.w - m - bw / 2, self.h - m - bh)
            x0, y0, x1, y1 = c.bbox("pbox")
            lx0, ly0, lx1, ly1 = c.bbox("live")
            c.move("live", (x0 + (lx1 - lx0) / 2) - (lx0 + lx1) / 2, (y0 - 8 * sc - (ly1 - ly0)) - ly0)

    def _move_top_center(self, tag: str, x: float, y: float):
        x0, y0, x1, y1 = self.c.bbox(tag)
        self.c.move(tag, x - (x0 + x1) / 2, y - y0)

    # ---- updates (main thread) -------------------------------------------------
    def set_camera(self, camera_ok: bool, show_preview: bool):
        if (camera_ok, show_preview) != (self.camera_ok, self.show_preview):
            self.camera_ok, self.show_preview = camera_ok, show_preview
            self._layout()

    def set_photo(self, photo):
        self.c.itemconfigure("pimg", image=photo)

    def set_pin_text(self, text: str):
        self.c.itemconfigure(self.pin, text=text)

    def tick_clock(self, now):
        if self.theme.layout == "clock":
            t, d = themes.clock_text(now, self.h24)
            if self.c.itemcget("time", "text") != t or self.c.itemcget("date", "text") != d:
                self.c.itemconfigure("time", text=t)
                self.c.itemconfigure("date", text=d)
                self._layout()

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
    # the camera counts as working while new frames keep arriving
    FRAME_STALE_SECONDS = 2.0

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
        self._last_frame_at = 0.0
        self._camera_ok = False
        self._photos: dict[int, object] = {}
        self.h24 = themes.uses_24h_clock()
        self.win32 = _Win32() if WIN else None
        self.capture_excluded = capture_exclusion_supported()
        from .winutil import CursorHider
        self.cursor = CursorHider()
        self._rebuild()
        self.root.after(50, self._pump)
        self.root.after(500, self._keep_on_top)
        self.root.after(1000, self._check_layout)
        self.root.after(100, self._update_preview)
        self.root.after(1000, self._tick_clock)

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
            text = "PIN: " + "\u2022" * n_digits
        else:
            text = "Owner: type your PIN and press Enter to unlock"
        self.call_soon(self._set_pin_text, text)

    def set_preview_visible(self, shown: bool) -> None:
        self.call_soon(self._set_preview, shown)

    def apply_theme(self) -> None:
        """Redraw in cfg.overlay_theme (new windows go up before old ones close)."""
        self.call_soon(self._apply_theme)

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
                try:
                    fn(*args)
                except Exception:
                    # one bad call must never stop the overlay from responding
                    log.exception("overlay call %s failed", getattr(fn, "__name__", fn))
        except queue.Empty:
            pass
        finally:
            self.root.after(50, self._pump)

    def _rebuild(self):
        rects = monitors() or [(0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())]
        old = self._screens
        self._layout = rects
        theme = themes.get(self.cfg.overlay_theme)
        # build the new windows (and show them) before removing the old ones,
        # so a monitor or design change never leaves a gap
        self._screens = [_Screen(self.root, r, self.cfg, self.win32, theme, self._camera_ok, self.h24)
                         for r in rects]
        self._photos = {}
        self._last_frame_id = -1  # re-send the current frame to the new windows
        if self.win32:
            self.capture_excluded = all(s.excluded for s in self._screens)
        for s in self._screens:
            s.set_pin_text(self._pin_text)
            if self._visible:
                s.show()
        for s in old:
            s.destroy()
        log.info("overlay ready on %d monitor(s), design %s; hidden from capture: %s",
                 len(rects), theme.key, self.capture_excluded)

    def _apply_theme(self):
        if any(s.theme.key != self.cfg.overlay_theme for s in self._screens):
            self._rebuild()

    def _check_layout(self):
        try:
            if WIN and monitors() != self._layout:
                log.info("display layout changed, rebuilding overlay")
                self._rebuild()
        except Exception:
            log.exception("display layout check failed")
        finally:
            self.root.after(1000, self._check_layout)

    def _set_visible(self, visible: bool):
        if visible == self._visible:
            return
        self._visible = visible
        if visible:
            try:  # lay out for the camera's current state before anyone sees it
                self._refresh_camera()
            except Exception:
                log.exception("preview update failed")
        for s in self._screens:
            (s.show if visible else s.hide)()
        self._apply_cursor()
        if visible:
            self._tick_clock(reschedule=False)
        log.info("privacy overlay %s", "SHOWN" if visible else "hidden")

    def _apply_cursor(self):
        self.cursor.set_hidden(self._visible and self.cfg.hide_cursor)

    def _set_preview(self, shown: bool):
        for s in self._screens:
            s.set_camera(self._camera_ok, shown)

    def _set_pin_text(self, text: str):
        self._pin_text = text
        for s in self._screens:
            s.set_pin_text(text)

    def _keep_on_top(self):
        try:
            if self._visible and self.win32:
                for s in self._screens:
                    self.win32.raise_(s.hwnd)
        finally:
            self.root.after(500, self._keep_on_top)

    def _tick_clock(self, reschedule: bool = True):
        try:
            if self._visible:
                now = datetime.datetime.now()
                for s in self._screens:
                    s.tick_clock(now)
        except Exception:
            log.exception("clock update failed")
        finally:
            if reschedule:
                self.root.after(1000, self._tick_clock)

    def _update_preview(self):
        try:
            if self._visible:
                self._refresh_camera()
        except Exception:
            log.exception("preview update failed")
        self.root.after(100, self._update_preview)

    def _refresh_camera(self):
        now = time.monotonic()
        frame = None
        if self.camera is not None:
            fid, frame = self.camera.latest()
            if frame is not None and fid != self._last_frame_id:
                self._last_frame_id = fid
                self._last_frame_at = now
        ok = (frame is not None and not getattr(self.camera, "blocked", False)
              and now - self._last_frame_at < self.FRAME_STALE_SECONDS)
        if ok != self._camera_ok:
            self._camera_ok = ok
            log.info("camera preview on privacy screen: %s", "shown" if ok and self.cfg.show_camera_preview
                     else "hidden (no working camera)" if not ok else "hidden (setting off)")
        show = self.cfg.show_camera_preview
        for s in self._screens:
            s.set_camera(ok, show)
        if ok and show and self._last_frame_at == now:
            self._photos = {}
            for s in self._screens:
                photo = self._photos.get(s.preview_w)
                if photo is None:
                    photo = self._photos[s.preview_w] = self._to_photo(frame, s.preview_w, s.preview_h)
                s.set_photo(photo)

    @staticmethod
    def _to_photo(frame, box_w: int, box_h: int):
        import cv2
        from PIL import Image, ImageTk
        h, w = frame.shape[:2]
        k = min(box_w / w, box_h / h)
        small = cv2.resize(frame, (max(1, int(w * k)), max(1, int(h * k))))
        small = cv2.flip(small, 1)  # mirror, so it feels like a mirror to onlookers
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        return ImageTk.PhotoImage(Image.fromarray(rgb))
