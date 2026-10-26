"""Normalisers shared by drafting (best effort) and commit (strict). One definition of "valid"."""
import os
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def clinic_zone() -> ZoneInfo:
    return ZoneInfo(os.environ.get("CLINIC_TZ", "Asia/Kolkata"))


def clinic_today() -> date:
    return datetime.now(clinic_zone()).date()


def norm_phone(raw: str | None) -> str | None:
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 10:
        return "+91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    return None  # unrecognised format: treated as missing, not guessed


def norm_date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def norm_time(raw: str | None) -> str | None:
    """'16:00', '9:30', '9:30am', '4 pm', '4pm' -> 'HH:MM'. Anything else is None (missing), never guessed."""
    m = re.fullmatch(r"(\d{1,2})(?::([0-5]\d))?\s*([ap]\.?m\.?)?", (raw or "").strip().lower())
    if not m:
        return None
    h, minute, ampm = int(m[1]), int(m[2] or 0), m[3]
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ampm[0] == "p" else 0)
    elif m[2] is None or h > 23:  # a bare "4" is ambiguous
        return None
    return f"{h:02d}:{minute:02d}"


_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def resolve_relative(today: date, relative: str | None, in_days: int | None) -> date | None:
    """Deterministic date arithmetic. A weekday name means the first such day strictly after today."""
    if in_days is not None:
        return today + timedelta(days=in_days) if 0 <= in_days <= 366 else None
    if relative in ("today", "tomorrow", "day_after_tomorrow"):
        return today + timedelta(days={"today": 0, "tomorrow": 1, "day_after_tomorrow": 2}[relative])
    if relative in _WEEKDAYS:
        return today + timedelta(days=(_WEEKDAYS.index(relative) - today.weekday() - 1) % 7 + 1)
    return None


def resolve_calendar(today: date, day: int | None, month: int | None, year: int | None) -> date | None:
    """A stated calendar date. Missing year = this year, or next year if that date already passed."""
    if not day or not month:
        return None
    try:
        d = date(year or today.year, month, day)
    except ValueError:
        return None
    if year is None and d < today:
        try:
            d = date(today.year + 1, month, day)
        except ValueError:
            return None
    return d


def to_local(iso: str | None) -> tuple[str, str] | tuple[None, None]:
    """Stored UTC timestamp -> (clinic-local date, clinic-local HH:MM)."""
    if not iso:
        return None, None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso[:10], None
    dt = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(clinic_zone())
    return dt.date().isoformat(), dt.strftime("%H:%M")
