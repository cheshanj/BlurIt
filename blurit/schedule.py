"""Scheduled privacy: keep the privacy screen up during set hours.

A rule is ``{"days": [0, 1, 2, 3, 4], "start": "08:00", "end": "18:00"}``
with Monday = 0. An end at or before the start runs past midnight into the
next day (``22:00`` to ``06:00``); equal times mean the whole day.
"""

from __future__ import annotations

import datetime as dt

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def parse_hhmm(text: str) -> dt.time:
    h, m = str(text).strip().split(":")
    return dt.time(int(h), int(m))


def clean_rules(rules) -> list[dict]:
    """Validated copy of the rules; raises ValueError on bad input."""
    if not isinstance(rules, list) or len(rules) > 14:
        raise ValueError("schedule must be a list of up to 14 rules")
    out = []
    for r in rules:
        if not isinstance(r, dict):
            raise ValueError("each schedule rule must be an object")
        days = sorted({int(d) for d in r.get("days", [])})
        if not days or any(d < 0 or d > 6 for d in days):
            raise ValueError("pick at least one day for each schedule rule")
        start, end = parse_hhmm(r.get("start", "")), parse_hhmm(r.get("end", ""))
        out.append({"days": days, "start": start.strftime("%H:%M"), "end": end.strftime("%H:%M")})
    return out


def active_until(rules, now: dt.datetime) -> dt.datetime | None:
    """If a rule covers ``now``, the time the covering stretch ends; else None.

    Back-to-back rules are followed, so Mon-Fri 08:00-18:00 plus a Tue
    18:00-22:00 rule on a Tuesday reports 22:00.
    """
    end = _covering_end(rules, now)
    if end is None:
        return None
    for _ in range(8):  # follow adjoining rules, at most a week ahead
        nxt = _covering_end(rules, end)
        if nxt is None or nxt <= end:
            break
        end = nxt
    return end


def _covering_end(rules, now: dt.datetime) -> dt.datetime | None:
    best = None
    for r in rules or []:
        try:
            start, stop = parse_hhmm(r["start"]), parse_hhmm(r["end"])
            days = {int(d) for d in r["days"]}
        except (KeyError, ValueError, TypeError):
            continue
        # a window opened today, or one opened yesterday that runs past midnight
        for back in (0, 1):
            day = (now - dt.timedelta(days=back)).date()
            if day.weekday() not in days:
                continue
            opens = dt.datetime.combine(day, start)
            closes = dt.datetime.combine(day, stop)
            if closes <= opens:
                closes += dt.timedelta(days=1)
            if opens <= now.replace(tzinfo=None) < closes:
                best = closes if best is None else max(best, closes)
    return best


def next_start_text(rules, now: dt.datetime, h24: bool) -> str | None:
    """When the next scheduled stretch opens, e.g. '08:00 tomorrow'; None if never."""
    best = None
    for r in rules or []:
        for ahead in range(8):
            day = now.date() + dt.timedelta(days=ahead)
            opens = dt.datetime.combine(day, parse_hhmm(r["start"]))
            if day.weekday() in r["days"] and opens > now:
                best = opens if best is None else min(best, opens)
                break
    return None if best is None else describe_until(best, now, h24)


def describe_until(end: dt.datetime, now: dt.datetime, h24: bool) -> str:
    t = f"{end.hour:02d}:{end.minute:02d}" if h24 else \
        f"{(end.hour % 12) or 12}:{end.minute:02d} {'AM' if end.hour < 12 else 'PM'}"
    if end.date() == now.date():
        return t
    if end.date() == now.date() + dt.timedelta(days=1):
        return f"{t} tomorrow"
    return f"{DAY_NAMES[end.weekday()]} {t}"
