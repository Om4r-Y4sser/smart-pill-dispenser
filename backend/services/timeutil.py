"""Cairo-timezone helpers shared by the scheduler and the dispensing service."""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Union
from zoneinfo import ZoneInfo

TIMEZONE_NAME = "Africa/Cairo"
CAIRO = ZoneInfo(TIMEZONE_NAME)

DateTimeLike = Union[str, datetime]


def now_cairo() -> datetime:
    """Current Cairo-aware datetime."""
    return datetime.now(CAIRO)


def to_cairo(value: DateTimeLike) -> datetime:
    """Convert an ISO string or datetime to a Cairo-aware datetime.

    Naive values are interpreted as Cairo local time.
    """
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        value = datetime.fromisoformat(text)
    if not isinstance(value, datetime):
        raise TypeError(f"Expected ISO string or datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        return value.replace(tzinfo=CAIRO)
    return value.astimezone(CAIRO)


def occurrence_key(value: DateTimeLike) -> str:
    """Canonical identifier of a schedule occurrence (Cairo ISO, minute precision)."""
    return to_cairo(value).replace(second=0, microsecond=0).isoformat()


def parse_hhmm(text: str) -> time:
    """Parse 'HH:MM' (24h). Raises ValueError when invalid."""
    if not isinstance(text, str):
        raise ValueError("time must be a 'HH:MM' string")
    parts = text.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError(f"invalid time {text!r}, expected 'HH:MM'")
    return time(int(parts[0]), int(parts[1]))


def parse_date(text: str) -> date:
    """Parse 'YYYY-MM-DD'. Raises ValueError when invalid."""
    if not isinstance(text, str):
        raise ValueError("date must be a 'YYYY-MM-DD' string")
    return date.fromisoformat(text.strip())
