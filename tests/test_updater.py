import io
import json
import zipfile

import pytest

from blurit import updater
from blurit.config import Config


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_safe_extract_strips_top_folder(tmp_path):
    data = make_zip({"cheshanj-BlurIt-abc/blurit/__main__.py": "x", "cheshanj-BlurIt-abc/README.md": "r"})
    updater.safe_extract(data, tmp_path / "v")
    assert (tmp_path / "v" / "blurit" / "__main__.py").read_text() == "x"


def test_safe_extract_rejects_traversal(tmp_path):
    data = make_zip({"top/../../evil.txt": "x"})
    with pytest.raises(ValueError):
        updater.safe_extract(data, tmp_path / "v")


def test_safe_extract_rejects_multiple_tops(tmp_path):
    with pytest.raises(ValueError):
        updater.safe_extract(make_zip({"a/x": "1", "b/y": "2"}), tmp_path / "v")


def test_check_reports_available(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    resp = {"sha": "f" * 40, "commit": {"message": "Better things\n\nbody",
                                         "committer": {"date": "2026-12-09T20:00:00Z"}}}
    monkeypatch.setattr(updater, "_http_json", lambda url, timeout=15: resp)
    u = updater.Updater(Config(unlock_pin="1", web_token="x"), lambda p: None)
    st = u.check()
    assert st["available"] and st["latest"]["message"] == "Better things"
    assert u.state == "update available"


def test_check_failure_is_reported(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    def boom(url, timeout=15):
        raise OSError("offline")
    monkeypatch.setattr(updater, "_http_json", boom)
    u = updater.Updater(Config(unlock_pin="1", web_token="x"), lambda p: None)
    st = u.check()
    assert st["state"] == "check failed" and "offline" in st["detail"]


def test_rollback_needs_previous(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    u = updater.Updater(Config(unlock_pin="1", web_token="x"), lambda p: None)
    assert not u.rollback_async()
    prev = tmp_path / "old"
    (prev / "blurit").mkdir(parents=True)
    (prev / "blurit" / "__main__.py").write_text("")
    (tmp_path / "BlurIt").mkdir(exist_ok=True)
    (tmp_path / "BlurIt" / "current.json").write_text(json.dumps({"path": "x", "previous": str(prev)}))
    assert u.status()["can_rollback"]
