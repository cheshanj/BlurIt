"""Detect whether a RustDesk remote session is connected to this computer.

RustDesk's own processes are found by name. A session counts as connected
when one of them holds an established TCP connection that belongs to a
session:

* direct IP access (the usual setup over Tailscale): local port 21118
* relay server: remote port 21117
* anything else (e.g. a hole-punched peer connection) while RustDesk's
  connection-manager process (``rustdesk.exe --cm``) is running

Connections to the ID/rendezvous server (ports 21115/21116) don't count, so
a connection manager left behind after you disconnect doesn't keep the
session "connected".
"""

from __future__ import annotations

import logging
import threading

import psutil

log = logging.getLogger(__name__)

DIRECT_PORT = 21118
RELAY_PORT = 21117
RENDEZVOUS_PORTS = {21114, 21115, 21116}


def _rustdesk_processes(names: set[str]) -> tuple[set[int], bool]:
    # Runs every second. Reading a command line is slow on Windows, so only
    # RustDesk's own processes are asked for theirs.
    pids, cm = set(), False
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() not in names:
                continue
            pids.add(p.pid)
            cmd = p.cmdline() or []
            if any(arg.lower() == "--cm" for arg in cmd[1:]):
                cm = True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids, cm


def session_from_connections(conns, pids: set[int], cm_running: bool) -> tuple[bool, str]:
    """Return (connected, why) from a list of psutil connections."""
    other_peer = None
    for c in conns:
        if c.status != psutil.CONN_ESTABLISHED or not c.raddr or not c.laddr:
            continue
        if c.laddr.port == DIRECT_PORT:
            return True, f"direct connection from {c.raddr.ip}"
        if c.pid not in pids:
            continue
        if c.raddr.port == RELAY_PORT:
            return True, f"relay connection via {c.raddr.ip}"
        if c.raddr.port not in RENDEZVOUS_PORTS and not c.raddr.ip.startswith("127."):
            other_peer = f"{c.raddr.ip}:{c.raddr.port}"
    if cm_running and other_peer:
        return True, f"peer connection {other_peer} with connection manager open"
    why = "connection manager open but no session connection" if cm_running else "no session connection"
    return False, why


def session_status(names) -> tuple[bool, str]:
    pids, cm = _rustdesk_processes({n.lower() for n in names})
    if not pids:
        return False, "RustDesk is not running"
    try:
        conns = psutil.net_connections(kind="tcp")
    except (psutil.AccessDenied, OSError):
        return cm, "can't read connections; using the connection-manager check"
    return session_from_connections(conns, pids, cm)


def rustdesk_session_active(names) -> bool:
    return session_status(names)[0]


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
        self.why = ""
        while not self._stop.is_set():
            try:
                if self.forced is not None:
                    active, why = self.forced, "simulated"
                else:
                    active, why = session_status(self.cfg.rustdesk_process_names)
            except Exception:
                log.exception("session check failed")
                active, why = False, "session check failed"
            if active != last:
                log.info("RustDesk session %s (%s)", "connected" if active else "not connected", why)
                last = active
            self.why = why
            self.controller.set_session(active)
            self.controller.tick()
            self._stop.wait(self.interval)
