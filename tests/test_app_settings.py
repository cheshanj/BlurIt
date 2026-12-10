"""App.change_settings / change_pin, run against light stand-ins for the parts they touch."""
from types import SimpleNamespace

import pytest

from blurit.app import App
from blurit.config import Config


class Rec:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append(name)


def fake(tmp_path):
    return SimpleNamespace(cfg=Config(unlock_pin="123456", web_token="t"), config_path=tmp_path / "c.json",
                           camera=Rec(), overlay=Rec(), controller=Rec(),
                           blocker=SimpleNamespace(pin=SimpleNamespace(pin="123456", digits="12")))


def test_settings_apply_and_clamp(tmp_path):
    a = fake(tmp_path)
    App.change_settings(a, {"hold_seconds": 9999, "motion_min_area_fraction": 0.05, "trigger": "person",
                            "heads_up": False, "schedule_enabled": True, "overlay_theme": "frosted",
                            "heads_up_position": "bottom-left",
                            "schedule": [{"days": [5, 6], "start": "9:00", "end": "12:00"}]})
    c = a.cfg
    assert c.hold_seconds == 600 and c.motion_min_area_fraction == 0.05 and c.trigger == "person"
    assert c.heads_up is False and c.schedule_enabled and c.overlay_theme == "frosted"
    assert c.heads_up_position == "bottom-left"
    assert c.schedule == [{"days": [5, 6], "start": "09:00", "end": "12:00"}]
    assert (tmp_path / "c.json").exists() and "reopen" not in a.camera.calls


def test_camera_change_reopens(tmp_path):
    a = fake(tmp_path)
    App.change_settings(a, {"camera_index": 1})
    assert a.cfg.camera_index == 1 and a.camera.calls == ["reopen"]


@pytest.mark.parametrize("bad", [{"trigger": "nope"}, {"camera_index": 42}, {"hold_seconds": "10"},
                                 {"schedule": [{"days": [], "start": "08:00", "end": "09:00"}]},
                                 {"unlock_pin": "1"}, {"heads_up": "yes"}, {"heads_up_position": "top-right"}])
def test_bad_settings_change_nothing(tmp_path, bad):
    a = fake(tmp_path)
    before = dict(vars(a.cfg))
    with pytest.raises(ValueError):
        App.change_settings(a, {"latch": True, **bad})
    assert vars(a.cfg) == before


def test_change_pin(tmp_path):
    a = fake(tmp_path)
    assert App.change_pin(a, " 4321 ") == "4321"
    assert a.cfg.unlock_pin == "4321" and a.blocker.pin.pin == "4321" and a.blocker.pin.digits == ""
    rnd = App.change_pin(a, None)
    assert rnd.isdigit() and len(rnd) == 6 and a.cfg.unlock_pin == rnd
    for bad in ("12", "12ab", "1234567890123", "\uff11\uff12\uff13\uff14", "\u0661\u0662\u0663\u0664"):
        with pytest.raises(ValueError):
            App.change_pin(a, bad)


def test_capture_mode_change_reopens_camera(tmp_path):
    app = fake(tmp_path)
    App.change_settings(app, {"camera_backend": "msmf"})
    assert app.cfg.camera_backend == "msmf" and app.camera.calls == ["reopen"]
