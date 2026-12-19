"""Identifier roles distinguish physical occurrences from shared context."""

from enum import StrEnum


class EventIdentifierRole(StrEnum):
    PHYSICAL_EVENT = "physical_event"
    CONTEXT = "context"


def event_identifier_role(identifier: str) -> EventIdentifierRole:
    """GLIDE and sequence references can cover several physical occurrences."""
    # Fragments and JSON-LD blank nodes are local to a publisher document.
    value = identifier.strip().casefold()
    if not value or value.startswith(("#", "_:")):
        return EventIdentifierRole.CONTEXT
    namespace = value.split(":", 1)[0]
    if namespace in {"glide", "sequence", "earthquake-sequence", "parent"}:
        return EventIdentifierRole.CONTEXT
    return EventIdentifierRole.PHYSICAL_EVENT
