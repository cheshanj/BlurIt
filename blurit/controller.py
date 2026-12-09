"""The decision logic: should the privacy screen be up right now?

Pure Python with an injectable clock so it can be unit tested anywhere.

Modes:
    auto  - screen goes up while a RustDesk session is connected AND the
            camera has seen someone within the last `hold_seconds`.
    on    - screen forced up (manual override).
    off   - screen forced down (manual override).

Covering early:
    * start_covered: when a session starts, the screen goes up straight away
      and stays up until the camera has had a clear, usable view for
      `start_clear_seconds`, so there is no gap while the camera starts.
    * schedule: during scheduled hours Auto keeps the screen up even before
      you connect (and blocks local input if `schedule_blocks_input`).

Failsafes (so nobody is ever locked out of their own computer):
    * When the RustDesk session ends and stays ended for
      `session_end_grace_seconds`, the mode resets to auto, which means the
      screen comes down (auto needs a session).
    * Typing the unlock PIN on the local keyboard sets mode to off.
    * Input blocking is released after `max_block_minutes` regardless.
    * Input is only blocked while a RustDesk session is connected (so the
      remote side can undo it) or during scheduled hours (the PIN, a RustDesk
      session or Ctrl+Alt+Del still work).
    * If the BlurIt process exits or crashes, Windows removes the input
      hooks and the overlay windows automatically.
"""

from __future__ import annotations

import datetime
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import schedule

log = logging.getLogger(__name__)

MODES = ("auto", "on", "off")


@dataclass
class State:
    mode: str
    session_active: bool
    presence: bool
    last_presence_age: float | None
    screen_on: bool
    input_blocked: bool
    reason: str
    camera_wanted: bool
    scheduled: bool = False


class Controller:
    def __init__(self, cfg, clock: Callable[[], float] = time.monotonic,
                 dispatch_thread: bool = False,
                 wallclock: Callable[[], datetime.datetime] = datetime.datetime.now,
                 h24: bool = True):
        """With ``dispatch_thread`` listeners run on one dedicated thread that
        always applies the newest state; otherwise they run inline, serialized
        by a lock. Either way an older state can never be applied after a newer
        one."""
        self.cfg = cfg
        self.clock = clock
        self.wallclock = wallclock
        self.h24 = h24
        self._lock = threading.RLock()
        self._mode = "auto"
        self._session = False
        self._session_lost_at: float | None = None
        self._last_presence: float | None = None
        self._presence_now = False
        self._block_started: float | None = None
        self._viewers = 0
        self._viewer_until = 0.0
        self._camera_blocked = False
        self._latched = False
        self._checking = False            # session just started: covered until the camera looks clear
        self._clear_since: float | None = None
        self._last_frame_at = 0.0
        self._off_from_pin = False        # local PIN turned it off while no session was connected
        # called (outside locks) when a session has been gone for the grace
        # period, just before everything is released; the app locks Windows here
        self.on_session_expired: Callable[[bool], None] | None = None
        self._listeners: list[Callable[[State], None]] = []
        self._last_state: State | None = None
        self._notify_lock = threading.Lock()
        self._dirty = threading.Event()
        self._dispatching = dispatch_thread
        if dispatch_thread:
            threading.Thread(target=self._dispatch_loop, name="state-dispatch",
                             daemon=True).start()

    # ---- inputs ------------------------------------------------------------
    def set_mode(self, mode: str, source: str = "") -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        with self._lock:
            self._mode = mode
            self._latched = False
            self._off_from_pin = mode == "off" and source == "pin" and not self._session
            if mode != "on":
                self._block_started = None
        self._notify()

    def toggle(self) -> None:
        with self._lock:
            on = self.state().screen_on
        self.set_mode("off" if on else "on")

    def set_session(self, active: bool) -> None:
        with self._lock:
            now = self.clock()
            if active and not self._session:
                if self.cfg.start_covered:
                    self._checking = True
                    self._clear_since = None
                if self._off_from_pin:
                    # someone at the PC switched it off with the PIN; a new
                    # remote session starts protected again
                    self._mode = "auto"
                    self._off_from_pin = False
            if active:
                self._session_lost_at = None
            elif self._session and not active:
                self._session_lost_at = now
            self._session = active
        self._notify()

    FRAME_GAP = 1.0   # a pause longer than this between frames restarts the clear-view timer

    def report_presence(self, present: bool, usable: bool = True) -> None:
        """One camera frame's result. ``usable`` is False for a dark or blank
        frame, which can't show that the room is clear."""
        with self._lock:
            now = self.clock()
            self._presence_now = present
            if present:
                self._last_presence = now
            if present or not usable:
                self._clear_since = None
            elif self._clear_since is None or now - self._last_frame_at > self.FRAME_GAP:
                self._clear_since = now        # first clear frame, or frames had stalled
            self._last_frame_at = now
            # the start-of-session check only ends on a fresh, clear frame
            if self._checking and self._clear_since is not None \
                    and now - self._clear_since >= self.cfg.start_clear_seconds:
                self._checking = False
        self._notify()

    def report_camera_blocked(self, blocked: bool) -> None:
        with self._lock:
            self._camera_blocked = blocked
        self._notify()

    def viewer_change(self, delta: int) -> None:
        with self._lock:
            self._viewers = max(0, self._viewers + delta)
        self._notify()

    def viewer_ping(self, seconds: float = 5.0) -> None:
        """A web viewer fetched a frame; keep the camera on a little longer."""
        with self._lock:
            was = self.clock() < self._viewer_until
            self._viewer_until = self.clock() + seconds
        if not was:
            self._notify()

    def seed(self, mode: str, session: bool, screen_on: bool) -> None:
        """Start from a previous instance's state (seamless update handoff)."""
        with self._lock:
            self._mode = mode if mode in MODES else "auto"
            self._session = session
            if screen_on and self._mode == "auto":
                self._last_presence = self.clock()   # hold it up until the camera is back
        self._notify()

    def pin_unlocked(self) -> None:
        self.set_mode("off", source="pin")

    def tick(self) -> None:
        """Call periodically (e.g. every 0.5 s) to apply time based rules."""
        with self._lock:
            now = self.clock()
            expired = (not self._session and self._session_lost_at is not None
                       and now - self._session_lost_at >= self.cfg.session_end_grace_seconds)
            was_on = expired and self.state().screen_on
        if expired:
            if self.on_session_expired:
                try:
                    self.on_session_expired(was_on)
                except Exception:
                    log.exception("session-expired hook failed")
            with self._lock:
                self._session_lost_at = None
                self._mode = "auto"
                self._latched = False
                self._checking = False
                self._block_started = None
        self._notify()

    # ---- outputs -----------------------------------------------------------
    def add_listener(self, fn: Callable[[State], None]) -> None:
        self._listeners.append(fn)

    def state(self) -> State:
        with self._lock:
            now = self.clock()
            cfg = self.cfg
            age = None if self._last_presence is None else now - self._last_presence
            recent = self._presence_now or (age is not None and age <= cfg.hold_seconds)
            # treat the grace period after a dropped session as "still connected"
            session = self._session or self._session_lost_at is not None
            session_ok = session or not cfg.require_rustdesk_session

            sched_end = None
            if cfg.schedule_enabled:
                wall = self.wallclock()
                sched_end = schedule.active_until(cfg.schedule, wall)
            scheduled = sched_end is not None
            sched_reason = ("scheduled privacy until " + schedule.describe_until(sched_end, wall, self.h24)
                            if scheduled else "")

            if self._mode == "on":
                screen, reason = True, "manual on"
            elif self._mode == "off":
                screen, reason = False, "manual off"
            elif not session_ok:
                screen, reason = (True, sched_reason) if scheduled else (False, "no remote session")
            elif recent:
                screen, reason = True, "someone detected"
                if cfg.latch and session:
                    self._latched = True
            elif cfg.fail_closed and self._camera_blocked and session:
                screen, reason = True, "camera covered or unavailable"
            elif self._checking and session and cfg.start_covered:
                screen, reason = True, "you just connected: checking the camera"
            elif self._latched and session and cfg.latch:
                screen, reason = True, "kept on until you switch it off"
            elif scheduled:
                screen, reason = True, sched_reason
            else:
                screen, reason = False, "nobody detected"

            may_block = session or (scheduled and cfg.schedule_blocks_input and self._mode == "auto")
            blocked = bool(screen and cfg.block_local_input and may_block)
            if blocked:
                if self._block_started is None:
                    self._block_started = now
                limit = cfg.max_block_minutes * 60
                if limit > 0 and now - self._block_started >= limit:
                    blocked = False
                    reason += " (input block time limit reached)"
            else:
                self._block_started = None

            camera = (not cfg.camera_only_when_needed or session or self._viewers > 0
                      or now < self._viewer_until
                      or self._mode == "on" or (self._mode == "auto" and session_ok))
            return State(self._mode, self._session, self._presence_now, age,
                         screen, blocked, reason, camera, scheduled)

    def refresh(self) -> None:
        """Re-deliver the current state to listeners even if nothing changed."""
        with self._notify_lock:
            self._last_state = None
        self._notify()

    def _notify(self) -> None:
        if self._dispatching:
            self._dirty.set()
            return
        with self._notify_lock:
            self._apply_latest()

    def _dispatch_loop(self) -> None:
        while True:
            self._dirty.wait()
            self._dirty.clear()
            with self._notify_lock:
                self._apply_latest()

    def _apply_latest(self) -> None:
        # caller holds _notify_lock, so listeners see states strictly in order
        st = self.state()
        key = (st.mode, st.session_active, st.screen_on, st.input_blocked,
               st.camera_wanted, st.reason)
        last = self._last_state
        if last is not None and key == (last.mode, last.session_active, last.screen_on,
                                        last.input_blocked, last.camera_wanted, last.reason):
            return
        self._last_state = st
        for fn in list(self._listeners):
            try:
                fn(st)
            except Exception:  # listeners must never break the controller
                log.exception("listener failed")
