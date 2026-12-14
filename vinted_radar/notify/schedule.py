"""Тихие часы и часовой пояс."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


def tz(name: str):
    try:
        return ZoneInfo(name) if ZoneInfo else None
    except Exception:
        return None


def parse_quiet(spec: str) -> tuple[int, int] | None:
    """'23:00-07:00' | '23-7' → (минуты начала, минуты конца) или None."""
    if not spec:
        return None
    m = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*-\s*(\d{1,2})(?::(\d{2}))?\s*$", spec)
    if not m:
        return None
    a = int(m.group(1)) % 24 * 60 + int(m.group(2) or 0)
    b = int(m.group(3)) % 24 * 60 + int(m.group(4) or 0)
    return (a, b) if a != b else None


def quiet_until(spec: str, tzname: str, at: datetime | None = None) -> datetime | None:
    """Если сейчас тихие часы — момент их окончания, иначе None."""
    q = parse_quiet(spec)
    if not q:
        return None
    zone = tz(tzname)
    at = at or datetime.now(zone)
    mins = at.hour * 60 + at.minute
    start, end = q
    inside = (start <= mins < end) if start < end else (mins >= start or mins < end)
    if not inside:
        return None
    end_dt = at.replace(hour=end // 60, minute=end % 60, second=0, microsecond=0)
    if end_dt <= at:
        end_dt += timedelta(days=1)
    return end_dt
