from blurit.config import Config
from blurit.controller import Controller


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(**kw):
    cfg = Config(unlock_pin="1234", web_token="x", **kw)
    clock = Clock()
    return Controller(cfg, clock), clock


def test_auto_needs_session_and_presence():
    c, clock = make()
    c.report_presence(True)
    assert not c.state().screen_on          # nobody connected
    c.set_session(True)
    st = c.state()
    assert st.screen_on and st.input_blocked
    c.report_presence(False)
    clock.t += 10
    assert c.state().screen_on               # still within hold time
    clock.t += 6
    assert not c.state().screen_on           # hold (15 s) expired


def test_manual_overrides():
    c, _ = make()
    c.set_mode("on")
    st = c.state()
    assert st.screen_on and not st.input_blocked   # no session: never block input
    c.set_session(True)
    assert c.state().input_blocked
    c.report_presence(True)
    c.set_mode("off")
    assert not c.state().screen_on


def test_session_end_resets_to_auto_after_grace():
    c, clock = make()
    c.set_session(True)
    c.set_mode("on")
    c.set_session(False)
    c.tick()
    st = c.state()
    assert st.screen_on and st.input_blocked       # grace period: reconnect keeps it
    clock.t += 31
    c.tick()
    st = c.state()
    assert st.mode == "auto" and not st.screen_on and not st.input_blocked


def test_reconnect_within_grace_keeps_mode():
    c, clock = make()
    c.set_session(True)
    c.set_mode("on")
    c.set_session(False)
    clock.t += 10
    c.set_session(True)
    clock.t += 60
    c.tick()
    assert c.state().mode == "on"


def test_pin_unlock_turns_off():
    c, _ = make()
    c.set_session(True)
    c.report_presence(True)
    c.pin_unlocked()
    assert not c.state().screen_on


def test_max_block_time_releases_input():
    c, clock = make(max_block_minutes=1)
    c.set_session(True)
    c.set_mode("on")
    assert c.state().input_blocked
    clock.t += 61
    st = c.state()
    assert st.screen_on and not st.input_blocked


def test_toggle():
    c, _ = make()
    c.set_session(True)
    c.toggle()
    assert c.state().mode == "on"
    c.toggle()
    assert c.state().mode == "off"


def test_camera_only_when_needed():
    c, _ = make()
    assert not c.state().camera_wanted
    c.viewer_change(+1)
    assert c.state().camera_wanted
    c.viewer_change(-1)
    c.set_session(True)
    assert c.state().camera_wanted


def test_listener_called_on_change_only():
    c, _ = make()
    seen = []
    c.add_listener(seen.append)
    c.set_session(True)
    c.set_session(True)
    c.report_presence(True)
    assert [s.screen_on for s in seen] == [False, True]


def test_camera_runs_in_auto_without_session_requirement():
    c, _ = make(require_rustdesk_session=False)
    assert c.state().camera_wanted
    c.set_mode("off")
    assert not c.state().camera_wanted


def _race(dispatch):
    import threading
    import time

    c, _ = make()
    c._dispatching = False
    if dispatch:
        c = Controller(c.cfg, c.clock, dispatch_thread=True)
    c.set_session(True)
    applied = []
    entered = threading.Event()

    def slow_listener(st):
        if st.screen_on and not applied:
            entered.set()
            time.sleep(0.3)           # camera callback stalls mid-apply
        applied.append(st)

    c.add_listener(slow_listener)
    t = threading.Thread(target=c.report_presence, args=(True,))
    t.start()
    entered.wait(2)
    c.set_mode("off")                 # web request lands meanwhile
    t.join()
    for _ in range(50):
        if applied and not applied[-1].screen_on:
            break
        time.sleep(0.02)
    return c, applied


def test_states_applied_in_order_inline():
    c, applied = _race(dispatch=False)
    assert applied[-1].screen_on is False and applied[-1].input_blocked is False


def test_states_applied_in_order_dispatch_thread():
    c, applied = _race(dispatch=True)
    assert applied[-1].screen_on is False and applied[-1].input_blocked is False


def test_fail_closed_when_camera_blocked():
    c, _ = make()
    c.set_session(True)
    c.report_camera_blocked(True)
    st = c.state()
    assert st.screen_on and st.reason == "camera covered or unavailable"
    c.report_camera_blocked(False)
    assert not c.state().screen_on


def test_fail_closed_needs_session_and_can_be_disabled():
    c, _ = make(fail_closed=False)
    c.set_session(True)
    c.report_camera_blocked(True)
    assert not c.state().screen_on
    c2, _ = make()
    c2.report_camera_blocked(True)
    assert not c2.state().screen_on


def test_latch_keeps_screen_on_until_switched_off():
    c, clock = make(latch=True)
    c.set_session(True)
    c.report_presence(True)
    c.report_presence(False)
    clock.t += 120
    assert c.state().screen_on
    c.set_mode("auto")          # any explicit choice clears the latch
    assert not c.state().screen_on


def test_session_expiry_hook_runs_before_release():
    c, clock = make()
    seen = []
    c.on_session_expired = lambda was_on: seen.append((was_on, c.state().screen_on))
    c.set_session(True)
    c.set_mode("on")
    c.set_session(False)
    clock.t += 31
    c.tick()
    assert seen == [(True, True)]          # locked while the screen was still up
    assert not c.state().screen_on


def test_viewer_ping_keeps_camera_on_briefly():
    c, clock = make()
    c.viewer_ping(5)
    assert c.state().camera_wanted
    clock.t += 6
    assert not c.state().camera_wanted


def test_seed_from_handoff_holds_screen():
    c, clock = make()
    c.seed("auto", session=True, screen_on=True)
    st = c.state()
    assert st.screen_on and st.input_blocked
    clock.t += 16
    assert not c.state().screen_on
