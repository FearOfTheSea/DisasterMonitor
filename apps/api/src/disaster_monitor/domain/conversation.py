"""Framework-independent assistant conversation records."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum

type JsonValue = (
    None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]
)


class ConversationRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True, slots=True)
class AssistantMessagePayload:
    """Versioned application response state retained with an assistant turn."""

    schema_version: str
    data: dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class ConversationMessage:
    message_id: str
    conversation_id: str
    role: ConversationRole
    content: str
    created_at: datetime
    assistant_payload: AssistantMessagePayload | None = None

    def ordered_after(self, previous_at: datetime) -> ConversationMessage:
        created_at = max(self.created_at, previous_at + timedelta(microseconds=1))
        return replace(self, created_at=created_at)


@dataclass(frozen=True, slots=True)
class Conversation:
    conversation_id: str
    created_at: datetime
    updated_at: datetime
    messages: tuple[ConversationMessage, ...] = ()


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    """One completed question and answer for a single transcript."""

    user: ConversationMessage
    assistant: ConversationMessage

    def __post_init__(self) -> None:
        if (
            self.user.role is not ConversationRole.USER
            or self.assistant.role is not ConversationRole.ASSISTANT
            or self.user.conversation_id != self.assistant.conversation_id
            or self.user.message_id == self.assistant.message_id
        ):
            raise ValueError("A turn requires a distinct question and answer.")

    @property
    def conversation_id(self) -> str:
        return self.user.conversation_id

    def new_conversation(self) -> Conversation:
        return Conversation(
            self.conversation_id,
            created_at=self.user.created_at,
            updated_at=self.user.created_at,
        )

    def ordered_after(
        self, previous_at: datetime
    ) -> tuple[ConversationMessage, ConversationMessage]:
        user = self.user.ordered_after(previous_at)
        return user, self.assistant.ordered_after(user.created_at)


@dataclass(frozen=True, slots=True)
class ConversationSummary:
    conversation_id: str
    created_at: datetime
    updated_at: datetime
    preview: str


def conversation_preview(messages: tuple[ConversationMessage, ...]) -> str:
    """Return a bounded preview from the first user turn only."""
    for message in messages:
        if message.role is ConversationRole.USER:
            return message.content[:120]
    return ""
