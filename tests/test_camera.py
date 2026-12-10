from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from blurit import camera
from blurit.config import Config


@pytest.mark.parametrize("scan", [True, False], ids=["camera-picker", "live-camera"])
def test_uses_second_windows_backend_when_first_opens_without_frames(monkeypatch, scan):
    frame = np.full((24, 32, 3), 128, dtype=np.uint8)
    captures = []

    class Capture:
        def __init__(self, index, backend):
            assert index == 0
            self.backend = backend
            self.released = False
            if captures:
                assert captures[-1].released
            captures.append(self)

        def isOpened(self):
            return True

        def set(self, prop, value):
            return True

        def read(self):
            if self.backend == cv2.CAP_DSHOW:
                return False, None
            return True, frame

        def release(self):
            self.released = True

    monkeypatch.setattr(camera, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cv2, "VideoCapture", Capture)
    controller = SimpleNamespace(report_presence=lambda *args, **kwargs: None,
                                 report_camera_blocked=lambda blocked: None)
    webcam = camera.Camera(Config(), controller)
    monkeypatch.setattr(webcam._stop, "wait", lambda timeout: False)

    if scan:
        monkeypatch.setattr(webcam, "SCAN_MAX", 1)
        webcam._run_scan()
        assert [entry["index"] for entry in webcam.scan_status()["found"]] == [0]
        assert webcam.scan_jpeg(0)
    else:
        seen = []

        def process(image):
            seen.append(image)
            webcam.stop()
            return False

        monkeypatch.setattr(webcam.detector, "process", process)
        webcam.set_wanted(True)
        webcam.run()
        assert len(seen) == 1 and seen[0] is frame

    assert [cap.backend for cap in captures] == [cv2.CAP_DSHOW, cv2.CAP_MSMF]
    assert all(cap.released for cap in captures)


def test_explicit_media_foundation_keeps_camera_defaults(monkeypatch):
    frame = np.zeros((16, 16, 3), dtype=np.uint8)
    cap = SimpleNamespace(isOpened=lambda: True, read=lambda: (True, frame))
    opened = []

    def capture(index, backend):
        opened.append((index, backend))
        return cap

    monkeypatch.setattr(camera, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cv2, "VideoCapture", capture)
    webcam = camera.Camera(Config(camera_backend="msmf"), None)
    handle, picture = webcam._open_index(2)
    assert opened == [(2, cv2.CAP_MSMF)]
    assert handle is cap and picture is frame


@pytest.mark.parametrize("width,native_reads,expect_configured", [
    (640, True, False),    # desktop USB webcam gives black frames after set()
    (640, False, True),    # driver needs a requested format before it delivers frames
    (800, True, True),     # respect an explicitly customized format
])
def test_windows_auto_format(monkeypatch, width, native_reads, expect_configured):
    settings = {}
    native_frame = np.full((16, 16, 3), 128, dtype=np.uint8)
    configured_frame = np.zeros_like(native_frame)

    def read():
        if settings:
            return True, configured_frame
        return (True, native_frame) if native_reads else (False, None)

    cap = SimpleNamespace(isOpened=lambda: True, read=read, set=settings.__setitem__)
    monkeypatch.setattr(camera, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cv2, "VideoCapture", lambda index, backend: cap)
    webcam = camera.Camera(Config(camera_width=width), None)
    monkeypatch.setattr(webcam._stop, "wait", lambda timeout: False)
    handle, frame = webcam._open_index(0)
    assert handle is cap
    if expect_configured:
        assert settings == {cv2.CAP_PROP_FRAME_WIDTH: width,
                            cv2.CAP_PROP_FRAME_HEIGHT: 480, cv2.CAP_PROP_FPS: 15}
        assert frame is configured_frame
    else:
        assert not settings
        assert frame is native_frame
