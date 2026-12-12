"""Strict primitive coercion helpers for the ground-imagery repository codec."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


def mapping(document: Mapping[str, Any], name: str) -> dict[str, Any]:
    return mapping_value(document.get(name))


def mapping_value(value: object) -> dict[str, Any]:
    return dict(require_mapping(value))


def require_mapping(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("A durable imagery document contains a non-object value.")
    return value


def list_value(document: Mapping[str, Any], name: str) -> list[Any]:
    value = document.get(name)
    if not isinstance(value, list):
        raise ValueError(f"A durable imagery document field {name} is not a list.")
    return value


def string(document: Mapping[str, Any], name: str) -> str:
    value = document.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"A durable imagery document field {name} is not a string.")
    return value


def string_value(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"A durable imagery document item in {name} is not a string.")
    return value


def integer(document: Mapping[str, Any], name: str) -> int:
    value = document.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"A durable imagery document field {name} is not an integer.")
    return value


def optional_integer(document: Mapping[str, Any], name: str) -> int | None:
    return None if document.get(name) is None else integer(document, name)


def boolean(document: Mapping[str, Any], name: str, *, default: bool = False) -> bool:
    value = document.get(name, default)
    if not isinstance(value, bool):
        raise ValueError(f"A durable imagery document field {name} is not a boolean.")
    return value


def number(document: Mapping[str, Any], name: str) -> float:
    value = document.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"A durable imagery document field {name} is not numeric.")
    return float(value)


def number_item(value: object) -> float:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("A component coverage entry must contain two values.")
    item = value[1]
    if isinstance(item, bool) or not isinstance(item, (int, float)):
        raise ValueError("A component coverage value is not numeric.")
    return float(item)


def string_first(value: object, name: str) -> str:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"A durable imagery pair in {name} must contain two values.")
    return string_value(value[0], name)


def string_pair(value: object, name: str) -> tuple[str, str]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"A durable imagery pair in {name} must contain two values.")
    return string_value(value[0], name), string_value(value[1], name)


def datetime_value(document: Mapping[str, Any], name: str) -> datetime:
    value = string(document, name)
    return parse_datetime(value)


def optional_datetime(document: Mapping[str, Any], name: str) -> datetime | None:
    return None if document.get(name) is None else datetime_value(document, name)


def optional_timestamp_document(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def parse_datetime(value: object) -> datetime:
    return datetime.fromisoformat(string_value(value, "timestamp"))


@dataclass(frozen=True, slots=True)
class DocumentField:
    """Read and write one named field in the version-one imagery document."""

    read: Callable[[Mapping[str, Any], str], Any]
    write: Callable[[Any], object] | None = None


class DocumentLayout[Record]:
    """Keep the persisted field allowlist and its conversion rules together."""

    def __init__(self, record_type: type[Record], /, **fields: DocumentField) -> None:
        self._record_type = record_type
        self._fields = fields
        self._writers = {
            name: field.write
            for name, field in fields.items()
            if field.write is not None
        }

    def encode(self, record: Record) -> dict[str, Any]:
        document = {name: getattr(record, name) for name in self._fields}
        for name, write in self._writers.items():
            document[name] = write(document[name])
        return document

    def decode(self, document: Mapping[str, Any], /, **decoded: Any) -> Record:
        return self._record_type(
            **{
                name: decoded[name] if name in decoded else field.read(document, name)
                for name, field in self._fields.items()
            }
        )

    def object_field(self) -> DocumentField:
        return DocumentField(
            lambda document, name: self.decode(mapping(document, name)),
            self.encode,
        )


def nullable(field: DocumentField) -> DocumentField:
    write = field.write
    return DocumentField(
        lambda document, name: (
            None if document.get(name) is None else field.read(document, name)
        ),
        None
        if write is None
        else lambda value: None if value is None else write(value),
    )


def enum_field[Choice: StrEnum](choice: type[Choice]) -> DocumentField:
    return DocumentField(
        lambda document, name: choice(string(document, name)), lambda value: value.value
    )


def text_list(document: Mapping[str, Any], name: str) -> tuple[str, ...]:
    return tuple(string_value(item, name) for item in list_value(document, name))


TEXT = DocumentField(string)
INTEGER = DocumentField(integer)
FLAG = DocumentField(boolean)
NUMBER = DocumentField(number)
TIMESTAMP = DocumentField(datetime_value, lambda value: value.isoformat())
TEXT_LIST = DocumentField(text_list, list)
TEXT_PAIRS = DocumentField(
    lambda document, name: tuple(
        string_pair(item, name) for item in list_value(document, name)
    ),
    lambda items: [list(item) for item in items],
)
