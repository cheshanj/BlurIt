"""Privacy screen designs.

Each design is plain data here; ``overlay.py`` draws it. The control page
lists them from ``catalog()``.
"""

from __future__ import annotations

import sys
from dataclasses import asdict, dataclass

DEFAULT = "midnight"


@dataclass(frozen=True)
class Theme:
    key: str
    label: str
    description: str
    layout: str          # "center": stacked in the middle; "clock": big time; "minimal": one dim line
    top: str             # background gradient, top colour
    bottom: str          # background gradient, bottom colour
    title_color: str
    text_color: str
    dim_color: str       # PIN line and small print
    live_color: str      # "LIVE camera" label
    frame_color: str     # outline around the camera preview
    icon: str
    title: str
    stripes: str = ""    # colour of hazard stripe bands at top and bottom ("" = none)
    frosted: bool = False  # background is a heavy live blur of the real desktop


THEMES: dict[str, Theme] = {t.key: t for t in (
    Theme("midnight", "Midnight", "Dark blue with a lock, the message and the camera preview in the middle.",
          "center", "#0b0d12", "#18203a", "#ffffff", "#b8bcc6", "#6d7380", "#ff5a5a", "#2c3446",
          "\U0001F512", "Privacy screen on"),
    Theme("clock", "Clock", "A big clock and the date, like a lock screen. The camera preview sits in a corner.",
          "clock", "#0f1a2e", "#2b2140", "#ffffff", "#c9cfdb", "#7d8496", "#ff6b6b", "#3a4258",
          "\U0001F512", "Privacy screen on"),
    Theme("notice", "Do not disturb", "Yellow warning stripes and a clear 'please don't touch' for busy offices.",
          "center", "#1a160c", "#0d0b06", "#ffc53d", "#eadfc4", "#8a7f66", "#ff6b4a", "#5c4c1e",
          "✋", "Please don't touch", stripes="#f5b301"),
    Theme("light", "Light", "Soft light grey with dark text, for bright rooms.",
          "center", "#f5f7fa", "#dce2ea", "#1b2130", "#4a5263", "#8a93a3", "#d93838", "#c3cad6",
          "\U0001F512", "Privacy screen on"),
    Theme("frosted", "Frosted glass", "A heavy live blur of the real desktop: colours and shapes, nothing readable.",
          "center", "#1b2233", "#0d1018", "#ffffff", "#eef1f6", "#d5dae3", "#ff6b6b", "#e6e9ef",
          "\U0001F512", "Privacy screen on", frosted=True),
    Theme("blackout", "Blackout", "Plain black, so the monitors look switched off. Only a small dim line shows.",
          "minimal", "#000000", "#000000", "#4a4f58", "#3a3f47", "#33373e", "#a33a3a", "#1c1f24",
          "", "Privacy screen on"),
)}


def get(key: str | None) -> Theme:
    return THEMES.get(key or "", THEMES[DEFAULT])


def catalog() -> list[dict]:
    return [asdict(t) for t in THEMES.values()]


def mix(c1: str, c2: str, t: float) -> str:
    """Blend two #rrggbb colours; t=0 gives c1, t=1 gives c2."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def uses_24h_clock() -> bool:
    """Follow the Windows time format (Region settings); 24 h elsewhere."""
    if sys.platform != "win32":
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as k:
            fmt = winreg.QueryValueEx(k, "sShortTime")[0]
        return "H" in fmt
    except Exception:
        return True


def clock_text(now, h24: bool) -> tuple[str, str]:
    """('14:05', 'Wednesday, December 9') or ('2:05', ...) for a 12 h clock."""
    if h24:
        t = f"{now.hour:02d}:{now.minute:02d}"
    else:
        t = f"{(now.hour % 12) or 12}:{now.minute:02d}"
    return t, f"{now:%A}, {now:%B} {now.day}"
