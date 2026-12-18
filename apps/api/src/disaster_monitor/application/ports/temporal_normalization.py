"""Provider-neutral timestamp normalization at the adapter boundary."""

from datetime import UTC, datetime


def normalize_timestamp(value: object) -> datetime | None:
    """Normalize datetime, Unix timestamp, and ISO-8601 provider values."""
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1_000 if value > 100_000_000_000 else value
            return datetime.fromtimestamp(seconds, tz=UTC)
        if isinstance(value, str):
            value = datetime.fromisoformat(value.strip())
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        value.astimezone(UTC)  # Reject offsets that exceed the UTC datetime range.
        return value
    except (ValueError, OverflowError, OSError):
        return None
