"""Wires everything together and runs the Tk main loop."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import threading

from . import __version__
from .camera import Camera
from .config import Config
from .controller import Controller
from .inputblock import InputBlocker
from .overlay import Overlay, enable_dpi_awareness
from .session import SessionWatcher
from .web import WebServer

log = logging.getLogger("blurit")


class App:
    def __init__(self, cfg: Config, config_path, simulate_session: bool | None = None):
        self.cfg = cfg
        self.config_path = config_path
        self.controller = Controller(cfg, dispatch_thread=True)
        self.camera = Camera(cfg, self.controller)
        self.session = SessionWatcher(cfg, self.controller)
        if simulate_session is not None:
            self.session.forced = simulate_session
        self.overlay = Overlay(cfg, self.camera)
        self.blocker = InputBlocker(cfg,
                                    on_unlock=self._pin_unlock,
                                    on_hotkey=self._hotkey,
                                    on_pin_change=self.overlay.set_pin_status)
        self.web = WebServer(self) if cfg.web_enabled else None
        self.controller.add_listener(self._apply)
        self._tray = None

    # ---- callbacks ---------------------------------------------------------------
    def _pin_unlock(self):
        log.warning("privacy screen unlocked with the local PIN")
        self.controller.pin_unlocked()

    def _hotkey(self):
        log.info("hotkey pressed")
        self.controller.toggle()

    def _apply(self, st):
        log.info("state: mode=%s session=%s screen=%s input_blocked=%s (%s)",
                 st.mode, st.session_active, st.screen_on, st.input_blocked, st.reason)
        self.camera.set_wanted(st.camera_wanted)
        # show the overlay before blocking input, and unblock before hiding it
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
                self._tray.update_menu()
            except Exception:
                pass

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
            "camera_running": self.camera.latest()[1] is not None,
            "camera_error": self.camera.error,
            "capture_excluded": self.overlay.capture_excluded,
            "input_blocking_available": sys.platform == "win32",
            "hotkey": self.cfg.hotkey,
        }

    # ---- tray --------------------------------------------------------------------
    def _start_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            log.info("pystray not installed; no tray icon")
            return
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((6, 26, 58, 60), 8, fill=(83, 155, 245))
        d.arc((16, 4, 48, 40), 180, 360, fill=(83, 155, 245), width=7)

        def mode_item(m):
            return pystray.MenuItem(m.capitalize(), lambda: self.controller.set_mode(m, "tray"),
                                    checked=lambda _i: self.controller.state().mode == m, radio=True)

        def open_page():
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{self.cfg.web_port}/?token={self.cfg.web_token}")

        menu = pystray.Menu(mode_item("auto"), mode_item("on"), mode_item("off"),
                            pystray.Menu.SEPARATOR,
                            pystray.MenuItem("Open control page", open_page),
                            pystray.MenuItem("Quit BlurIt", lambda: self.shutdown()))
        self._tray = pystray.Icon("BlurIt", img, "BlurIt privacy screen", menu)
        threading.Thread(target=self._tray.run, name="tray", daemon=True).start()

    # ---- lifecycle -----------------------------------------------------------------
    def run(self):
        self.camera.start()
        self.session.start()
        if self.web:
            self.web.start()
        if self.cfg.tray_icon:
            self._start_tray()
        self.controller.refresh()
        log.info("BlurIt %s running. Config: %s", __version__, self.config_path)
        try:
            self.overlay.run()
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()

    def shutdown(self):
        log.info("shutting down")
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


def _single_instance() -> bool:
    if sys.platform != "win32":
        return True
    import ctypes
    k = ctypes.windll.kernel32
    k.CreateMutexW(None, False, "Local\\BlurItPrivacyScreen")
    return k.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def _setup_logging(cfg: Config, config_path) -> None:
    root = logging.getLogger()
    root.setLevel(cfg.log_level.upper())
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(config_path.parent / "blurit.log",
                                              maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stderr is not None:  # pythonw has no console
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="blurit", description="Webcam-triggered privacy screen for RustDesk")
    p.add_argument("--config", help="path to config.json (default: %%APPDATA%%\\BlurIt\\config.json)")
    p.add_argument("--simulate-session", action="store_true",
                   help="pretend a RustDesk session is connected (for testing)")
    p.add_argument("--show-access", action="store_true",
                   help="print the control page URL, token and unlock PIN, then exit")
    args = p.parse_args(argv)

    cfg, path = Config.load(args.config)
    if args.show_access:
        from .web import tailscale_addresses
        for ip in tailscale_addresses() or ["<tailscale-ip>"]:
            print(f"Control page: http://{ip}:{cfg.web_port}/?token={cfg.web_token}")
        print(f"Unlock PIN:   {cfg.unlock_pin}")
        print(f"Config file:  {path}")
        return 0

    _setup_logging(cfg, path)
    if not _single_instance():
        log.error("BlurIt is already running")
        return 1
    enable_dpi_awareness()
    App(cfg, path, simulate_session=True if args.simulate_session else None).run()
    return 0
