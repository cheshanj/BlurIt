"""Wires everything together.

``python -m blurit``            supervisor (keeps a worker running, does updates)
``python -m blurit --worker``   the app itself: camera, overlay, input blocking, web
``python -m blurit --no-supervisor``  run the app directly (development)
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

from . import __version__, backup, logo, schedule, themes
from .config import HEADS_UP_POSITIONS, Config
from .inputblock import parse_hotkey

log = logging.getLogger("blurit")

# on/off settings the control page and settings files may change
SETTINGS = ("show_camera_preview", "hide_cursor", "latch", "lock_on_session_end",
            "start_covered", "schedule_enabled", "schedule_blocks_input", "heads_up", "fail_closed",
            "block_local_input", "require_rustdesk_session", "camera_only_when_needed")
# number settings: (lowest, highest)
NUMBERS = {"motion_min_area_fraction": (0.001, 0.2), "motion_sustain_seconds": (0.0, 30.0),
           "hold_seconds": (1.0, 600.0), "session_end_grace_seconds": (5.0, 600.0),
           "max_block_minutes": (0.0, 1440.0), "start_clear_seconds": (0.0, 60.0),
           "person_check_interval": (0.1, 5.0), "covered_brightness": (0.0, 100.0),
           "covered_contrast": (0.0, 50.0), "covered_seconds": (0.5, 60.0)}
# whole numbers
INTEGERS = {"camera_index": (0, 9), "camera_width": (160, 3840), "camera_height": (120, 2160),
            "camera_fps": (1, 60), "preview_width": (120, 1280)}
CHOICES = {"trigger": ("person_or_motion", "person", "motion"), "overlay_theme": tuple(themes.THEMES),
           "heads_up_position": HEADS_UP_POSITIONS, "camera_backend": ("auto", "msmf", "dshow")}
MESSAGE_MAX = 200


def settings_keys() -> tuple[str, ...]:
    """Every setting that can be changed from the page and kept in a backup."""
    return SETTINGS + tuple(NUMBERS) + tuple(INTEGERS) + tuple(CHOICES) + ("overlay_message", "schedule", "hotkey")


def clean_setting(k: str, v):
    """The value to store for setting k. Raises ValueError if it is unusable."""
    number = isinstance(v, (int, float)) and not isinstance(v, bool)
    if k in SETTINGS and isinstance(v, bool):
        return v
    if k in NUMBERS and number:
        lo, hi = NUMBERS[k]
        return min(hi, max(lo, float(v)))
    if k in INTEGERS and number and v == v and INTEGERS[k][0] <= v <= INTEGERS[k][1]:
        return int(v)
    if k in CHOICES and v in CHOICES[k]:
        return v
    if k == "overlay_message" and isinstance(v, str) and len(v.strip()) <= MESSAGE_MAX:
        return v.strip()
    if k == "schedule":
        return schedule.clean_rules(v)
    if k == "hotkey" and isinstance(v, str):
        parse_hotkey(v)
        return v
    raise ValueError(f"can't set {k} to {v!r}")


def clean_pin(pin) -> str:
    pin = str(pin).strip()
    # ASCII only: the keyboard hook turns number keys into 0-9
    if not (pin.isascii() and pin.isdigit() and 4 <= len(pin) <= 12):
        raise ValueError("the PIN must be 4 to 12 digits")
    return pin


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
        self.notice = getattr(cfg, "notice", "") or os.environ.pop("BLURIT_CONFIG_NOTICE", "")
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
                         settings_keys()},
            "motion": self.camera.detector.motion_fraction if self.camera.latest()[1] is not None else None,
            "notice": self.notice,
            "scheduled": st.scheduled,
            "next_schedule": schedule.next_start_text(self.cfg.schedule, datetime.datetime.now(), self.controller.h24)
            if self.cfg.schedule_enabled and not st.scheduled else None,
            "cameras": self.camera.scan_status(),
            "themes": themes.catalog(),
            "update": self.updater.status(),
        }

    def change_settings(self, changes: dict) -> None:
        """Apply settings from the control page. Raises ValueError (nothing is
        changed) if any value is unusable."""
        updates = {k: clean_setting(k, v) for k, v in changes.items()}
        backup.save_daily(self.cfg, self.config_path, settings_keys())
        _apply_settings(self, updates)

    # ---- backup & restore --------------------------------------------------------
    def export_settings(self, with_pin: bool) -> dict:
        return backup.make(self.cfg, settings_keys(), with_pin)

    def backup_now(self) -> None:
        backup.save(self.cfg, self.config_path, settings_keys(), "manual")

    def plan_restore(self, data, machine: bool) -> tuple[dict, list[str]]:
        """What restoring ``data`` would change: ({setting: new value}, unusable settings)."""
        updates, skipped = {}, []
        for k in settings_keys():
            if k not in data["settings"] or (k in backup.MACHINE_KEYS and not machine):
                continue
            try:
                v = clean_setting(k, data["settings"][k])
            except (ValueError, TypeError, AttributeError):
                skipped.append(k)
                continue
            if v != getattr(self.cfg, k):
                updates[k] = v
        return updates, skipped

    def preview_restore(self, data, machine: bool) -> dict:
        updates, skipped = self.plan_restore(data, machine)
        pin = data.get("unlock_pin")
        return {"computer": data.get("computer"), "created": data.get("created"), "version": data.get("version"),
                "changes": [{"key": k, "old": getattr(self.cfg, k), "new": v} for k, v in updates.items()],
                "skipped": skipped, "has_pin": bool(pin), "pin_differs": bool(pin) and str(pin) != self.cfg.unlock_pin}

    def restore_settings(self, data, machine: bool, with_pin: bool) -> None:
        updates, _ = self.plan_restore(data, machine)
        pin = clean_pin(data["unlock_pin"]) if with_pin and data.get("unlock_pin") else None
        # no safety copy, no restore
        backup.save(self.cfg, self.config_path, settings_keys(), "restore")
        log.info("restoring settings (%d changed)", len(updates))
        _apply_settings(self, updates, pin)

    def reset_settings(self) -> None:
        """Back to defaults, except the PIN and which camera this PC uses."""
        fresh = Config()
        backup.save(self.cfg, self.config_path, settings_keys(), "reset")
        log.info("resetting settings to their defaults")
        _apply_settings(self, {k: getattr(fresh, k) for k in settings_keys() if k not in backup.MACHINE_KEYS})

    def lock_now(self, source: str = "web") -> None:
        from .winutil import lock_workstation
        log.warning("locking Windows now (requested from %s)", source)
        lock_workstation()

    def change_pin(self, pin: str | None) -> str:
        """Set a new unlock PIN (4 to 12 digits); None makes a random 6 digit one."""
        import secrets
        if pin is None:
            pin = "".join(secrets.choice("0123456789") for _ in range(6))
        pin = clean_pin(pin)
        backup.save_daily(self.cfg, self.config_path, settings_keys())
        _apply_settings(self, {}, pin)
        return pin

    # ---- seamless update handoff (old side) ----------------------------------------
    def begin_handoff(self, new_dir: Path) -> None:
        """Ask the supervisor to start new_dir's code, which takes over from us."""
        if not os.environ.get("BLURIT_SUPERVISED"):
            raise RuntimeError("updates need BlurIt to run under its supervisor "
                               "(start it with 'python -m blurit')")
        try:
            backup.save(self.cfg, self.config_path, settings_keys(), "update")
        except OSError:
            log.exception("couldn't back up the settings before the update")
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


_apply_lock = threading.Lock()


def _apply_settings(app, updates: dict, pin: str | None = None) -> None:
    """Store already checked settings (and PIN), save once, and put them to use."""
    with _apply_lock:
        cfg = app.cfg
        old = {k: getattr(cfg, k) for k in updates}
        old_pin = cfg.unlock_pin
        for k, v in updates.items():
            setattr(cfg, k, v)
        if pin is not None:
            cfg.unlock_pin = pin
        try:
            cfg.save(app.config_path)
        except OSError:
            for k, v in old.items():     # not saved: don't act as if it were
                setattr(cfg, k, v)
            cfg.unlock_pin = old_pin
            raise
        for k, v in updates.items():
            if v != old[k]:
                log.info("setting %s = %s", k, v)
        if pin is not None:
            app.blocker.pin.pin = pin
            app.blocker.pin.digits = ""
            log.info("unlock PIN changed")
        if not updates:
            return
        if any(updates.get(k, old.get(k)) != old.get(k) for k in backup.MACHINE_KEYS):
            app.camera.reopen()
        if "hotkey" in updates:
            app.blocker.hotkey_mods, app.blocker.hotkey_vk = parse_hotkey(cfg.hotkey)
        app.overlay.apply_theme()
        app.overlay.set_preview_visible(cfg.show_camera_preview)
        app.overlay.apply_cursor_setting()
    app.controller.refresh()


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
    for m in ("backup", "camera", "controller", "detector", "inputblock", "overlay", "session",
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
        if cfg.notice:
            log.error(cfg.notice)
            # the worker loads the repaired file; tell it, so the page can say what happened
            os.environ["BLURIT_CONFIG_NOTICE"] = cfg.notice
        from .supervisor import main as supervise
        return supervise(argv)

    _setup_logging(cfg, path, "blurit")
    if cfg.notice:
        log.error(cfg.notice)
    if not args.takeover and not _single_instance():
        log.error("BlurIt is already running")
        return 1
    from .overlay import enable_dpi_awareness
    enable_dpi_awareness()
    App(cfg, path, simulate_session=True if args.simulate_session else None,
        takeover_from=args.takeover).run()
    return 0
