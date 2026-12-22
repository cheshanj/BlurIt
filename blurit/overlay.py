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
import threading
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

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        u.MonitorFromPoint.restype = wintypes.HMONITOR
        u.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        self.MONITORINFO = MONITORINFO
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

    def prepare_badge(self, hwnd: int, key_rgb: tuple[int, int, int]) -> None:
        """Click-through, never focused, topmost - but NOT hidden from capture,
        so RustDesk shows it. Pixels in ``key_rgb`` are see-through."""
        GWL_EXSTYLE = -20
        ex = self.u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        ex |= 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080 | 0x00000008
        self.u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex)
        r, g, b = key_rgb
        self.u.SetLayeredWindowAttributes(hwnd, r | (g << 8) | (b << 16), 240, 0x1 | 0x2)  # COLORKEY | ALPHA

    def work_area(self, rect):
        """The part of rect's monitor not covered by the taskbar (left, top, width, height)."""
        ctypes, wt = self.ctypes, self.wintypes
        x, y, w, h = rect
        hmon = self.u.MonitorFromPoint(wt.POINT(x + w // 2, y + h // 2), 2)  # MONITOR_DEFAULTTONEAREST
        mi = self.MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        if not hmon or not self.u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return rect
        r = mi.rcWork
        return (r.left, r.top, r.right - r.left, r.bottom - r.top)

    def cursor_pos(self):
        pt = self.wintypes.POINT()
        if self.u.GetCursorPos(self.ctypes.byref(pt)):
            return (pt.x, pt.y)
        return None

    def place_below(self, hwnd: int, above: int, rect=None, show: bool = False) -> None:
        """Put hwnd directly under ``above`` in the z-order (both stay topmost)."""
        flags = 0x0010 | (0x0040 if show else 0)        # NOACTIVATE (| SHOWWINDOW)
        if rect is None:
            x = y = w = h = 0
            flags |= 0x0002 | 0x0001                     # NOMOVE | NOSIZE
        else:
            x, y, w, h = rect
        self.u.SetWindowPos(hwnd, above, x, y, w, h, flags)


CAMERA_LINE = "This area is monitored by camera. Nothing is recorded."

FROST_FACTOR = 48          # the desktop is shrunk this many times before blurring: nothing stays readable
FROST_SECONDS = 1.5


def frost_tiny(img, box=None):
    """Shrink a screenshot (or the (left, top, width, height) part of it) until
    nothing is readable. Everything after this works from the tiny picture."""
    from PIL import Image
    x, y, w, h = box or (0, 0, *img.size)
    # RGBA would blend by alpha when shrinking, so convert first in that case
    img = img if img.mode == "RGB" else img.convert("RGB")
    return img.resize((max(6, w // FROST_FACTOR), max(4, h // FROST_FACTOR)), Image.BOX,
                      box=(x, y, x + w, y + h))


def frost_finish(tiny, out_size):
    """Blur, darken and enlarge a frost_tiny picture into a background of out_size."""
    from PIL import Image, ImageEnhance, ImageFilter
    tiny = tiny.filter(ImageFilter.GaussianBlur(1.2))
    tiny = ImageEnhance.Color(tiny).enhance(1.25)
    tiny = ImageEnhance.Brightness(tiny).enhance(0.45)   # dark enough for white text
    return tiny.resize(out_size, Image.BICUBIC)


def frost(img, out_size):
    """Turn a screenshot into an unreadable frosted-glass background of out_size."""
    return frost_finish(frost_tiny(img), out_size)


class _Screen:
    """One monitor's privacy screen, drawn on a canvas in the chosen design."""

    def __init__(self, root: tk.Tk, rect, cfg, win32: _Win32 | None, theme=None,
                 camera_ok: bool = False, h24: bool = True):
        self.rect = rect
        self.win32 = win32
        self.cfg = cfg
        self.message, self.cfg_preview_width = cfg.overlay_message, cfg.preview_width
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
        self.bg_photo = None
        if th.frosted:
            c.create_image(0, 0, anchor="nw", tags="bgimg")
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

    def set_background(self, photo):
        self.bg_photo = photo                      # keep a reference for Tk
        self.c.itemconfigure("bgimg", image=photo)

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


def _round_rect(c: tk.Canvas, x0, y0, x1, y1, r, **kw):
    r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
           x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return c.create_polygon(pts, smooth=True, **kw)


class _Badge:
    """The heads-up badge for the RustDesk view: a small pill in a corner of a
    monitor, kept clear of the taskbar and of window title bars. It sits
    directly UNDER that monitor's privacy screen, so people at the PC never
    see it, while RustDesk (which can't see the privacy screen) shows it on
    top of the desktop. It gets out of the way when the pointer comes near."""

    KEY = (1, 2, 3)          # see-through colour around the rounded corners
    KEY_HEX = "#010203"
    THUMB_W = 112
    EDGE_X = 24              # px from the left/right edge: clear of scroll bars
    EDGE_Y = 12              # px from the taskbar (or the top edge)
    NEAR = 40                # the pointer this close makes the badge step aside...
    CLEAR = 72               # ...until it is this far away again

    def __init__(self, root: tk.Tk, rect, win32: _Win32 | None, position: str = "bottom-right"):
        self.rect = rect
        self.win32 = win32
        self.position = position
        self.work = win32.work_area(rect) if win32 else rect
        mx, my, mw, mh = rect
        self.sc = sc = max(0.75, min(mw, mh) / 1080)
        self.top = top = tk.Toplevel(root, bg=self.KEY_HEX)
        top.overrideredirect(True)
        if win32:
            top.attributes("-alpha", 0.0)
        top.attributes("-topmost", True)
        self.c = tk.Canvas(top, bg=self.KEY_HEX, highlightthickness=0, bd=0)
        self.c.place(x=0, y=0, relwidth=1, relheight=1)
        self.font = ("Segoe UI", -max(10, round(15 * sc)), "bold")
        self.text = ""
        self.photo = None
        self.size = (0, 0)
        self.pos = (0, 0)
        self._geo = None
        self.shown = False
        self.dodging = False     # stepped aside for the pointer
        self._draw()
        top.update_idletasks()
        self.hwnd = None
        if win32:
            self.hwnd = win32.root_hwnd(top)
            win32.prepare_badge(self.hwnd, self.KEY)
            win32.hide(self.hwnd)
        else:
            top.withdraw()

    def _draw(self):
        c, sc = self.c, self.sc
        c.delete("all")
        pad, h_text = 14 * sc, 30 * sc
        thumb_w = self.THUMB_W * sc if self.photo is not None else 0
        thumb_h = thumb_w * 3 / 4
        tid = c.create_text(0, 0, text="\u25CF", anchor="w", fill="#ff5a5a", font=self.font)
        dot_w = c.bbox(tid)[2] - c.bbox(tid)[0]
        c.delete(tid)
        tid = c.create_text(0, 0, text=self.text, anchor="w", fill="#ffffff", font=self.font)
        text_w = c.bbox(tid)[2] - c.bbox(tid)[0]
        c.delete(tid)
        h = max(h_text, thumb_h) + 2 * (6 * sc if thumb_w else 4 * sc)
        w = pad + (thumb_w + 10 * sc if thumb_w else 0) + dot_w + 8 * sc + text_w + pad
        _round_rect(c, 0, 0, w - 1, h - 1, h / 2 if not thumb_w else 14 * sc, fill="#16181f",
                    outline="#3b3f4c", width=max(1, round(sc)))
        x = pad
        if thumb_w:
            c.create_image(x, h / 2, image=self.photo, anchor="w")
            x += thumb_w + 10 * sc
        c.create_text(x, h / 2, text="\u25CF", anchor="w", fill="#ff5a5a", font=self.font)
        c.create_text(x + dot_w + 8 * sc, h / 2, text=self.text, anchor="w", fill="#ffffff", font=self.font)
        self.size = (int(w) + 1, int(h) + 1)
        self.place()

    def place(self, position: str | None = None, work=None) -> bool:
        """Put the badge in its corner of the work area. True if it moved."""
        if position:
            self.position = position
        if work:
            self.work = work
        wx, wy, ww, wh = self.work
        bw, bh = self.size
        ex, ey = int(self.EDGE_X * self.sc), int(self.EDGE_Y * self.sc)
        vert, _, horiz = self.position.partition("-")
        x = (wx + ex if horiz == "left" else
             wx + ww - bw - ex if horiz == "right" else
             wx + (ww - bw) // 2)
        y = wy + ey if vert == "top" else wy + wh - bh - ey
        pos = (x, y)
        geo = f"{bw}x{bh}+{x}+{y}"
        if geo == self._geo:
            return False
        self.pos, self._geo = pos, geo
        self.top.geometry(geo)
        return True

    def set(self, text: str, photo=None):
        if text != self.text or photo is not self.photo:
            self.text, self.photo = text, photo
            self._draw()
            return True
        return False

    def rect_now(self):
        return (*self.pos, *self.size)

    def near(self, point) -> bool:
        """Is the pointer close to the badge? (A wider margin once it has
        stepped aside, so it doesn't flicker at the edge.)"""
        if point is None:
            return False
        m = (self.CLEAR if self.dodging else self.NEAR) * self.sc
        x, y, w, h = self.rect_now()
        px, py = point
        return x - m <= px <= x + w + m and y - m <= py <= y + h + m

    def show_under(self, above_hwnd):
        self.shown = True
        if self.win32:
            self.win32.place_below(self.hwnd, above_hwnd, self.rect_now(), show=True)
        else:
            self.top.deiconify()

    def keep_under(self, above_hwnd):
        if self.win32:
            self.win32.place_below(self.hwnd, above_hwnd, self.rect_now())
        elif self.top.geometry() != self._geo:
            self.top.geometry(self._geo)     # X11 can drop a move made just after mapping

    def hide(self):
        self.shown = False
        if self.win32:
            self.win32.hide(self.hwnd)
        else:
            self.top.withdraw()

    def destroy(self):
        self.top.destroy()


class Overlay:
    # the camera counts as working while new frames keep arriving
    FRAME_STALE_SECONDS = 2.0
    # the badge shows why the screen is on for this long, then shrinks to
    # just "Privacy screen on" so it covers less
    HEADS_FULL_SECONDS = 8.0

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
        self._badges: list[_Badge] = []
        self._badges_shown = False
        self._heads_text = "Privacy screen on"
        self._badge_photo = None
        self._badge_photo_at = 0.0
        self._heads_full_until = 0.0
        self._work_check_at = 0.0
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
        self.root.after(100, self._watch_badges)
        self._frost_now = threading.Event()
        threading.Thread(target=self._frost_loop, name="frost", daemon=True).start()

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

    def set_heads_up(self, reason: str) -> None:
        """Text for the RustDesk-only heads-up badge (the privacy screen's reason)."""
        text = "Privacy screen on" + (f" \u00b7 {reason}" if reason else "")
        self.call_soon(self._set_heads_text, text)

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
        for b in self._badges:
            b.hide()
        for s in old:
            s.destroy()
        if len(self._badges) != len(rects) or [b.rect for b in self._badges] != rects:
            for b in self._badges:
                b.destroy()
            self._badges = [_Badge(self.root, r, self.win32, self.cfg.heads_up_position) for r in rects]
        self._badges_shown = False
        self._show_heads_text()
        self._sync_badges()
        log.info("overlay ready on %d monitor(s), design %s; hidden from capture: %s",
                 len(rects), theme.key, self.capture_excluded)

    # ---- frosted glass ------------------------------------------------------------
    def _frost_loop(self):
        """Grab what's under the privacy screen (it is left out of screen
        captures) and blur it beyond recognition, off the Tk thread."""
        drawn = None
        while True:
            self._frost_now.wait(FROST_SECONDS)
            self._frost_now.clear()
            try:
                screens = list(self._screens)
                if not (self._visible and screens and screens[0].theme.frosted
                        and (self.capture_excluded or not WIN)):
                    continue
                from PIL import ImageGrab
                # one capture of the whole virtual desktop, cut up per monitor
                vx = min(s.rect[0] for s in screens)
                vy = min(s.rect[1] for s in screens)
                desk = ImageGrab.grab(all_screens=True)
                tiny = [frost_tiny(desk, (s.rect[0] - vx, s.rect[1] - vy, s.rect[2], s.rect[3])) for s in screens]
                del desk
                # most of the time nothing changed: skip the enlarging and redrawing
                key = (screens, [t.tobytes() for t in tiny])
                if key == drawn:
                    continue
                out = [frost_finish(t, (max(1, s.w // 2), max(1, s.h // 2))) for t, s in zip(tiny, screens)]
                self.call_soon(self._set_frost, screens, out)
                drawn = key
            except Exception:
                log.exception("frosted background failed")
                time.sleep(5)

    def _set_frost(self, screens, images):
        if screens != self._screens:
            return                                   # rebuilt meanwhile; next round
        from PIL import ImageTk
        for s, img in zip(screens, images):
            half = ImageTk.PhotoImage(img)
            full = tk.PhotoImage(master=self.root)
            full.tk.call(full.name, "copy", str(half), "-zoom", 2, 2)   # smooth picture: doubling is invisible
            s.half_photo = half
            s.set_background(full)

    def _badges_wanted(self) -> bool:
        # only where the privacy screen is really hidden from capture, or the
        # badge would just repeat what RustDesk already shows
        return bool(self._visible and self.cfg.heads_up and (self.capture_excluded or not WIN))

    def _sync_badges(self, keep: bool = True):
        """Show or hide each badge as wanted; keep=True also re-asserts the
        z-order of the ones already up (under their privacy screen)."""
        want = self._badges_wanted()
        if want:
            self._update_dodge()
        for s, b in zip(self._screens, self._badges):
            if want and not b.dodging:
                if not b.shown:
                    b.show_under(s.hwnd)
                elif keep:
                    b.keep_under(s.hwnd)
            elif b.shown:
                b.hide()
        self._badges_shown = want

    def _pointer(self):
        return self.win32.cursor_pos() if self.win32 else None

    def _update_dodge(self):
        p = self._pointer()
        for b in self._badges:
            b.dodging = b.near(p)

    def _set_heads_text(self, text: str):
        if text != self._heads_text:
            self._heads_full_until = time.monotonic() + self.HEADS_FULL_SECONDS
        self._heads_text = text
        self._show_heads_text()

    def _show_heads_text(self):
        """Full text for a few seconds after it changes, then the short form."""
        text = self._heads_text
        if time.monotonic() >= self._heads_full_until:
            text = text.split(" \u00b7 ")[0]
        for s, b in zip(self._screens, self._badges):
            if b.set(text, self._badge_photo) and b.shown:
                b.keep_under(s.hwnd)

    def _watch_badges(self):
        """Ten times a second while the badges are up: step aside for the
        pointer, shrink to the short text, follow the taskbar and the
        position setting."""
        try:
            if self._badges_shown:
                now = time.monotonic()
                self._show_heads_text()
                work = now >= self._work_check_at
                if work:
                    self._work_check_at = now + 1.0
                for s, b in zip(self._screens, self._badges):
                    area = self.win32.work_area(b.rect) if (work and self.win32) else None
                    if b.place(self.cfg.heads_up_position, area) and b.shown:
                        b.keep_under(s.hwnd)
                self._sync_badges(keep=False)
        except Exception:
            log.exception("heads-up badge update failed")
        finally:
            self.root.after(100, self._watch_badges)

    def _apply_theme(self):
        if any((s.theme.key, s.message, s.cfg_preview_width) !=
               (self.cfg.overlay_theme, self.cfg.overlay_message, self.cfg.preview_width) for s in self._screens):
            self._rebuild()
            self._frost_now.set()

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
        if visible:
            self._heads_full_until = time.monotonic() + self.HEADS_FULL_SECONDS
            self._show_heads_text()
        if not visible:
            self._sync_badges()              # badges go first when hiding...
        for s in self._screens:
            (s.show if visible else s.hide)()
        if visible:
            self._sync_badges()              # ...and last when showing, under the screens
            self._frost_now.set()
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
            self._sync_badges()              # settings may have changed; keeps them under the screens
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
        if self._badges_shown:
            if not ok and self._badge_photo is not None:
                self._badge_photo = None
                self._set_heads_text(self._heads_text)
            elif ok and self._last_frame_at == now and now - self._badge_photo_at >= 0.3:
                b0 = self._badges[0] if self._badges else None
                if b0 is not None:
                    self._badge_photo_at = now
                    tw = int(_Badge.THUMB_W * b0.sc)
                    self._badge_photo = self._to_photo(frame, tw, int(tw * 3 / 4))
                    self._set_heads_text(self._heads_text)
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
