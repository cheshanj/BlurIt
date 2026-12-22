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

from .config import Config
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
        self._reopen = threading.Event()
        self._device_lock = threading.Lock()    # one opener per device at a time
        self._scan: dict = {"state": "idle", "found": [], "time": None}
        self._scan_jpegs: dict[int, bytes] = {}

    # ---- control -------------------------------------------------------------
    def set_wanted(self, wanted: bool) -> None:
        (self._wanted.set if wanted else self._wanted.clear)()

    def stop(self) -> None:
        self._stop.set()
        self._wanted.set()
        self._reopen.set()

    def reopen(self) -> None:
        """Close and reopen the camera, e.g. after camera_index changed."""
        self._reopen.set()

    # ---- finding cameras ----------------------------------------------------------
    SCAN_MAX = 6
    SCAN_KEEP_SECONDS = 300   # thumbnails stay in memory this long, never on disk

    def scan_status(self) -> dict:
        sc = self._scan
        if sc["time"] and time.time() - sc["time"] > self.SCAN_KEEP_SECONDS and sc["state"] == "done":
            self._scan = sc = {"state": "idle", "found": [], "time": None}
            self._scan_jpegs = {}
        return {"state": sc["state"], "found": sc["found"], "current": self.cfg.camera_index}

    def scan_jpeg(self, index: int) -> bytes | None:
        return self._scan_jpegs.get(index)

    def start_scan(self) -> bool:
        if self._scan["state"] == "scanning":
            return False
        self._scan = {"state": "scanning", "found": [], "time": None}
        threading.Thread(target=self._run_scan, name="camera-scan", daemon=True).start()
        return True

    def _run_scan(self) -> None:
        found, jpegs = [], {}
        try:
            for i in range(self.SCAN_MAX):
                frame = self.latest()[1] if i == self.cfg.camera_index else None
                in_use = frame is not None
                if not in_use:
                    with self._device_lock:
                        capture = self._open_index(i)
                        if capture is not None:
                            cap, frame = capture
                            try:
                                for _ in range(11):          # let exposure settle
                                    ok, f = cap.read()
                                    if ok and f is not None:
                                        frame = f
                            finally:
                                cap.release()
                if frame is None:
                    continue
                grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                mean, std = cv2.meanStdDev(grey)
                blank = float(std[0][0]) < self.cfg.covered_contrast or float(mean[0][0]) < self.cfg.covered_brightness
                h, w = frame.shape[:2]
                thumb = cv2.resize(frame, (320, max(1, int(h * 320 / w))))
                ok, buf = cv2.imencode(".jpg", thumb, [cv2.IMWRITE_JPEG_QUALITY, 70])
                if ok:
                    jpegs[i] = buf.tobytes()
                found.append({"index": i, "width": w, "height": h, "blank": blank, "in_use": in_use})
            log.info("camera scan: %s", ", ".join(
                f"#{c['index']} {c['width']}x{c['height']}{' blank' if c['blank'] else ''}" for c in found) or "none found")
        except Exception:
            log.exception("camera scan failed")
        self._scan_jpegs = jpegs
        self._scan = {"state": "done", "found": found, "time": time.time()}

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
        ok, buf = cv2.imencode(".jpg", self.annotate(frame, self.VIEW_WIDTH), [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            return fid, None
        self._jpeg_cache = (fid, buf.tobytes())
        return self._jpeg_cache

    VIEW_WIDTH = 800   # the page never shows it larger; HD frames only cost bandwidth

    def annotate(self, frame: np.ndarray, max_width: int | None = None) -> np.ndarray:
        fh, fw = frame.shape[:2]
        k = 1.0
        if max_width and fw > max_width:
            k = max_width / fw
            out = cv2.resize(frame, (max_width, max(1, round(fh * k))), interpolation=cv2.INTER_AREA)
        else:
            out = frame.copy()
        for box in self.detector.boxes if self.present else []:
            x, y, w, h = (int(v * k) for v in box)
            cv2.rectangle(out, (x, y), (x + w, y + h), (0, 0, 255), 2)
        label = ("COVERED?" if self.blocked else
                 "PERSON/MOTION" if self.present else "clear")
        cv2.putText(out, f"{label}  motion {self.detector.motion_fraction * 100:.1f}%",
                    (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        return out

    # ---- thread --------------------------------------------------------------
    def _open_index(self, index: int) -> tuple[cv2.VideoCapture, np.ndarray] | None:
        backends = (cv2.CAP_DSHOW, cv2.CAP_MSMF) if sys.platform == "win32" else (cv2.CAP_ANY,)
        formats = ("configured",)
        if sys.platform == "win32" and self.cfg.camera_backend in ("msmf", "dshow"):
            backends = (cv2.CAP_MSMF,) if self.cfg.camera_backend == "msmf" else (cv2.CAP_DSHOW,)
            formats = ("native",)
        elif sys.platform == "win32":
            # Some USB cameras return black frames if their default format is overwritten.
            requested = (self.cfg.camera_width, self.cfg.camera_height, self.cfg.camera_fps)
            if requested == (Config.camera_width, Config.camera_height, Config.camera_fps):
                formats = ("native", "configured")
        for backend in backends:
            cap = cv2.VideoCapture(index, backend)
            usable = False
            try:
                if not cap.isOpened():
                    continue
                for capture_format in formats:
                    if capture_format == "configured":
                        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.camera_width)
                        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.camera_height)
                        cap.set(cv2.CAP_PROP_FPS, self.cfg.camera_fps)
                    for _ in range(12):
                        if self._stop.is_set():
                            return None
                        ok, frame = cap.read()
                        if ok and frame is not None:
                            usable = True
                            return cap, frame
                        self._stop.wait(0.05)
            except cv2.error:
                log.debug("camera %d backend %d failed", index, backend, exc_info=True)
            finally:
                if not usable:
                    cap.release()
        return None

    def run(self) -> None:
        misses = 0
        while not self._stop.is_set():
            self._wanted.wait()
            if self._stop.is_set():
                break
            self._reopen.clear()
            index = self.cfg.camera_index
            with self._device_lock:
                capture = self._open_index(index)
            if self._stop.is_set():
                if capture is not None:
                    capture[0].release()
                break
            if capture is None:
                misses += 1
                error = f"cannot read frames from camera {index}"
                if error != self.error:           # say it once, not on every retry
                    log.warning("%s; still trying", error)
                self.error = error
                self._set_blocked(True)
                # retry; meanwhile (fail closed) the privacy screen stays up
                self._reopen.wait(min(5 * misses, 15))
                if not self._wanted.is_set():
                    self._set_blocked(False)
                continue
            misses = 0
            cap, first_frame = capture
            self.error = None
            log.info("camera %d opened", index)
            self.detector.reset()
            failures = 0
            period = 1.0 / max(1, self.cfg.camera_fps)
            try:
                while self._wanted.is_set() and not self._stop.is_set() and not self._reopen.is_set():
                    t0 = time.monotonic()
                    if first_frame is not None:
                        ok, frame = True, first_frame
                        first_frame = None
                    else:
                        try:
                            ok, frame = cap.read()
                        except cv2.error:
                            self.error = "camera read failed"
                            log.warning(self.error, exc_info=True)
                            self._set_blocked(True)
                            self._reopen.wait(1)
                            break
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
                    self.controller.report_presence(present, usable=not self.detector.covered)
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
                self.controller.report_presence(False, usable=False)
                if not self._wanted.is_set() or self._stop.is_set():
                    # closed on purpose: not a blocked camera
                    self._set_blocked(False)
                log.info("camera closed")
