"""Application port for durable assistant transcript storage."""

from datetime import datetime
from typing import Protocol

from disaster_monitor.domain.conversation import (
    Conversation,
    ConversationSummary,
    ConversationTurn,
)


class ConversationReader(Protocol):
    async def get(self, conversation_id: str) -> Conversation | None: ...

    async def list(self) -> tuple[ConversationSummary, ...]: ...


class ConversationStore(ConversationReader, Protocol):
    async def save_turn(
        self, turn: ConversationTurn, *, expected_updated_at: datetime | None
    ) -> None:
        """Commit both messages. A missing expected revision creates the transcript."""
        ...
