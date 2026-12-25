"""Provider-neutral timestamp normalization at the adapter boundary."""

import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


def parse_iso_timestamp(value: str) -> datetime:
    """Preserve the source offset without carrying invalid minutes into hours."""
    offset = re.search(r"[+-]\d{2}:?(\d{2})(?::?(\d{2}))?(?:[.,]\d+)?$", value)
    if offset and any(int(part) >= 60 for part in offset.groups("0")):
        raise ValueError("Invalid UTC offset")
    return datetime.fromisoformat(value)


def parse_rss_timestamp(value: str) -> datetime:
    """Check numeric email-style zones before the parser normalizes them."""
    if re.search(r"(?:^|\s)[+-]\d{2}[6-9]\d(?=\s|$)", value):
        raise ValueError("Invalid RSS UTC offset")
    return parsedate_to_datetime(value)


def normalize_timestamp(value: object) -> datetime | None:
    """Normalize datetime, Unix timestamp, and ISO-8601 provider values."""
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1_000 if value > 100_000_000_000 else value
            return datetime.fromtimestamp(seconds, tz=UTC)
        if isinstance(value, str):
            value = parse_iso_timestamp(value.strip())
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        value.astimezone(UTC)  # Reject offsets that exceed the UTC datetime range.
        return value
    except (ValueError, OverflowError, OSError):
        return None
