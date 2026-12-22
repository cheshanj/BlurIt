"""Settings backups, restores, and starting from a damaged config."""
import json

import pytest
from test_app_settings import fake

from blurit import backup
from blurit.app import App, settings_keys
from blurit.config import Config


def app(tmp_path, **settings):
    a = fake(tmp_path)
    a.blocker.hotkey_mods = a.blocker.hotkey_vk = None
    for name in ("plan_restore", "preview_restore", "restore_settings", "reset_settings", "export_settings"):
        setattr(a, name, getattr(App, name).__get__(a))
    for k, v in settings.items():
        setattr(a.cfg, k, v)
    return a


def reasons(a):
    return [backup._reason(p) for p in backup._files(a.config_path)]


def test_every_default_is_accepted_back():
    from blurit.app import clean_setting
    cfg = Config()
    for k in settings_keys():
        assert clean_setting(k, getattr(cfg, k)) == getattr(cfg, k), k


def test_export_leaves_out_secrets(tmp_path):
    a = app(tmp_path)
    text = json.dumps(a.export_settings(False))
    assert "123456" not in text and "web_token" not in text and "update_repo" not in text
    assert a.export_settings(True)["unlock_pin"] == "123456"


def test_move_to_another_pc(tmp_path):
    src = app(tmp_path / "a", overlay_theme="clock", hold_seconds=42.0, camera_index=2, hotkey="ctrl+alt+f9")
    dst = app(tmp_path / "b")
    data = backup.parse(json.loads(json.dumps(src.export_settings(True))))
    assert {c["key"] for c in dst.preview_restore(data, False)["changes"]} == {"overlay_theme", "hold_seconds", "hotkey"}
    dst.restore_settings(data, machine=False, with_pin=False)
    assert dst.cfg.overlay_theme == "clock" and dst.cfg.hold_seconds == 42 and dst.cfg.camera_index == 0
    assert dst.blocker.hotkey_vk == 0x78 and "reopen" not in dst.camera.calls
    assert dst.cfg.web_token == "t" and reasons(dst) == ["restore"]
    dst.restore_settings(data, machine=True, with_pin=True)
    assert dst.cfg.camera_index == 2 and "reopen" in dst.camera.calls


def test_file_cannot_touch_token_or_updates_and_bad_values_are_skipped(tmp_path):
    a = app(tmp_path)
    data = backup.parse({"kind": backup.KIND, "format": 1, "settings": {
        "update_repo": "evil/repo", "web_token": "x", "web_bind": ["0.0.0.0"], "latch": True,
        "hold_seconds": "soon", "hotkey": "nope", "schedule": [{"days": 5}], "camera_index": float("nan")}})
    before = (a.cfg.update_repo, a.cfg.web_token, a.cfg.web_bind)
    assert sorted(a.preview_restore(data, True)["skipped"]) == ["camera_index", "hold_seconds", "hotkey", "schedule"]
    a.restore_settings(data, True, False)
    assert a.cfg.latch and (a.cfg.update_repo, a.cfg.web_token, a.cfg.web_bind) == before


def test_bad_pin_in_file_changes_nothing(tmp_path):
    a = app(tmp_path)
    with pytest.raises(ValueError):
        a.restore_settings({"settings": {"latch": True}, "unlock_pin": "abc"}, False, True)
    assert not a.cfg.latch and a.cfg.unlock_pin == "123456"


@pytest.mark.parametrize("bad", [None, [], {}, {"hello": 1}, {"kind": backup.KIND, "format": 99, "settings": {}},
                                 {"kind": backup.KIND, "format": 1, "settings": []}])
def test_not_a_settings_file(bad):
    with pytest.raises(ValueError):
        backup.parse(bad)


def test_plain_config_file_is_accepted():
    data = backup.parse({"overlay_theme": "light", "web_token": "x", "unlock_pin": "9999"})
    assert data["settings"]["overlay_theme"] == "light" and data["unlock_pin"] == "9999"


def test_local_copies(tmp_path):
    a = app(tmp_path)
    App.change_settings(a, {"latch": True})
    App.change_settings(a, {"latch": False})
    assert reasons(a) == ["daily"]                                  # once a day, holding the state before
    assert backup.save(a.cfg, a.config_path, settings_keys(), "update") is None      # nothing new to keep
    for i in range(30):
        a.cfg.hold_seconds = 10.0 + i
        backup.save(a.cfg, a.config_path, settings_keys(), "manual")
        backup.save(a.cfg, a.config_path, settings_keys(), "manual" if i % 2 else "update")
        a.cfg.hold_seconds += 0.5
        backup.save(a.cfg, a.config_path, settings_keys(), "update")
    assert reasons(a).count("manual") == backup.KEEP_MANUAL
    assert len(reasons(a)) == backup.KEEP_MANUAL + backup.KEEP_AUTO
    name = backup.listing(a.config_path)[0]["name"]
    backup.delete(a.config_path, name)
    assert name not in [b["name"] for b in backup.listing(a.config_path)]


@pytest.mark.parametrize("name", ["../c.json", "", None, "x.json", "20260101-000000-000000-manual.json"])
def test_names_outside_the_folder_are_refused(tmp_path, name):
    with pytest.raises(ValueError):
        backup.read(tmp_path / "c.json", name)


def test_reset_keeps_pin_token_and_camera(tmp_path):
    a = app(tmp_path, overlay_theme="light", camera_index=3, overlay_message="hi")
    a.reset_settings()
    c = a.cfg
    assert (c.overlay_theme, c.overlay_message) == ("midnight", Config.overlay_message)
    assert (c.camera_index, c.unlock_pin, c.web_token) == (3, "123456", "t") and reasons(a) == ["reset"]


def test_failed_save_changes_nothing(tmp_path, monkeypatch):
    a = app(tmp_path)

    def full(*_):
        raise OSError("disk full")
    monkeypatch.setattr(a.cfg, "save", full)
    with pytest.raises(OSError):
        App.change_settings(a, {"latch": True})
    with pytest.raises(OSError):
        App.change_pin(a, "4321")
    assert not a.cfg.latch and a.cfg.unlock_pin == a.blocker.pin.pin == "123456"


# ---- damaged config.json -----------------------------------------------------------
@pytest.mark.parametrize("junk", [b"", b'{"hold_', b"\x00" * 40, b"[]", b"\xff\xfe"])
def test_damaged_config_recovers(tmp_path, junk):
    p = tmp_path / "config.json"
    cfg, _ = Config.load(p)
    cfg.overlay_theme = "clock"
    cfg.save(p)
    p.write_bytes(junk)
    again, _ = Config.load(p)
    assert (again.overlay_theme, again.web_token, again.unlock_pin) == ("clock", cfg.web_token, cfg.unlock_pin)
    assert again.notice and (tmp_path / "config.broken.json").exists()
    assert Config.load(p)[0].notice == ""
    p.write_bytes(junk)
    (tmp_path / "config.json.bak").write_bytes(junk)
    assert "new PIN" in Config.load(p)[0].notice                    # still starts


def test_bom_and_unknown_settings_survive(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"unlock_pin": "1234", "web_token": "x", "from_the_future": 7}), encoding="utf-8-sig")
    cfg, _ = Config.load(p)
    assert cfg.unlock_pin == "1234" and not cfg.notice
    cfg.save(p)
    assert json.loads(p.read_text())["from_the_future"] == 7
    assert not list(tmp_path.glob("*.tmp"))
