"""Detect whether a RustDesk remote session is connected to this computer.

Two signals, either one counts:

* RustDesk starts a connection-manager process (``rustdesk.exe --cm``) in
  the logged-in user's session while someone is connected.
* With "direct IP access" (the usual setup over Tailscale) the viewer holds
  an established TCP connection to local port 21118.
"""

from __future__ import annotations

import logging
import threading

import psutil

log = logging.getLogger(__name__)

DIRECT_PORT = 21118


def _cm_running(names: set[str]) -> bool:
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            name = (p.info["name"] or "").lower()
            if name not in names:
                continue
            cmd = p.info["cmdline"] or []
            if any(arg.lower() == "--cm" for arg in cmd[1:]):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def _direct_connection() -> bool:
    try:
        conns = psutil.net_connections(kind="tcp")
    except (psutil.AccessDenied, OSError):
        return False
    for c in conns:
        if c.status == psutil.CONN_ESTABLISHED and c.laddr and c.laddr.port == DIRECT_PORT and c.raddr:
            return True
    return False


def rustdesk_session_active(names) -> bool:
    names = {n.lower() for n in names}
    return _cm_running(names) or _direct_connection()


class SessionWatcher(threading.Thread):
    def __init__(self, cfg, controller, interval: float = 1.0):
        super().__init__(name="session", daemon=True)
        self.cfg = cfg
        self.controller = controller
        self.interval = interval
        self._stop = threading.Event()
        self.forced: bool | None = None   # for testing / --simulate-session

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        last = None
        while not self._stop.is_set():
            try:
                active = self.forced if self.forced is not None else \
                    rustdesk_session_active(self.cfg.rustdesk_process_names)
            except Exception:
                log.exception("session check failed")
                active = False
            if active != last:
                log.info("RustDesk session %s", "connected" if active else "not connected")
                last = active
            self.controller.set_session(active)
            self.controller.tick()
            self._stop.wait(self.interval)
