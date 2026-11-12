"""Centralized WIB (UTC+7) parsing and display helpers.

Browser ``datetime-local`` values carry no timezone information. LabTrack
interprets those values as Western Indonesian Time (WIB, UTC+7), converts
them to aware UTC for persistence, and converts stored UTC values back to
WIB for display.
"""

from datetime import datetime, timedelta, timezone


WIB = timezone(timedelta(hours=7), "WIB")
WIB_INPUT_FORMAT = "%Y-%m-%dT%H:%M"
DISPLAY_FORMAT = "%Y-%m-%d %H:%M"

_INVALID_MESSAGE = "Datetime value is invalid."
_REQUIRED_MESSAGE = "Datetime value is required."
_TEXT_MESSAGE = "Datetime value must be text."


def parse_wib_datetime(value: object) -> datetime:
    """Parse a form datetime and return an aware UTC datetime.

    Naive values are interpreted as WIB. Explicitly offset-aware values are
    honored and converted to UTC. Values without a time component are
    rejected because a browser ``datetime-local`` input always includes one.
    """
    if not isinstance(value, str):
        raise ValueError(_TEXT_MESSAGE)

    cleaned = value.strip()
    if not cleaned:
        raise ValueError(_REQUIRED_MESSAGE)
    if len(cleaned) <= 10:
        raise ValueError(_INVALID_MESSAGE)

    try:
        parsed = datetime.fromisoformat(cleaned)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(_INVALID_MESSAGE) from exc

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=WIB)
    return parsed.astimezone(timezone.utc)


def to_wib(value: datetime) -> datetime:
    """Return an aware datetime converted to WIB.

    Naive values are treated as UTC, matching how SQLite results are
    normalized elsewhere in the application.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(WIB)


def format_wib(value: datetime | None, fmt: str = DISPLAY_FORMAT) -> str:
    """Format a UTC datetime for WIB display; ``None`` renders as empty text."""
    if value is None:
        return ""
    return to_wib(value).strftime(fmt)


def format_wib_input(value: datetime) -> str:
    """Format a datetime for a ``datetime-local`` input value in WIB."""
    return format_wib(value, WIB_INPUT_FORMAT)
