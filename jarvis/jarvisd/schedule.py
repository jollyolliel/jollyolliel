"""Schedule specs -> next run time. Standard library only.

Accepted specs (case-insensitive, times are local to JARVIS_TZ):
  every 30 minutes | every 2 hours | every day
  daily 07:30 | weekdays 08:00 | weekends 09:30 | weekly mon 18:00
  once 2026-12-01 09:00
  <5-field cron>   e.g.  30 7 * * 1-5
"""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

DOW = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 0}
UNIT = {"minute": 60, "minutes": 60, "min": 60, "mins": 60, "hour": 3600, "hours": 3600, "hr": 3600,
        "day": 86400, "days": 86400}


def _field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = int(s)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
            if step != 1:
                b = hi
        if a < lo or b > hi or a > b or step < 1:
            raise ValueError(f"cron field out of range: {spec!r}")
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: str):
    f = expr.split()
    if len(f) != 5:
        raise ValueError("cron needs 5 fields: minute hour day month weekday")
    dow = {d % 7 for d in _field(f[4].replace("7", "0") if f[4] == "7" else f[4], 0, 7)}
    return _field(f[0], 0, 59), _field(f[1], 0, 23), _field(f[2], 1, 31), _field(f[3], 1, 12), dow, f[2] != "*", f[4] != "*"


def normalize(spec: str) -> tuple[str, str]:
    """Return (kind, value): kind is 'cron', 'every' (seconds) or 'once' (iso local)."""
    s = " ".join(spec.lower().split())
    m = re.fullmatch(r"every (\d+) ?(\w+)", s) or re.fullmatch(r"every (day|hour|minute)()", s)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else 1
        unit = m.group(2) or m.group(1)
        if unit not in UNIT:
            raise ValueError(f"unknown unit {unit!r}")
        if n * UNIT[unit] < 60:
            raise ValueError("minimum interval is one minute")
        return "every", str(n * UNIT[unit])
    m = re.fullmatch(r"(daily|weekdays|weekends) (\d{1,2}):(\d{2})", s)
    if m:
        dow = {"daily": "*", "weekdays": "1-5", "weekends": "0,6"}[m.group(1)]
        return "cron", f"{int(m.group(3))} {int(m.group(2))} * * {dow}"
    m = re.fullmatch(r"weekly (\w{3})\w* (\d{1,2}):(\d{2})", s)
    if m and m.group(1) in DOW:
        return "cron", f"{int(m.group(3))} {int(m.group(2))} * * {DOW[m.group(1)]}"
    m = re.fullmatch(r"once (\d{4}-\d{2}-\d{2}) (\d{1,2}:\d{2})", s)
    if m:
        return "once", f"{m.group(1)} {m.group(2)}"
    parse_cron(s)  # validates
    return "cron", s


def next_run(spec: str, after: float, tz: str = "UTC", last_run: float | None = None) -> float | None:
    """Next fire time strictly after `after` (epoch seconds), or None if it never fires again."""
    kind, val = normalize(spec)
    zone = ZoneInfo(tz)
    if kind == "every":
        return (last_run or after) + int(val) if (last_run or after) + int(val) > after else after + int(val)
    if kind == "once":
        t = dt.datetime.strptime(val, "%Y-%m-%d %H:%M").replace(tzinfo=zone).timestamp()
        return t if t > after else None
    mins, hours, days, months, dow, dom_set, dow_set = parse_cron(val)
    t = dt.datetime.fromtimestamp(after, zone).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    for _ in range(366 * 24 * 60):
        day_ok = ((t.day in days) or not dom_set) if not (dom_set and dow_set) else (t.day in days or ((t.weekday() + 1) % 7) in dow)
        if dom_set and dow_set:
            pass
        elif dow_set:
            day_ok = ((t.weekday() + 1) % 7) in dow
        elif dom_set:
            day_ok = t.day in days
        else:
            day_ok = True
        if t.month not in months or not day_ok:
            t = (t + dt.timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if t.hour not in hours:
            t = (t + dt.timedelta(hours=1)).replace(minute=0)
            continue
        if t.minute not in mins:
            t += dt.timedelta(minutes=1)
            continue
        return t.timestamp()
    return None
