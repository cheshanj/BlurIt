"""Small Windows helpers (all no-ops elsewhere)."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)
WIN = sys.platform == "win32"


def local_dir() -> Path:
    """Per-user, per-machine folder for code versions and runtime files."""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(Path.home(), ".local", "share")
    p = Path(base) / "BlurIt"
    p.mkdir(parents=True, exist_ok=True)
    return p


def run_dir() -> Path:
    p = local_dir() / "run"
    p.mkdir(parents=True, exist_ok=True)
    return p


def lock_workstation() -> bool:
    """Lock the PC (same as Win+L). Safe: the owner signs back in with their password."""
    if not WIN:
        log.info("lock_workstation: not on Windows")
        return False
    import ctypes
    ok = bool(ctypes.windll.user32.LockWorkStation())
    log.warning("workstation %s", "locked" if ok else "lock FAILED")
    return ok


class CursorHider:
    """Hide the mouse pointer on the local screens.

    Uses the Magnification API (MagShowSystemCursor), which hides the pointer
    sprite that Windows draws on the monitors. RustDesk reads the pointer's
    position and shape separately and draws it in the viewer itself, so the
    remote side keeps its pointer.
    """

    def __init__(self):
        self.hidden = False
        self.available = False
        self._mag = None
        if not WIN:
            return
        try:
            import ctypes
            self._mag = ctypes.WinDLL("Magnification")
            self._mag.MagInitialize.restype = ctypes.c_bool
            self._mag.MagShowSystemCursor.restype = ctypes.c_bool
            self._mag.MagShowSystemCursor.argtypes = [ctypes.c_bool]
            self.available = bool(self._mag.MagInitialize())
        except Exception:
            log.exception("magnification API unavailable; cursor can't be hidden")

    def set_hidden(self, hidden: bool) -> None:
        if not self.available or hidden == self.hidden:
            return
        if self._mag.MagShowSystemCursor(not hidden):
            self.hidden = hidden
            log.info("local mouse pointer %s", "hidden" if hidden else "shown")
        else:
            log.warning("MagShowSystemCursor failed")

    def close(self) -> None:
        self.set_hidden(False)
        if self.available:
            try:
                self._mag.MagUninitialize()
            except Exception:
                pass


def force_show_cursor() -> None:
    """Used by the supervisor after a crash, in case the pointer was left hidden."""
    h = CursorHider()
    if h.available:
        h.hidden = True
        h.set_hidden(False)
        h.close()


def pid_alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except Exception:
        return False
