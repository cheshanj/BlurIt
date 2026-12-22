"""Configuration loading.

Settings live in a JSON file (default: %APPDATA%\\BlurIt\\config.json).
Missing keys fall back to the defaults below. On first run the file is
created with a random access token and a random 6 digit unlock PIN.

Saving goes through a temporary file, so a crash or power cut can't leave half
a config behind, and keeps a second copy (config.json.bak). If config.json
can't be read, BlurIt starts from that copy instead of not starting at all.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)
_save_lock = threading.Lock()


def write_atomic(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` in one step, or leave it as it was."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:      # Windows: a virus scanner has it open for a moment
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        tmp.unlink(missing_ok=True)


def backup_copy_path(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def _read_json(path: Path) -> dict:
    # utf-8-sig: Notepad may add a byte order mark
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("not a settings file")
    return data


def default_config_path() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    return Path(base) / "BlurIt" / "config.json"


OLD_DEFAULT_MESSAGES = (
    "This computer is being used remotely.\n"
    "This area is monitored by camera. Nothing is recorded.",
)

# where the RustDesk heads-up badge may sit (the first is the default)
HEADS_UP_POSITIONS = ("bottom-right", "bottom-center", "bottom-left", "top-center")


@dataclass
class Config:
    # --- camera / detection -------------------------------------------------
    camera_index: int = 0
    camera_backend: str = "auto"
    camera_width: int = 640
    camera_height: int = 480
    camera_fps: int = 15
    # "person"  : face or body detected
    # "motion"  : any significant motion
    # "person_or_motion": person, or motion that lasts motion_sustain_seconds
    trigger: str = "person_or_motion"
    motion_min_area_fraction: float = 0.02   # share of frame that must change
    motion_sustain_seconds: float = 2.0
    person_check_interval: float = 0.4       # seconds between body/face checks
    # keep the privacy screen up this long after the last detection
    hold_seconds: float = 15.0
    # only run the camera while a RustDesk session (or manual ON, or a web
    # viewer) needs it, so the webcam light is off otherwise
    camera_only_when_needed: bool = True
    # fail closed: during a session, a camera that is covered, unplugged or
    # not delivering frames counts as "someone is there"
    fail_closed: bool = True
    covered_brightness: float = 12.0          # mean grey level below this = covered/dark
    covered_contrast: float = 5.0             # grey std-dev below this = covered/blank
    covered_seconds: float = 3.0
    # once triggered during a session, keep the screen on until you switch it
    # off (or the session ends), instead of releasing after hold_seconds
    latch: bool = False
    # cover the screen the moment a session starts, until the camera has had a
    # clear, usable view for start_clear_seconds (no gap while it starts up)
    start_covered: bool = True
    start_clear_seconds: float = 3.0

    # --- scheduled privacy --------------------------------------------------
    # during these hours Auto keeps the privacy screen up even before you
    # connect. Days: Monday = 0. An end at or before the start runs overnight.
    schedule_enabled: bool = False
    schedule: list = field(default_factory=lambda: [
        {"days": [0, 1, 2, 3, 4], "start": "08:00", "end": "18:00"}])
    # also block the local keyboard and mouse during scheduled hours (the PIN
    # unlocks, and a RustDesk session can switch it off)
    schedule_blocks_input: bool = True

    # --- RustDesk session detection -----------------------------------------
    # "auto" mode only engages while a RustDesk session is connected
    require_rustdesk_session: bool = True
    rustdesk_process_names: list = field(
        default_factory=lambda: ["rustdesk.exe"])
    # when the session drops, wait this long (covers reconnects), then turn
    # everything off and go back to auto mode so nobody is locked out
    session_end_grace_seconds: float = 30.0
    # lock Windows when a RustDesk session ends, so the PC is never left
    # unlocked and visible after you disconnect
    lock_on_session_end: bool = True

    # --- input blocking / failsafe -----------------------------------------
    block_local_input: bool = True
    unlock_pin: str = ""                     # typed on the local keyboard + Enter
    # remote hotkey (sent through RustDesk) that toggles the privacy screen
    hotkey: str = "ctrl+alt+shift+p"
    # absolute safety net: release input after this many minutes (0 = never)
    max_block_minutes: float = 240.0

    # --- overlay ------------------------------------------------------------
    # design of the privacy screen: midnight, clock, notice, light or blackout
    overlay_theme: str = "midnight"
    overlay_message: str = "This computer is being used remotely."
    # the camera preview and the "monitored by camera" line only show while
    # the camera is actually delivering a picture
    show_camera_preview: bool = True
    preview_width: int = 320
    hide_cursor: bool = True                 # hide the mouse pointer on the local screens
    # small "privacy screen on" badge that only the RustDesk view shows (it
    # sits under the privacy screen, so people at the PC never see it)
    heads_up: bool = True
    # where the badge sits: bottom-right (default), bottom-center, bottom-left
    # or top-center. Bottom places stay above the taskbar, clear of the
    # window buttons; the badge also steps aside when the pointer comes near.
    heads_up_position: str = "bottom-right"

    # --- web control page ---------------------------------------------------
    web_enabled: bool = True
    web_port: int = 8765
    # "tailscale" binds to the Tailscale 100.x address(es) + localhost only.
    # Or give explicit addresses, e.g. ["0.0.0.0"] (not recommended).
    web_bind: list = field(default_factory=lambda: ["tailscale"])
    web_token: str = ""
    stream_fps: int = 10

    # --- over-the-air updates --------------------------------------------
    update_repo: str = "cheshanj/BlurIt"
    update_branch: str = "main"
    update_check_hours: float = 6.0

    # --- misc ---------------------------------------------------------------
    tray_icon: bool = True
    log_level: str = "INFO"

    @classmethod
    def load(cls, path: Path | None = None) -> tuple["Config", Path]:
        path = Path(path) if path else default_config_path()
        data: dict = {}
        notice = ""
        spare = backup_copy_path(path)
        changed = not path.exists()
        if not changed:
            try:
                data = _read_json(path)
            except ValueError as e:      # damaged, or a typo in a hand edit
                changed = True
                broken = path.with_name("config.broken.json")
                write_atomic(broken, path.read_bytes().decode("utf-8", "replace"))
                try:
                    data = _read_json(spare)
                    notice = "Your settings file couldn't be read, so BlurIt went back to its last good copy."
                except (OSError, ValueError):
                    notice = ("Your settings file couldn't be read and there was no good copy, so BlurIt "
                              "started with default settings, a new PIN and a new access token.")
                notice += f" The unreadable file is kept as {broken.name}."
                log.error("%s (%s)", notice, e)
        known = {f.name for f in fields(cls)}
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        cfg.notice = notice
        # settings from a newer version (after a rollback): keep them in the file
        cfg.extra = {k: v for k, v in data.items() if k not in known}
        if cfg.overlay_message in OLD_DEFAULT_MESSAGES:
            # the camera line is now shown separately, only when a camera works
            cfg.overlay_message = cls.overlay_message
            changed = True
        if not cfg.web_token:
            cfg.web_token = secrets.token_urlsafe(18)
            changed = True
        if not cfg.unlock_pin:
            cfg.unlock_pin = "".join(secrets.choice("0123456789") for _ in range(6))
            changed = True
        cfg.validate()
        if changed or not spare.exists():
            cfg.save(path)
        return cfg, path

    def validate(self) -> None:
        if self.trigger not in ("person", "motion", "person_or_motion"):
            raise ValueError(f"trigger must be person, motion or person_or_motion, not {self.trigger!r}")
        if not (str(self.unlock_pin).isascii() and str(self.unlock_pin).isdigit()):
            raise ValueError("unlock_pin must contain digits only")
        self.unlock_pin = str(self.unlock_pin)
        from .themes import THEMES, DEFAULT
        if self.overlay_theme not in THEMES:
            self.overlay_theme = DEFAULT
        if self.heads_up_position not in HEADS_UP_POSITIONS:
            self.heads_up_position = HEADS_UP_POSITIONS[0]
        from .schedule import clean_rules
        try:
            self.schedule = clean_rules(self.schedule)
        except (ValueError, TypeError):
            self.schedule, self.schedule_enabled = [], False
        self.motion_min_area_fraction = min(0.2, max(0.001, float(self.motion_min_area_fraction)))
        self.motion_sustain_seconds = min(30.0, max(0.0, float(self.motion_sustain_seconds)))
        self.hold_seconds = min(600.0, max(1.0, float(self.hold_seconds)))

    def save(self, path: Path) -> None:
        path = Path(path)
        with _save_lock:
            text = json.dumps({**getattr(self, "extra", {}), **asdict(self)}, indent=2)
            write_atomic(path, text)
            try:
                write_atomic(backup_copy_path(path), text)
            except OSError:
                log.exception("couldn't save the spare copy of the settings")
