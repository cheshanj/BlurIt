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


def fake_github(monkeypatch, init_py):
    import base64
    commit = {"sha": "f" * 40, "commit": {"message": "Better things\n\nbody",
                                           "committer": {"date": "2026-12-09T20:00:00Z"}}}

    def fake(url, timeout=15):
        if "/contents/" in url:
            if init_py is None:
                raise OSError("404")
            return {"content": base64.b64encode(init_py.encode()).decode()}
        return commit
    monkeypatch.setattr(updater, "_http_json", fake)


def test_check_reports_available(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    fake_github(monkeypatch, '__version__ = "99.0.0"\n')
    u = updater.Updater(Config(unlock_pin="1", web_token="x"), lambda p: None)
    st = u.check()
    assert st["available"] and st["latest"]["message"] == "Better things"
    assert st["latest"]["version"] == "99.0.0"
    assert u.state == "update available"


def test_branch_without_blurit_is_not_offered(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    fake_github(monkeypatch, None)
    u = updater.Updater(Config(unlock_pin="1", web_token="x"), lambda p: None)
    st = u.check()
    assert not st["available"] and "doesn't contain BlurIt" in st["detail"]


def test_older_version_is_not_offered(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    fake_github(monkeypatch, '__version__ = "0.0.1"\n')
    u = updater.Updater(Config(unlock_pin="1", web_token="x"), lambda p: None)
    assert not u.check()["available"]


def test_same_version_from_manual_install_is_offered(monkeypatch, tmp_path):
    from blurit import __version__
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    fake_github(monkeypatch, f'__version__ = "{__version__}"\n')
    u = updater.Updater(Config(unlock_pin="1", web_token="x"), lambda p: None)
    assert u.check()["available"]       # manual install has no known commit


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


@pytest.mark.parametrize("valid", [True, False])
def test_stage_beside_existing_folder(monkeypatch, tmp_path, valid):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    fake_github(monkeypatch, '__version__ = "99.0"')
    versions = updater.versions_dir()
    old = versions / ("f" * 12)
    old.mkdir()
    marker = old / "keep.txt"
    marker.write_text("existing")
    source = {"src/requirements.txt": (updater.CODE_DIR / "requirements.txt").read_bytes()}
    if valid:
        source["src/blurit/__main__.py"] = "pass"
    monkeypatch.setattr(updater, "_http_bytes", lambda url: make_zip(source))
    received = []
    app = updater.Updater(Config(), received.append)
    app._busy.acquire()
    app._install()
    assert marker.read_text() == "existing"
    if valid:
        target, = received
        assert target != old and target.parent == versions
        assert updater.build_info(target)["sha"] == "f" * 40
    else:
        assert app.state == "failed" and not received
        assert list(versions.iterdir()) == [old]
