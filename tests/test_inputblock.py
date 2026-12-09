import pytest

from blurit.inputblock import PinBuffer, parse_hotkey


def keys(buf, text):
    res = None
    for ch in text:
        res = buf.key({"\n": 0x0D, "\b": 0x08}.get(ch, ord(ch)))
    return res


def test_pin_unlock():
    b = PinBuffer("4821")
    assert keys(b, "4821\n") == "unlock"


def test_pin_wrong_and_backspace():
    b = PinBuffer("4821")
    assert keys(b, "4822\n") == "wrong"
    assert keys(b, "48222\b\b1\n") == "unlock"


def test_numpad_digits():
    b = PinBuffer("12")
    b.key(0x61)
    b.key(0x62)
    assert b.key(0x0D) == "unlock"


def test_lockout_after_wrong_attempts():
    t = [0.0]
    b = PinBuffer("1111", clock=lambda: t[0])
    for _ in range(4):
        assert keys(b, "2\n") == "wrong"
    assert keys(b, "2\n") == "locked"
    assert keys(b, "1111\n") == "locked"
    t[0] += 61
    assert keys(b, "1111\n") == "unlock"


def test_empty_pin_never_unlocks():
    assert keys(PinBuffer(""), "\n") == "wrong"


def test_parse_hotkey():
    mods, vk = parse_hotkey("Ctrl+Alt+Shift+P")
    assert mods == {"ctrl", "alt", "shift"} and vk == ord("P")
    with pytest.raises(ValueError):
        parse_hotkey("ctrl+alt")
