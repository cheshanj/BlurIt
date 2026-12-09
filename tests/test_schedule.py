import datetime as dt

import pytest

from blurit import schedule as sch

WEEKDAYS = [{"days": [0, 1, 2, 3, 4], "start": "08:00", "end": "18:00"}]


def test_inside_and_outside():
    assert sch.active_until(WEEKDAYS, dt.datetime(2026, 12, 9, 8, 0)) == dt.datetime(2026, 12, 9, 18, 0)
    assert sch.active_until(WEEKDAYS, dt.datetime(2026, 12, 9, 18, 0)) is None
    assert sch.active_until(WEEKDAYS, dt.datetime(2026, 12, 13, 12, 0)) is None   # Sunday


def test_overnight_rule_runs_into_next_day():
    rules = [{"days": [4], "start": "22:00", "end": "06:00"}]          # Friday night
    assert sch.active_until(rules, dt.datetime(2026, 12, 11, 23, 0)) == dt.datetime(2026, 12, 12, 6, 0)
    assert sch.active_until(rules, dt.datetime(2026, 12, 12, 5, 59)) == dt.datetime(2026, 12, 12, 6, 0)
    assert sch.active_until(rules, dt.datetime(2026, 12, 12, 22, 30)) is None     # Saturday isn't listed


def test_equal_times_mean_all_day_and_adjoining_rules_chain():
    rules = [{"days": [2], "start": "00:00", "end": "00:00"},
             {"days": [3], "start": "00:00", "end": "09:00"}]
    assert sch.active_until(rules, dt.datetime(2026, 12, 9, 15, 0)) == dt.datetime(2026, 12, 10, 9, 0)


def test_clean_rules_validates():
    assert sch.clean_rules([{"days": [4, 0, 0], "start": "8:05", "end": "17:30"}]) == \
        [{"days": [0, 4], "start": "08:05", "end": "17:30"}]
    for bad in ([{"days": [], "start": "08:00", "end": "09:00"}],
                [{"days": [7], "start": "08:00", "end": "09:00"}],
                [{"days": [1], "start": "25:00", "end": "09:00"}],
                "nope"):
        with pytest.raises((ValueError, TypeError)):
            sch.clean_rules(bad)


def test_describe_until():
    now = dt.datetime(2026, 12, 9, 10, 0)
    assert sch.describe_until(dt.datetime(2026, 12, 9, 18, 0), now, False) == "6:00 PM"
    assert sch.describe_until(dt.datetime(2026, 12, 10, 6, 0), now, True) == "06:00 tomorrow"
    assert sch.describe_until(dt.datetime(2026, 12, 12, 6, 0), now, True) == "Sat 06:00"
