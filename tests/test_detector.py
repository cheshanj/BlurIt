import numpy as np

from blurit.config import Config
from blurit.detector import PresenceDetector


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def run(trigger):
    cfg = Config(unlock_pin="1", web_token="x", trigger=trigger, motion_sustain_seconds=1.0)
    clock = Clock()
    d = PresenceDetector(cfg, clock)
    still = np.full((240, 320, 3), 90, np.uint8)
    results = []
    for _ in range(40):          # learn the empty background
        clock.t += 0.1
        results.append(d.process(still))
    quiet = any(results[-10:])
    moving = []
    for i in range(30):          # a big block moving across the frame
        clock.t += 0.1
        f = still.copy()
        x = (i * 9) % 220
        f[40:200, x:x + 100] = 230
        moving.append(d.process(f))
    return quiet, moving


def test_motion_trigger():
    quiet, moving = run("motion")
    assert not quiet
    assert any(moving)


def test_sustained_motion_backup():
    quiet, moving = run("person_or_motion")
    assert not quiet
    assert not moving[0]          # brief motion alone is not enough
    assert any(moving[12:])       # motion lasting > 1 s triggers


def test_person_check_slows_down_only_in_a_still_empty_room():
    clock = Clock()
    d = PresenceDetector(Config(unlock_pin="1", web_token="x"), clock)
    checks = []
    d.person = lambda *_: checks.append(clock.t) or False
    still = np.full((240, 320, 3), 90, np.uint8)

    def go(seconds, frame=still):
        checks.clear()
        for _ in range(int(seconds * 10)):
            clock.t += 0.1
            d.process(frame)
        return len(checks)

    assert go(4) >= 8                     # just started: full rate
    go(3)
    assert 3 <= go(8) <= 5                # empty and still
    stir = still.copy()
    stir[100:112, 100:112] = 230          # a small movement, below what counts as motion
    clock.t += 0.1
    checks.clear()
    d.process(stir)
    assert d.motion_fraction < d.cfg.motion_min_area_fraction
    assert go(3) >= 6                     # straight back to full rate
    d.person = lambda *_: checks.append(clock.t) or True
    go(6)
    assert go(4) >= 8                     # someone sitting still keeps the full rate
