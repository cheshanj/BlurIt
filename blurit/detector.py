"""Presence detection from webcam frames: motion, faces and bodies.

Frames are processed in memory only. Nothing is ever written to disk.
"""

from __future__ import annotations

import logging
import time

import cv2
import numpy as np

log = logging.getLogger(__name__)


class PresenceDetector:
    # With a perfectly still picture and nobody in it, look for people only
    # this often. The first small movement brings back the full rate at once.
    IDLE_CHECK_SECONDS = 2.0
    STILL_SECONDS = 5.0
    STILL_FRACTION = 0.001

    def __init__(self, cfg, clock=time.monotonic):
        self.cfg = cfg
        self.clock = clock
        self._bg = cv2.createBackgroundSubtractorMOG2(history=300, varThreshold=32,
                                                      detectShadows=False)
        self._kernel = np.ones((5, 5), np.uint8)
        self.person_supported = hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "HOGDescriptor")
        if self.person_supported:
            face_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            upper_path = cv2.data.haarcascades + "haarcascade_upperbody.xml"
            self._face = cv2.CascadeClassifier(face_path)
            self._upper = cv2.CascadeClassifier(upper_path)
            self._hog = cv2.HOGDescriptor()
            self._hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        else:
            log.warning("this OpenCV build has no face/body detectors (install opencv-python<5); "
                        "falling back to motion detection only")
        self._motion_since: float | None = None
        self._last_person_check = 0.0
        self._last_person_result = False
        self._last_stir_at: float | None = None
        self.boxes: list[tuple[int, int, int, int]] = []
        self.motion_fraction = 0.0
        self.covered = False

    def reset(self) -> None:
        self._bg = cv2.createBackgroundSubtractorMOG2(history=300, varThreshold=32,
                                                      detectShadows=False)
        self._motion_since = None
        self._last_person_result = False
        self._last_stir_at = None

    # -------------------------------------------------------------------------
    def motion(self, gray_small: np.ndarray) -> float:
        mask = self._bg.apply(gray_small)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._kernel)
        return float(np.count_nonzero(mask)) / mask.size

    def person(self, frame_small: np.ndarray, gray_small: np.ndarray) -> bool:
        boxes = []
        eq = cv2.equalizeHist(gray_small)
        faces = self._face.detectMultiScale(eq, scaleFactor=1.15, minNeighbors=5,
                                            minSize=(24, 24))
        boxes += [tuple(int(v) for v in b) for b in faces]
        if not boxes:
            uppers = self._upper.detectMultiScale(eq, scaleFactor=1.1, minNeighbors=4,
                                                  minSize=(48, 48))
            boxes += [tuple(int(v) for v in b) for b in uppers]
        if not boxes:
            rects, weights = self._hog.detectMultiScale(frame_small, winStride=(8, 8),
                                                        padding=(8, 8), scale=1.05)
            boxes += [tuple(int(v) for v in r) for r, w in zip(rects, np.ravel(weights))
                      if w > 0.5]
        self.boxes = boxes
        return bool(boxes)

    def process(self, frame: np.ndarray) -> bool:
        """Return True if the frame (plus recent history) shows someone nearby."""
        now = self.clock()
        h, w = frame.shape[:2]
        scale = 320.0 / w if w > 320 else 1.0
        small = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale != 1.0 else frame
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        mean, std = cv2.meanStdDev(gray)
        self.covered = (float(mean[0][0]) < self.cfg.covered_brightness
                        or float(std[0][0]) < self.cfg.covered_contrast)

        frac = self.motion(gray)
        self.motion_fraction = frac
        if self._last_stir_at is None or frac >= self.STILL_FRACTION:
            self._last_stir_at = now          # far below what counts as motion
        moving = frac >= self.cfg.motion_min_area_fraction
        if moving:
            if self._motion_since is None:
                self._motion_since = now
        else:
            self._motion_since = None
        sustained = (self._motion_since is not None
                     and now - self._motion_since >= self.cfg.motion_sustain_seconds)

        trig = self.cfg.trigger
        if not self.person_supported:
            return moving if trig == "motion" else (sustained or (trig == "person" and moving))
        if trig == "motion":
            return moving

        # run the (slower) person check at a limited rate, and slower still
        # while the room is empty and nothing at all has moved for a while
        interval = self.cfg.person_check_interval
        if not self._last_person_result and now - self._last_stir_at >= self.STILL_SECONDS:
            interval = max(interval, self.IDLE_CHECK_SECONDS)
        due = now - self._last_person_check >= interval
        if due:
            self._last_person_check = now
            self._last_person_result = self.person(small, gray)
            if self._last_person_result and scale != 1.0:
                self.boxes = [(int(x / scale), int(y / scale), int(bw / scale), int(bh / scale))
                              for x, y, bw, bh in self.boxes]
        if trig == "person":
            return self._last_person_result
        return self._last_person_result or sustained
