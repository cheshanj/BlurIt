"""Wires everything together.

``python -m blurit``            supervisor (keeps a worker running, does updates)
``python -m blurit --worker``   the app itself: camera, overlay, input blocking, web
``python -m blurit --no-supervisor``  run the app directly (development)
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

from . import __version__, logo, themes
from .config import HEADS_UP_POSITIONS, Config

log = logging.getLogger("blurit")

# on/off settings the control page may change
SETTINGS = ("show_camera_preview", "hide_cursor", "latch", "lock_on_session_end",
            "start_covered", "schedule_enabled", "schedule_blocks_input", "heads_up")
# number settings: (lowest, highest)
NUMBERS = {"motion_min_area_fraction": (0.001, 0.2), "motion_sustain_seconds": (0.0, 30.0),
           "hold_seconds": (1.0, 600.0)}
TRIGGERS = ("person_or_motion", "person", "motion")


class App:
    def __init__(self, cfg: Config, config_path, simulate_session: bool | None = None,
                 takeover_from: int | None = None):
        from .camera import Camera
        from .controller import Controller
        from .inputblock import InputBlocker
        from .overlay import Overlay
        from .session import SessionWatcher
        from .updater import Updater
        from .web import WebServer
        from .winutil import run_dir

        self.cfg = cfg
        self.config_path = Path(config_path)
        self.takeover_from = takeover_from
        self.run_dir = run_dir()
        self.pid = os.getpid()
        # The supervisor may know us by our parent's process id: on Windows a
        # venv's python.exe is a small launcher that starts the real Python as
        # a child. Status files are written under both ids so it always matches.
        self.ids = sorted({self.pid, os.getppid()})
        self._armed = None
        self._stopping = False
        # while a new instance starts next to the old one during an update,
        # only the old one may use the camera
        self._waiting_for_old = bool(takeover_from)
        self.controller = Controller(cfg, dispatch_thread=True, h24=themes.uses_24h_clock())
        self.controller.on_session_expired = self._session_expired
        self.camera = Camera(cfg, self.controller)
        self.session = SessionWatcher(cfg, self.controller)
        if simulate_session is not None:
            self.session.forced = simulate_session
        self.overlay = Overlay(cfg, self.camera)
        self.blocker = InputBlocker(cfg,
                                    on_unlock=self._pin_unlock,
                                    on_hotkey=self._hotkey,
                                    on_pin_change=self.overlay.set_pin_status)
        self.updater = Updater(cfg, self.begin_handoff)
        self.web = WebServer(self) if cfg.web_enabled else None
        self.controller.add_listener(self._apply)
        self._tray = None
        self._tray_active = False

    # ---- callbacks ---------------------------------------------------------------
    def _pin_unlock(self):
        log.warning("privacy screen unlocked with the local PIN")
        self.controller.pin_unlocked()

    def _hotkey(self):
        log.info("hotkey pressed")
        self.controller.toggle()

    def _session_expired(self, was_on: bool):
        """RustDesk has been gone for the grace period: lock first, then release."""
        if self.cfg.lock_on_session_end:
            from .winutil import lock_workstation
            log.warning("RustDesk session ended; locking Windows")
            lock_workstation()
            time.sleep(1.5)   # let the lock screen come up before the overlay goes

    def _set_armed(self, armed: bool):
        """Tell the supervisor whether a crash right now should lock the PC."""
        if armed == self._armed:
            return
        self._armed = armed
        try:
            for i in self.ids:
                flag = self.run_dir / f"armed-{i}"
                if armed:
                    flag.write_text("1")
                else:
                    flag.unlink(missing_ok=True)
        except OSError:
            log.exception("cannot write armed flag")

    def _apply(self, st):
        if self._stopping:
            return
        log.info("state: mode=%s session=%s screen=%s input_blocked=%s (%s)",
                 st.mode, st.session_active, st.screen_on, st.input_blocked, st.reason)
        self._set_armed(st.session_active or st.screen_on or st.input_blocked)
        if not self._waiting_for_old:
            self.camera.set_wanted(st.camera_wanted)
        # show the overlay before blocking input, and unblock before hiding it
        self.overlay.set_heads_up(st.reason)
        if st.screen_on:
            self.overlay.set_visible(True)
        if st.input_blocked and not self.blocker.blocking:
            self.overlay.set_pin_status(0, False)
        self.blocker.set_blocking(st.input_blocked)
        if not st.input_blocked:
            self.overlay.clear_pin_status()
        if not st.screen_on:
            self.overlay.set_visible(False)
        if self._tray is not None:
            try:
                if st.screen_on != self._tray_active:
                    self._tray_active = st.screen_on
                    self._tray.icon = logo.tray_image(64, active=st.screen_on)
                    self._tray.title = "BlurIt: privacy screen " + ("ON" if st.screen_on else "off")
                self._tray.update_menu()
            except Exception:
                pass

    # ---- status & settings -------------------------------------------------------
    def status(self) -> dict:
        st = self.controller.state()
        return {
            "version": __version__,
            "mode": st.mode,
            "screen_on": st.screen_on,
            "input_blocked": st.input_blocked,
            "reason": st.reason,
            "session_active": st.session_active,
            "presence": st.presence,
            "seconds_since_presence": st.last_presence_age,
            "windows_camera_modes": sys.platform == "win32",
            "camera_running": self.camera.latest()[1] is not None,
            "camera_blocked": self.camera.blocked,
            "camera_error": self.camera.error,
            "capture_excluded": self.overlay.capture_excluded,
            "input_blocking_available": sys.platform == "win32",
            "cursor_hiding_available": self.overlay.cursor.available,
            "hotkey": self.cfg.hotkey,
            "settings": {k: getattr(self.cfg, k) for k in
                         SETTINGS + tuple(NUMBERS) + ("overlay_theme", "trigger", "schedule", "camera_index",
                                                      "camera_backend", "heads_up_position")},
            "scheduled": st.scheduled,
            "cameras": self.camera.scan_status(),
            "themes": themes.catalog(),
            "update": self.updater.status(),
        }

    def change_settings(self, changes: dict) -> None:
        """Apply settings from the control page. Raises ValueError (nothing is
        changed) if any value is unusable."""
        from .schedule import clean_rules
        updates = {}
        for k, v in changes.items():
            if k in SETTINGS and isinstance(v, bool):
                updates[k] = v
            elif k in NUMBERS and isinstance(v, (int, float)) and not isinstance(v, bool):
                lo, hi = NUMBERS[k]
                updates[k] = min(hi, max(lo, float(v)))
            elif k == "trigger" and v in TRIGGERS:
                updates[k] = v
            elif k == "overlay_theme" and v in themes.THEMES:
                updates[k] = v
            elif k == "heads_up_position" and v in HEADS_UP_POSITIONS:
                updates[k] = v
            elif k == "schedule":
                updates[k] = clean_rules(v)
            elif k == "camera_backend" and v in ("auto", "msmf", "dshow"):
                updates[k] = v
            elif k == "camera_index" and isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 9:
                updates[k] = v
            else:
                raise ValueError(f"can't set {k} to {v!r}")
        old_camera = (self.cfg.camera_index, self.cfg.camera_backend)
        for k, v in updates.items():
            setattr(self.cfg, k, v)
            log.info("setting %s = %s", k, v)
        self.cfg.save(self.config_path)
        if (self.cfg.camera_index, self.cfg.camera_backend) != old_camera:
            self.camera.reopen()
        self.overlay.apply_theme()
        self.overlay.set_preview_visible(self.cfg.show_camera_preview)
        self.overlay.apply_cursor_setting()
        self.controller.refresh()

    def lock_now(self, source: str = "web") -> None:
        from .winutil import lock_workstation
        log.warning("locking Windows now (requested from %s)", source)
        lock_workstation()

    def change_pin(self, pin: str | None) -> str:
        """Set a new unlock PIN (4 to 12 digits); None makes a random 6 digit one."""
        import secrets
        if pin is None:
            pin = "".join(secrets.choice("0123456789") for _ in range(6))
        pin = str(pin).strip()
        # ASCII only: the keyboard hook turns number keys into 0-9
        if not (pin.isascii() and pin.isdigit() and 4 <= len(pin) <= 12):
            raise ValueError("the PIN must be 4 to 12 digits")
        self.cfg.unlock_pin = pin
        self.blocker.pin.pin = pin
        self.blocker.pin.digits = ""
        self.cfg.save(self.config_path)
        log.info("unlock PIN changed")
        return pin

    # ---- seamless update handoff (old side) ----------------------------------------
    def begin_handoff(self, new_dir: Path) -> None:
        """Ask the supervisor to start new_dir's code, which takes over from us."""
        if not os.environ.get("BLURIT_SUPERVISED"):
            raise RuntimeError("updates need BlurIt to run under its supervisor "
                               "(start it with 'python -m blurit')")
        st = self.controller.state()
        handoff = {"mode": st.mode, "session": st.session_active, "screen_on": st.screen_on,
                   "input_blocked": st.input_blocked, "time": time.time()}
        (self.run_dir / f"handoff-{self.pid}.json").write_text(json.dumps(handoff), encoding="utf-8")
        ready = self.run_dir / f"ready-for-{self.pid}"
        ready.unlink(missing_ok=True)
        req = self.run_dir / "update.json"
        req.write_text(json.dumps({"path": str(new_dir), "old_pid": self.pid}), encoding="utf-8")
        log.info("handoff requested to %s; waiting for the new version", new_dir)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if ready.exists():
                log.info("new version is up; this instance is exiting")
                ready.unlink(missing_ok=True)
                self.shutdown(handoff=True)
                return
            time.sleep(0.2)
        req.unlink(missing_ok=True)
        raise RuntimeError("the new version didn't start in time; still running the old one")

    # ---- seamless update handoff (new side) ----------------------------------------
    def _takeover(self) -> None:
        from .winutil import pid_alive
        old = self.takeover_from
        try:
            data = json.loads((self.run_dir / f"handoff-{old}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if data:
            self.controller.seed(data.get("mode", "auto"), bool(data.get("session")),
                                 bool(data.get("screen_on")))
        self.controller.refresh()
        time.sleep(1.0)   # our overlay windows and hooks are up now
        (self.run_dir / f"ready-for-{old}").write_text("1")
        deadline = time.monotonic() + 120
        while pid_alive(old) and time.monotonic() < deadline:
            time.sleep(0.2)
        if pid_alive(old):
            log.error("old instance %s did not exit; giving up", old)
            self.shutdown()
            return
        log.info("took over from %s", old)
        self._waiting_for_old = False
        self.overlay.refresh_cursor()     # the old copy restored the pointer as it left
        self._start_services()
        self.controller.refresh()

    # ---- tray --------------------------------------------------------------------
    def _start_tray(self):
        try:
            import pystray
        except ImportError:
            log.info("pystray not installed; no tray icon")
            return
        self._tray_active = self.controller.state().screen_on
        img = logo.tray_image(64, active=self._tray_active)

        def mode_item(m):
            return pystray.MenuItem(m.capitalize(), lambda: self.controller.set_mode(m, "tray"),
                                    checked=lambda _i: self.controller.state().mode == m, radio=True)

        def open_page():
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{self.cfg.web_port}/?token={self.cfg.web_token}")

        def quit_app():
            (self.run_dir / "quit").write_text("1")
            self.shutdown()

        menu = pystray.Menu(mode_item("auto"), mode_item("on"), mode_item("off"),
                            pystray.Menu.SEPARATOR,
                            pystray.MenuItem("Open control page", open_page),
                            pystray.MenuItem("Quit BlurIt", quit_app))
        self._tray = pystray.Icon("BlurIt", img, "BlurIt: privacy screen " + ("ON" if self._tray_active else "off"), menu)
        threading.Thread(target=self._tray.run, name="tray", daemon=True).start()

    # ---- lifecycle -----------------------------------------------------------------
    def _start_services(self):
        if not _single_instance():
            log.warning("another BlurIt worker holds the instance lock")
        self.camera.start()
        self.session.start()
        if self.web:
            self.web.start()
        if self.cfg.tray_icon:
            self._start_tray()
        self.updater.start_periodic_checks()
        if os.environ.get("BLURIT_SUPERVISED"):
            def healthy():
                time.sleep(20)
                if not self._stopping:
                    for i in self.ids:
                        (self.run_dir / f"healthy-{i}").write_text("1")
            threading.Thread(target=healthy, name="health", daemon=True).start()

    def run(self):
        import signal
        for sig in ("SIGINT", "SIGBREAK", "SIGTERM"):
            if hasattr(signal, sig):
                signal.signal(getattr(signal, sig), lambda *_: self.shutdown())
        if self.takeover_from:
            threading.Thread(target=self._takeover, name="takeover", daemon=True).start()
        else:
            self._start_services()
            self.controller.refresh()
        log.info("BlurIt %s running (pid %s). Config: %s", __version__, self.pid, self.config_path)
        try:
            self.overlay.run()
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()

    def shutdown(self, handoff: bool = False):
        if self._stopping:
            return
        self._stopping = True
        log.info("shutting down%s", " (handed over to the new version)" if handoff else "")
        self.blocker.stop()
        self.session.stop()
        self.camera.stop()
        if self.web:
            self.web.stop()
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
        self.overlay.quit()
        # a deliberate stop is not a crash: the supervisor must not lock the PC
        for i in self.ids:
            (self.run_dir / f"armed-{i}").unlink(missing_ok=True)


_mutex = None


def _single_instance() -> bool:
    global _mutex
    if sys.platform != "win32":
        return True
    if _mutex:
        return True
    import ctypes
    k = ctypes.windll.kernel32
    _mutex = k.CreateMutexW(None, False, "Local\\BlurItPrivacyScreen")
    return k.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def _setup_logging(cfg: Config, config_path, name: str) -> None:
    root = logging.getLogger()
    root.setLevel(cfg.log_level.upper())
    fmt = logging.Formatter(f"%(asctime)s {name}[%(process)d] %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(Path(config_path).parent / f"{name}.log",
                                              maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    from .logbuf import ring
    ring.preload(Path(config_path).parent / f"{name}.log")
    ring.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(ring)
    if sys.stderr is not None:  # pythonw has no console
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def self_test() -> int:
    """Import every module and load the config; run before an update goes live."""
    import importlib
    for m in ("camera", "controller", "detector", "inputblock", "overlay", "session",
              "supervisor", "themes", "logo", "updater", "web", "winutil"):
        importlib.import_module(f"blurit.{m}")
    Config.load()
    print("ok", __version__)
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="blurit", description="Webcam-triggered privacy screen for RustDesk")
    p.add_argument("--config", help="path to config.json (default: %%APPDATA%%\\BlurIt\\config.json)")
    p.add_argument("--simulate-session", action="store_true",
                   help="pretend a RustDesk session is connected (for testing)")
    p.add_argument("--show-access", action="store_true",
                   help="print the control page URL, token and unlock PIN, then exit")
    p.add_argument("--no-supervisor", action="store_true", help="run the app directly")
    p.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--takeover", type=int, help=argparse.SUPPRESS)
    p.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    if args.self_test:
        return self_test()

    cfg, path = Config.load(args.config)
    if args.show_access:
        from .web import tailscale_addresses
        for ip in tailscale_addresses() or ["<tailscale-ip>"]:
            print(f"Control page: http://{ip}:{cfg.web_port}/?token={cfg.web_token}")
        print(f"Unlock PIN:   {cfg.unlock_pin}")
        print(f"Config file:  {path}")
        return 0

    if not (args.worker or args.no_supervisor):
        _setup_logging(cfg, path, "supervisor")
        from .supervisor import main as supervise
        return supervise(argv)

    _setup_logging(cfg, path, "blurit")
    if not args.takeover and not _single_instance():
        log.error("BlurIt is already running")
        return 1
    from .overlay import enable_dpi_awareness
    enable_dpi_awareness()
    App(cfg, path, simulate_session=True if args.simulate_session else None,
        takeover_from=args.takeover).run()
    return 0
