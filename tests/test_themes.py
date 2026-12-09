import datetime
import json

from blurit import themes
from blurit.config import Config, OLD_DEFAULT_MESSAGES


def test_catalog_has_default_and_required_fields():
    keys = [t["key"] for t in themes.catalog()]
    assert themes.DEFAULT in keys and len(keys) >= 5
    for t in themes.catalog():
        assert t["layout"] in ("center", "clock", "minimal")
        for c in ("top", "bottom", "title_color", "text_color", "dim_color", "live_color", "frame_color"):
            assert t[c].startswith("#") and len(t[c]) == 7


def test_get_falls_back_to_default():
    assert themes.get("nope").key == themes.DEFAULT
    assert themes.get(None).key == themes.DEFAULT
    assert themes.get("clock").key == "clock"


def test_mix():
    assert themes.mix("#000000", "#ffffff", 0) == "#000000"
    assert themes.mix("#000000", "#ffffff", 1) == "#ffffff"
    assert themes.mix("#000000", "#ff0000", 0.5) == "#800000"


def test_clock_text():
    now = datetime.datetime(2026, 12, 9, 14, 5)
    assert themes.clock_text(now, True) == ("14:05", "Wednesday, December 9")
    assert themes.clock_text(now, False)[0] == "2:05"
    assert themes.clock_text(datetime.datetime(2026, 12, 9, 0, 7), False)[0] == "12:07"


def test_config_migrates_old_message_and_bad_theme(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"overlay_message": OLD_DEFAULT_MESSAGES[0], "overlay_theme": "nope",
                             "unlock_pin": "123456", "web_token": "t"}), encoding="utf-8")
    cfg, _ = Config.load(p)
    assert cfg.overlay_message == "This computer is being used remotely."
    assert cfg.overlay_theme == themes.DEFAULT
    assert json.loads(p.read_text(encoding="utf-8"))["overlay_message"] == cfg.overlay_message


def test_config_keeps_custom_message(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"overlay_message": "Hi", "overlay_theme": "clock",
                             "unlock_pin": "123456", "web_token": "t"}), encoding="utf-8")
    cfg, _ = Config.load(p)
    assert cfg.overlay_message == "Hi" and cfg.overlay_theme == "clock"


def test_tray_logo_draws_both_states():
    from blurit import logo
    off, on = logo.tray_image(64), logo.tray_image(64, active=True)
    assert off.size == (64, 64) and on.size == (64, 64)
    assert off.getpixel((2, 2))[3] < 40           # rounded corner is transparent
    assert on.getpixel((52, 10)) != off.getpixel((52, 10))  # red badge
