"""Read primitive feed fields without coercing unsupported record types."""

from collections.abc import Mapping
from math import isfinite


def trimmed_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def require_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} is not an object")
    return value


def feed_identifier(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    return trimmed_text(value)


def finite_number(value: object) -> float | int | None:
    """Keep JSON numbers only when downstream float calculations are possible."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if isfinite(value) else None
    except OverflowError:
        return None


def require_number(value: object, label: str) -> float:
    number = finite_number(value)
    if number is None:
        raise ValueError(f"{label} is invalid")
    return float(number)
