import json

import pytest

from blurit.config import Config


def test_first_run_creates_token_and_pin(tmp_path):
    p = tmp_path / "config.json"
    cfg, path = Config.load(p)
    data = json.loads(p.read_text())
    assert len(cfg.web_token) > 15 and cfg.unlock_pin.isdigit() and len(cfg.unlock_pin) == 6
    assert data["web_token"] == cfg.web_token
    cfg2, _ = Config.load(p)
    assert cfg2.web_token == cfg.web_token


def test_bad_trigger(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"trigger": "cats", "unlock_pin": "1", "web_token": "x"}))
    with pytest.raises(ValueError):
        Config.load(p)


def test_badge_position_defaults_and_falls_back(tmp_path):
    p = tmp_path / "config.json"
    assert Config.load(p)[0].heads_up_position == "bottom-right"
    p.write_text(json.dumps({"heads_up_position": "top-right", "unlock_pin": "1", "web_token": "x"}))
    assert Config.load(p)[0].heads_up_position == "bottom-right"
    p.write_text(json.dumps({"heads_up_position": "top-center", "unlock_pin": "1", "web_token": "x"}))
    assert Config.load(p)[0].heads_up_position == "top-center"
