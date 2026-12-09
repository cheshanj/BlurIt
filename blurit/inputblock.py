"""Block the local (hardware) keyboard and mouse while letting RustDesk through.

Uses Windows low-level hooks (WH_KEYBOARD_LL / WH_MOUSE_LL). RustDesk replays
the remote user's input with SendInput, which Windows marks as *injected*
(LLKHF_INJECTED / LLMHF_INJECTED). Physical devices never carry that flag,
so we swallow every non-injected event and pass injected ones on.

Failsafes built in here:
* Typing the unlock PIN on the local keyboard followed by Enter calls
  ``on_unlock`` (the controller then switches the privacy screen off).
* Ctrl+Alt+Del cannot be hooked by any program, so it always reaches
  Windows; from there Task Manager or Sign out ends BlurIt.
* Hooks belong to this process: if BlurIt exits or crashes, Windows drops
  them immediately and input works again.
* The remote hotkey (default Ctrl+Alt+Shift+P) is only accepted from
  injected (remote) input while blocking, so onlookers cannot use it.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time

log = logging.getLogger(__name__)

VK_NAMES = {
    **{chr(c).lower(): c for c in range(0x41, 0x5B)},
    **{str(d): 0x30 + d for d in range(10)},
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    "pause": 0x13, "scrolllock": 0x91, "insert": 0x2D, "home": 0x24, "end": 0x23,
}
MOD_VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}


def parse_hotkey(text: str) -> tuple[frozenset[str], int]:
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    mods = frozenset(p for p in parts if p in MOD_VK)
    keys = [p for p in parts if p not in MOD_VK]
    if len(keys) != 1 or keys[0] not in VK_NAMES:
        raise ValueError(f"bad hotkey {text!r}")
    return mods, VK_NAMES[keys[0]]


class PinBuffer:
    """Collects digits typed on the local keyboard while input is blocked.

    After ``MAX_WRONG`` wrong attempts, input is ignored for ``LOCKOUT`` seconds
    so the PIN cannot be brute-forced by someone at the keyboard.
    """

    MAX = 16
    MAX_WRONG = 5
    LOCKOUT = 60.0

    def __init__(self, pin: str, clock=time.monotonic):
        self.pin = pin
        self.clock = clock
        self.digits = ""
        self.wrong = 0
        self.locked_until = 0.0

    def locked_for(self) -> int:
        return max(0, int(self.locked_until - self.clock() + 0.999))

    def key(self, vk: int) -> str | None:
        """Feed a key-down. Returns "unlock", "wrong", "locked", "changed" or None."""
        if self.locked_for():
            return "locked"
        if 0x30 <= vk <= 0x39 or 0x60 <= vk <= 0x69:
            d = str((vk - 0x30) if vk <= 0x39 else (vk - 0x60))
            self.digits = (self.digits + d)[-self.MAX:]
            return "changed"
        if vk == 0x08:  # backspace
            self.digits = self.digits[:-1]
            return "changed"
        if vk == 0x1B:  # escape
            self.digits = ""
            return "changed"
        if vk == 0x0D:  # enter
            ok = bool(self.pin) and self.digits == self.pin
            self.digits = ""
            if ok:
                self.wrong = 0
                return "unlock"
            self.wrong += 1
            if self.wrong >= self.MAX_WRONG:
                self.wrong = 0
                self.locked_until = self.clock() + self.LOCKOUT
                return "locked"
            return "wrong"
        return None


class InputBlocker:
    """No-op on non-Windows so the rest of the app can be developed/tested."""

    def __init__(self, cfg, on_unlock, on_hotkey, on_pin_change=None):
        self.cfg = cfg
        self.on_unlock = on_unlock
        self.on_hotkey = on_hotkey
        self.on_pin_change = on_pin_change or (lambda *a: None)
        self.blocking = False
        self.pin = PinBuffer(cfg.unlock_pin)
        self.hotkey_mods, self.hotkey_vk = parse_hotkey(cfg.hotkey)
        self._events: queue.Queue = queue.Queue()
        self._thread_id = None
        self._ready = threading.Event()
        threading.Thread(target=self._dispatch, name="input-events", daemon=True).start()
        if sys.platform == "win32":
            threading.Thread(target=self._hook_thread, name="input-hooks", daemon=True).start()
            self._ready.wait(5)
        else:
            log.warning("input blocking is only available on Windows; running without it")

    def set_blocking(self, on: bool) -> None:
        if on != self.blocking:
            log.info("local input %s", "BLOCKED" if on else "released")
        self.blocking = on
        if not on:
            self.pin.digits = ""

    def stop(self) -> None:
        self.blocking = False
        if sys.platform == "win32" and self._thread_id:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT

    # events are handled off the hook thread so the hook returns quickly
    def _dispatch(self) -> None:
        while True:
            kind, *args = self._events.get()
            try:
                if kind == "unlock":
                    self.on_unlock()
                elif kind == "hotkey":
                    self.on_hotkey()
                elif kind == "pin":
                    self.on_pin_change(*args)
            except Exception:
                log.exception("input event handler failed")

    # ------------------------------------------------------------------------
    def _hook_thread(self) -> None:  # pragma: no cover - Windows only
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
        LLKHF_INJECTED, LLMHF_INJECTED = 0x10, 0x01
        WM_KEYDOWN, WM_SYSKEYDOWN, WM_TIMER = 0x0100, 0x0104, 0x0113

        def mods_down() -> frozenset[str]:
            return frozenset(name for name, vk in MOD_VK.items()
                             if user32.GetAsyncKeyState(vk) & 0x8000
                             or (name == "win" and user32.GetAsyncKeyState(0x5C) & 0x8000))

        def kb_proc(n_code, w_param, l_param):
            if n_code >= 0:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                injected = bool(kb.flags & LLKHF_INJECTED)
                down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                if (down and kb.vkCode == self.hotkey_vk
                        and (injected or not self.blocking)
                        and mods_down() == self.hotkey_mods):
                    self._events.put(("hotkey",))
                    return 1
                if self.blocking and not injected:
                    if down:
                        res = self.pin.key(kb.vkCode)
                        if res == "unlock":
                            self._events.put(("unlock",))
                        elif res in ("changed", "wrong", "locked"):
                            self._events.put(("pin", len(self.pin.digits), res == "wrong",
                                              self.pin.locked_for()))
                    return 1
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        def mouse_proc(n_code, w_param, l_param):
            if n_code >= 0 and self.blocking:
                ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not ms.flags & LLMHF_INJECTED:
                    return 1
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        kb_cb, mouse_cb = HOOKPROC(kb_proc), HOOKPROC(mouse_proc)
        hmod = kernel32.GetModuleHandleW(None)
        hooks: list = []

        def install():
            for h in hooks:
                user32.UnhookWindowsHookEx(h)
            hooks.clear()
            for kind, cb in ((WH_KEYBOARD_LL, kb_cb), (WH_MOUSE_LL, mouse_cb)):
                h = user32.SetWindowsHookExW(kind, cb, hmod, 0)
                if not h:
                    log.error("SetWindowsHookEx(%s) failed: %s", kind, ctypes.get_last_error())
                else:
                    hooks.append(h)

        install()
        self._thread_id = kernel32.GetCurrentThreadId()
        self._ready.set()
        # Windows silently removes a low-level hook that is too slow to answer.
        # Re-installing every few seconds while blocking guarantees it comes back.
        user32.SetTimer(None, 0, 5000, None)
        msg = wintypes.MSG()
        while True:
            r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r == 0 or r == -1:
                break
            if msg.message == WM_TIMER and self.blocking:
                install()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        for h in hooks:
            user32.UnhookWindowsHookEx(h)
