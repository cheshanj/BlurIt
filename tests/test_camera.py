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
