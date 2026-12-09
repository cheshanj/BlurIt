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
