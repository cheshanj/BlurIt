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
    o._set_heads_text("Privacy screen on \u00b7 someone detected")
    assert o._badges[0].text.endswith("someone detected")
    o.cfg.heads_up = False
    o._sync_badges()
    assert not o._badges_shown
    o.cfg.heads_up = True
    o._sync_badges()
    o._set_visible(False)
    assert not o._badges_shown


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
