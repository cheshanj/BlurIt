"""Settings backups: local copies, export to a file, import and reset.

* Local copies live next to the config in ``backups/``. BlurIt makes one
  before the first change of each day, before an update or rollback, and
  before an import, restore or reset. You can add your own from the page.
* An exported file moves your settings to another PC. It never holds the
  control page token, and holds the unlock PIN only if you ask for it.
* Only settings listed in ``app.settings_keys()`` are ever read back. Things
  like the update source, the token and the network addresses are not, so a
  file from somewhere else can't redirect updates or open the page up.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import platform
import re
from pathlib import Path

from . import __version__
from .config import write_atomic

log = logging.getLogger(__name__)

FORMAT = 1
KIND = "blurit-settings"
KEEP_AUTO, KEEP_MANUAL = 12, 20
REASONS = {"manual": "Made by you", "daily": "Before the first change that day",
           "update": "Before an update or rollback", "restore": "Before a restore or import",
           "reset": "Before a reset"}
_NAME = re.compile(r"\d{8}-\d{6}-\d{6}-(" + "|".join(REASONS) + r")\.json")
# these describe one PC's hardware, so they stay behind when moving to another
MACHINE_KEYS = ("camera_index", "camera_backend", "camera_width", "camera_height", "camera_fps")


def folder(config_path) -> Path:
    return Path(config_path).parent / "backups"


def make(cfg, keys, with_pin: bool) -> dict:
    data = {"kind": KIND, "format": FORMAT, "version": __version__,
            "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "computer": platform.node(), "settings": {k: getattr(cfg, k) for k in keys}}
    if with_pin:
        data["unlock_pin"] = cfg.unlock_pin
    return data


def parse(data) -> dict:
    """Check that ``data`` is a backup (or a plain config.json) and return it
    in backup form. Raises ValueError with a message for the user."""
    if not isinstance(data, dict):
        raise ValueError("this isn't a BlurIt settings file")
    if data.get("kind") == KIND:
        if not isinstance(data.get("format"), int) or data["format"] > FORMAT:
            raise ValueError("this file was made by a newer BlurIt; update this PC first")
        if not isinstance(data.get("settings"), dict):
            raise ValueError("this settings file is damaged")
        return data
    if "overlay_theme" in data or "web_token" in data:     # a copied config.json
        out = {"kind": KIND, "format": FORMAT, "version": None, "created": None,
               "computer": None, "settings": data}
        if data.get("unlock_pin"):
            out["unlock_pin"] = data["unlock_pin"]
        return out
    raise ValueError("this isn't a BlurIt settings file")


# ---- local copies ---------------------------------------------------------------
def _files(config_path) -> list[Path]:
    try:
        return sorted((p for p in folder(config_path).iterdir() if _NAME.fullmatch(p.name)), reverse=True)
    except OSError:
        return []


def _reason(p: Path) -> str:
    return _NAME.fullmatch(p.name).group(1)


def read(config_path, name: str) -> dict:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("no such backup")
    try:
        return parse(json.loads((folder(config_path) / name).read_text(encoding="utf-8")))
    except OSError:
        raise ValueError("no such backup") from None
    except ValueError:
        raise ValueError("this backup is damaged") from None


def save(cfg, config_path, keys, reason: str) -> str | None:
    """Write a local copy. Automatic ones are skipped (None) when the newest
    copy already holds the same settings. Raises OSError if it can't write."""
    data = make(cfg, keys, with_pin=True)
    files = _files(config_path)
    if reason != "manual" and files:
        try:
            last = read(config_path, files[0].name)
            if (last["settings"], last.get("unlock_pin")) == (data["settings"], data["unlock_pin"]):
                return None
        except ValueError:
            pass
    name = f"{dt.datetime.now():%Y%m%d-%H%M%S-%f}-{reason}.json"
    write_atomic(folder(config_path) / name, json.dumps(data, indent=2))
    log.info("settings backup saved (%s)", reason)
    _prune(config_path)
    return name


def save_daily(cfg, config_path, keys) -> None:
    """Call before changing a setting. Never gets in the way of the change."""
    today = f"{dt.datetime.now():%Y%m%d}"
    if any(p.name.startswith(today) and _reason(p) == "daily" for p in _files(config_path)):
        return
    try:
        save(cfg, config_path, keys, "daily")
    except OSError:
        log.exception("couldn't save the daily settings backup")


def _prune(config_path) -> None:
    kept = {True: 0, False: 0}
    for p in _files(config_path):
        manual = _reason(p) == "manual"
        kept[manual] += 1
        if kept[manual] > (KEEP_MANUAL if manual else KEEP_AUTO):
            p.unlink(missing_ok=True)


def delete(config_path, name: str) -> None:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("no such backup")
    (folder(config_path) / name).unlink(missing_ok=True)


def listing(config_path) -> list[dict]:
    out = []
    for p in _files(config_path):
        item = {"name": p.name, "reason": REASONS[_reason(p)], "manual": _reason(p) == "manual"}
        try:
            data = read(config_path, p.name)
            item.update(created=data.get("created"), version=data.get("version"))
        except ValueError:
            item["damaged"] = True
        out.append(item)
    return out
