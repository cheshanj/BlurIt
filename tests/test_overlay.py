"""Overlay drawing tests. They need Tk and a display, so they skip without one."""
import os
import sys

import numpy as np
import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("PIL.ImageTk")
if sys.platform != "win32" and not os.environ.get("DISPLAY"):
    pytest.skip("no display", allow_module_level=True)

from blurit import overlay as ov  # noqa: E402
from blurit.config import Config  # noqa: E402


class Cam:
    def __init__(self):
        self.blocked = False
        self.on = True
        self.i = 0

    def latest(self):
        if not self.on:
            return self.i, None
        self.i += 1
        return self.i, np.full((480, 640, 3), 90, np.uint8)


@pytest.fixture
def overlay():
    try:
        o = ov.Overlay(Config(unlock_pin="1", web_token="x"), Cam())
    except tk.TclError:
        pytest.skip("no usable display")
    yield o
    o.root.destroy()


def shown(o, tag):
    s = o._screens[0]
    return s.c.itemcget(tag, "state") != "hidden"


def test_preview_only_with_a_working_camera(overlay):
    o = overlay
    o._set_visible(True)
    assert shown(o, "preview") and shown(o, "camline")
    o.camera.on = False
    o._refresh_camera()
    assert not shown(o, "preview") and not shown(o, "camline") and not shown(o, "live")
    o.camera.on = True
    o._refresh_camera()
    assert shown(o, "preview")
    o.camera.blocked = True          # covered, or a blank virtual camera
    o._refresh_camera()
    assert not shown(o, "preview")


def test_preview_setting_hides_box_but_keeps_camera_line(overlay):
    o = overlay
    o._set_visible(True)
    o.cfg.show_camera_preview = False
    o._set_preview(False)
    assert not shown(o, "preview") and shown(o, "camline")


def test_every_design_builds_and_switches(overlay):
    o = overlay
    o._set_visible(True)
    from blurit import themes
    for key in themes.THEMES:
        o.cfg.overlay_theme = key
        o._apply_theme()
        assert o._screens[0].theme.key == key
        o._refresh_camera()


def test_pump_survives_a_failing_call(overlay):
    o = overlay
    seen = []
    o.call_soon(lambda: 1 / 0)
    o.call_soon(seen.append, 1)
    o._pump()
    assert seen == [1]
    o.call_soon(seen.append, 2)
    o.root.update()
    o.root.after(120, o.root.quit)
    o.root.mainloop()
    assert seen == [1, 2]


def test_heads_up_badge_follows_the_privacy_screen(overlay):
    o = overlay
    assert not o._badges_shown
    o._set_visible(True)
    assert o._badges_shown and len(o._badges) == len(o._screens)
    assert all(b.shown for b in o._badges)
    o._set_heads_text("Privacy screen on \u00b7 someone detected")
    assert o._badges[0].text.endswith("someone detected")
    o.cfg.heads_up = False
    o._sync_badges()
    assert not o._badges_shown and not any(b.shown for b in o._badges)
    o.cfg.heads_up = True
    o._sync_badges()
    o._set_visible(False)
    assert not o._badges_shown and not any(b.shown for b in o._badges)


def test_badge_sits_clear_of_title_bars(overlay):
    o = overlay
    o._set_visible(True)
    b = o._badges[0]
    mx, my, mw, mh = b.rect
    x, y, w, h = b.rect_now()
    # default: bottom right, inside the screen, away from the top edge and the scroll bar
    assert x + w <= mx + mw - 20 and y + h <= my + mh and y > my + mh / 2 and x > mx + mw / 2
    # the taskbar's space (outside the work area) stays clear
    assert b.place(work=(mx, my, mw, mh - 48))
    assert b.rect_now()[1] + h <= my + mh - 48
    for pos in ("bottom-left", "bottom-center", "top-center"):
        assert b.place(pos)
    assert b.rect_now()[1] < my + 40
    assert not b.place("top-center")          # nothing moves when nothing changed


def test_badge_follows_the_taskbar_and_the_setting(overlay):
    o = overlay
    o._set_visible(True)
    b = o._badges[0]
    mx, my, mw, mh = b.rect

    class FakeWin32:                           # just what the badge watcher asks Windows
        def work_area(self, rect):
            return (mx, my, mw, mh - 100)      # a tall taskbar

        def cursor_pos(self):
            return None

        def raise_(self, hwnd):
            pass

    o.win32 = FakeWin32()
    o._watch_badges()
    x, y, w, h = b.rect_now()
    assert y + h <= my + mh - 100 and x + w <= mx + mw
    o.cfg.heads_up_position = "bottom-left"
    o._watch_badges()
    assert b.rect_now()[0] < mx + 50 and b.rect_now()[1] == y


def test_badge_steps_aside_for_the_pointer(overlay):
    o = overlay
    where = [None]
    o._pointer = lambda: where[0]
    o._set_visible(True)
    b = o._badges[0]
    assert b.shown
    x, y, w, h = b.rect_now()
    where[0] = (x + w // 2, y + h // 2)        # pointer on the badge
    o._sync_badges(keep=False)
    assert b.dodging and not b.shown and o._badges_shown
    where[0] = (x - 50, y + h // 2)            # close by: stays out of the way
    o._sync_badges(keep=False)
    assert not b.shown
    where[0] = (x - 300, y - 300)              # gone: it comes back
    o._sync_badges(keep=False)
    assert b.shown and not b.dodging
    o._set_visible(False)
    where[0] = (x, y)
    o._set_visible(True)                       # never pops up under the pointer
    assert not b.shown


def test_badge_shortens_after_a_while(overlay):
    o = overlay
    o._set_visible(True)
    o._set_heads_text("Privacy screen on \u00b7 scheduled privacy until 6:00 PM")
    b = o._badges[0]
    wide = b.size[0]
    assert b.text.endswith("6:00 PM")
    o._heads_full_until = 0
    o._show_heads_text()
    assert b.text == "Privacy screen on" and b.size[0] < wide
    o._set_heads_text("Privacy screen on \u00b7 someone detected")   # news: the reason shows again
    assert b.text.endswith("someone detected")


def test_frost_hides_detail():
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1920, 1080), "white")
    d = ImageDraw.Draw(img)
    for y in range(0, 1080, 14):                     # lines of "text"
        d.line((40, y, 1880, y), fill="black", width=3)
    out = ov.frost(img, (960, 540))
    assert out.size == (960, 540)
    px = [out.getpixel((480, y))[0] for y in range(200, 340)]
    assert max(px) - min(px) < 12                     # the lines are gone: an even grey


def test_message_change_redraws(overlay):
    o = overlay
    o.cfg.overlay_message = "Back at 3"
    o._apply_theme()
    assert o._screens[0].c.itemcget("message", "text") == "Back at 3"


def test_frost_part_matches_a_crop():
    from PIL import Image
    rng = np.random.default_rng(1)
    img = Image.fromarray(rng.integers(0, 255, (960, 1920, 3), np.uint8))
    whole = ov.frost_tiny(img, (960, 0, 960, 960))
    crop = ov.frost_tiny(img.crop((960, 0, 1920, 960)))
    assert whole.size == (20, 20) and np.abs(np.asarray(whole, int) - np.asarray(crop, int)).max() <= 1
