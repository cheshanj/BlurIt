"""Webcam capture thread.

Opens the camera only while it is wanted, runs presence detection on each
frame and keeps the latest frame in memory for the overlay preview and the
web stream. Frames are never saved or recorded.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

import cv2
import numpy as np

from .detector import PresenceDetector

log = logging.getLogger(__name__)


class Camera(threading.Thread):
    def __init__(self, cfg, controller):
        super().__init__(name="camera", daemon=True)
        self.cfg = cfg
        self.controller = controller
        self.detector = PresenceDetector(cfg)
        self._wanted = threading.Event()
        self._stop = threading.Event()
        self._frame_lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._frame_id = 0
        self._jpeg_cache: tuple[int, bytes] | None = None
        self.error: str | None = None
        self.present = False
        self.blocked = False
        self._covered_since: float | None = None

    # ---- control -------------------------------------------------------------
    def set_wanted(self, wanted: bool) -> None:
        (self._wanted.set if wanted else self._wanted.clear)()

    def stop(self) -> None:
        self._stop.set()
        self._wanted.set()

    def _set_blocked(self, blocked: bool) -> None:
        if blocked != self.blocked:
            log.warning("camera %s", "BLOCKED / unavailable" if blocked else "OK again")
        self.blocked = blocked
        self.controller.report_camera_blocked(blocked)

    # ---- frame access (in memory only) ---------------------------------------
    def latest(self) -> tuple[int, np.ndarray | None]:
        with self._frame_lock:
            return self._frame_id, self._frame

    def latest_jpeg(self, quality: int = 75) -> tuple[int, bytes | None]:
        fid, frame = self.latest()
        if frame is None:
            return fid, None
        cache = self._jpeg_cache
        if cache and cache[0] == fid:
            return cache
        ok, buf = cv2.imencode(".jpg", self.annotate(frame), [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            return fid, None
        self._jpeg_cache = (fid, buf.tobytes())
        return self._jpeg_cache

    def annotate(self, frame: np.ndarray) -> np.ndarray:
        out = frame.copy()
        for x, y, w, h in self.detector.boxes if self.present else []:
            cv2.rectangle(out, (x, y), (x + w, y + h), (0, 0, 255), 2)
        label = ("COVERED?" if self.blocked else
                 "PERSON/MOTION" if self.present else "clear")
        cv2.putText(out, f"{label}  motion {self.detector.motion_fraction * 100:.1f}%",
                    (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        return out

    # ---- thread --------------------------------------------------------------
    def _open(self):
        backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
        cap = cv2.VideoCapture(self.cfg.camera_index, backend)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(self.cfg.camera_index)
        if not cap.isOpened():
            return None
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.camera_width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.camera_height)
        cap.set(cv2.CAP_PROP_FPS, self.cfg.camera_fps)
        return cap

    def run(self) -> None:
        while not self._stop.is_set():
            self._wanted.wait()
            if self._stop.is_set():
                break
            cap = self._open()
            if cap is None:
                self.error = f"cannot open camera {self.cfg.camera_index}"
                log.warning(self.error)
                self._set_blocked(True)
                # retry; meanwhile (fail closed) the privacy screen stays up
                self._stop.wait(5)
                if not self._wanted.is_set():
                    self._set_blocked(False)
                continue
            self.error = None
            log.info("camera opened")
            self.detector.reset()
            failures = 0
            period = 1.0 / max(1, self.cfg.camera_fps)
            try:
                while self._wanted.is_set() and not self._stop.is_set():
                    t0 = time.monotonic()
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        failures += 1
                        if failures > 30:
                            self.error = "camera stopped delivering frames"
                            log.warning(self.error)
                            self._set_blocked(True)
                            break
                        time.sleep(0.05)
                        continue
                    failures = 0
                    present = self.detector.process(frame)
                    self.present = present
                    if self.detector.covered:
                        if self._covered_since is None:
                            self._covered_since = t0
                        if t0 - self._covered_since >= self.cfg.covered_seconds:
                            self.error = "camera looks covered or too dark"
                            self._set_blocked(True)
                    else:
                        self._covered_since = None
                        if self.blocked:
                            self.error = None
                            self._set_blocked(False)
                    with self._frame_lock:
                        self._frame = frame
                        self._frame_id += 1
                    self.controller.report_presence(present)
                    dt = time.monotonic() - t0
                    if dt < period:
                        time.sleep(period - dt)
            finally:
                cap.release()
                with self._frame_lock:
                    self._frame = None
                    self._frame_id += 1
                self.present = False
                self._covered_since = None
                self.controller.report_presence(False)
                if not self._wanted.is_set() or self._stop.is_set():
                    # closed on purpose: not a blocked camera
                    self._set_blocked(False)
                log.info("camera closed")
