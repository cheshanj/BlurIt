from blurit.config import Config
from blurit.controller import Controller


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(**kw):
    kw.setdefault("start_covered", False)   # tested on its own below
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


# ---- covered from the first second of a session --------------------------------
def test_start_covered_until_camera_sees_clear():
    c, clock = make(start_covered=True)
    assert not c.state().screen_on
    c.set_session(True)
    st = c.state()
    assert st.screen_on and st.input_blocked and "checking" in st.reason
    c.report_presence(False)                  # first clear frame
    for _ in range(4):
        clock.t += 0.5
        c.report_presence(False)
    assert c.state().screen_on                # not clear for long enough yet
    for _ in range(3):
        clock.t += 0.5
        c.report_presence(False)
    assert not c.state().screen_on            # 3 s of clear frames: comes down


def test_start_covered_ignores_dark_frames_and_restarts_on_presence():
    c, clock = make(start_covered=True)
    c.set_session(True)
    for _ in range(5):
        c.report_presence(False, usable=False)   # covered / blank camera
        clock.t += 1
    assert c.state().screen_on
    c.report_presence(False)
    clock.t += 0.5
    c.report_presence(True)                   # someone walks in
    for _ in range(5):
        clock.t += 0.5
        c.report_presence(False)
    assert c.state().screen_on                # within hold, and clear timer restarted


def test_start_covered_needs_fresh_frames():
    c, clock = make(start_covered=True)
    c.set_session(True)
    c.report_presence(False)                  # one clear frame, then the camera stalls
    clock.t += 5
    c.tick()
    assert c.state().screen_on                # no frames: stays covered
    c.report_presence(False)                  # frames resume: the clear timer starts over
    assert c.state().screen_on
    for _ in range(4):
        clock.t += 0.8
        c.report_presence(False)
    assert not c.state().screen_on


def test_start_covered_rearms_on_next_session():
    c, clock = make(start_covered=True)
    c.set_session(True)
    for _ in range(8):
        c.report_presence(False)
        clock.t += 0.5
    assert not c.state().screen_on
    c.set_session(False)
    clock.t += 31
    c.tick()
    c.set_session(True)
    assert c.state().screen_on


# ---- scheduled privacy --------------------------------------------------------
import datetime as _dt  # noqa: E402


def make_sched(when, **kw):
    kw.setdefault("start_covered", False)
    cfg = Config(unlock_pin="1234", web_token="x", schedule_enabled=True,
                 schedule=[{"days": [0, 1, 2, 3, 4], "start": "08:00", "end": "18:00"}], **kw)
    clock = Clock()
    now = {"t": when}
    c = Controller(cfg, clock, wallclock=lambda: now["t"], h24=False)
    return c, clock, now


def test_schedule_covers_before_connecting():
    c, clock, now = make_sched(_dt.datetime(2026, 12, 9, 9, 30))   # a Wednesday
    st = c.state()
    assert st.screen_on and st.scheduled and st.input_blocked
    assert st.reason == "scheduled privacy until 6:00 PM"
    c.set_session(True)
    assert c.state().screen_on                # stays up as you connect: no gap
    now["t"] = _dt.datetime(2026, 12, 9, 18, 0)
    st = c.state()
    assert not st.screen_on and not st.scheduled


def test_schedule_off_hours_and_weekend():
    c, _, now = make_sched(_dt.datetime(2026, 12, 9, 7, 59))
    assert not c.state().screen_on
    now["t"] = _dt.datetime(2026, 12, 12, 10, 0)   # Saturday
    assert not c.state().screen_on


def test_schedule_input_blocking_optional_and_manual_off_wins():
    c, _, now = make_sched(_dt.datetime(2026, 12, 9, 10, 0), schedule_blocks_input=False)
    st = c.state()
    assert st.screen_on and not st.input_blocked
    c.set_mode("off")
    assert not c.state().screen_on


def test_pin_off_without_session_resets_on_next_session():
    c, _, now = make_sched(_dt.datetime(2026, 12, 9, 10, 0))
    c.pin_unlocked()                          # owner at the PC
    assert not c.state().screen_on
    c.set_session(True)                       # later, you connect remotely
    st = c.state()
    assert st.mode == "auto" and st.screen_on


def test_remote_off_during_session_is_kept():
    c, _, now = make_sched(_dt.datetime(2026, 12, 9, 10, 0))
    c.set_session(True)
    c.set_mode("off", source="web")
    c.set_session(True)
    assert c.state().mode == "off"
