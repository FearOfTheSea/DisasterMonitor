"""Validate country catalog source data and persisted update metadata."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, cast


def required_string(value: Mapping[str, Any], key: str) -> str:
    item = value.get(key)
    if not isinstance(item, str) or not item.strip():
        raise ValueError(f"Country catalog source is missing {key}.")
    return item.strip()


def json_object(value: object) -> Mapping[str, Any]:
    if isinstance(value, bytes):
        try:
            value = json.loads(value.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Country catalog source returned invalid JSON.") from error
    if not isinstance(value, Mapping):
        raise ValueError("Country catalog source JSON must be an object.")
    return cast(Mapping[str, Any], value)


def aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Country catalog automation requires timezone-aware time.")
    return value.astimezone(UTC)
