"""PostgreSQL adapter for durable assistant conversations."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

import psycopg

from disaster_monitor.domain.conversation import (
    AssistantMessagePayload,
    Conversation,
    ConversationMessage,
    ConversationRole,
    ConversationSummary,
    ConversationTurn,
)
from disaster_monitor.domain.errors import (
    ConversationChangedError,
    ConversationNotFoundError,
)
from disaster_monitor.infrastructure.operations.postgres_repository_base import (
    PostgresRepository,
)

if TYPE_CHECKING:
    from disaster_monitor.infrastructure.memory.postgres_repository import (
        PostgresMemoryRepository,
    )


class PostgresConversationRepository(PostgresRepository):
    async def create(self, conversation: Conversation) -> None:
        async with self._transaction() as cursor:
            await _insert_conversation(cursor, conversation)

    async def get(self, conversation_id: str) -> Conversation | None:
        rows = await self._fetchall(
            """
            SELECT c.conversation_id, c.created_at AS conversation_created_at,
                   c.updated_at, m.message_id, m.role, m.content,
                   m.created_at, m.assistant_payload
            FROM conversation c
            LEFT JOIN conversation_message m USING (conversation_id)
            WHERE c.conversation_id=%s
            ORDER BY m.created_at, m.message_id
            """,
            (conversation_id,),
        )
        if not rows:
            return None
        row = rows[0]
        return Conversation(
            conversation_id=str(row["conversation_id"]),
            created_at=cast(datetime, row["conversation_created_at"]),
            updated_at=cast(datetime, row["updated_at"]),
            messages=tuple(
                _message(item) for item in rows if item["message_id"] is not None
            ),
        )

    async def list(self) -> tuple[ConversationSummary, ...]:
        rows = await self._fetchall(
            """
            SELECT
                conversation_id, created_at, updated_at,
                COALESCE((
                    SELECT content
                    FROM conversation_message AS message
                    WHERE message.conversation_id = conversation.conversation_id
                      AND message.role = 'user'
                    ORDER BY message.created_at, message.message_id
                    LIMIT 1
                ), '') AS preview
            FROM conversation
            ORDER BY updated_at DESC, conversation_id DESC
            """
        )
        return tuple(
            ConversationSummary(
                conversation_id=str(row["conversation_id"]),
                created_at=cast(datetime, row["created_at"]),
                updated_at=cast(datetime, row["updated_at"]),
                preview=str(row["preview"])[:120],
            )
            for row in rows
        )

    async def append(self, message: ConversationMessage) -> None:
        async with self._transaction() as cursor:
            updated_at = await _lock_transcript(cursor, message.conversation_id)
            await _store_messages(cursor, (message.ordered_after(updated_at),))

    async def save_turn(
        self, turn: ConversationTurn, *, expected_updated_at: datetime | None
    ) -> None:
        async with self._transaction() as cursor:
            if expected_updated_at is None:
                conversation = turn.new_conversation()
                await _insert_conversation(cursor, conversation)
                updated_at = conversation.updated_at
            else:
                updated_at = await _lock_transcript(cursor, turn.conversation_id)
                if updated_at != expected_updated_at:
                    raise ConversationChangedError
            await _store_messages(cursor, turn.ordered_after(updated_at))

    async def delete(self, conversation_id: str) -> bool:
        changed = await self._execute(
            "DELETE FROM conversation WHERE conversation_id=%s",
            (conversation_id,),
        )
        return changed == 1

    def shares_database_with(self, memories: PostgresMemoryRepository) -> bool:
        """Report whether FK cascade covers the supplied memory repository."""
        return memories.uses_database(self._dsn)


async def _insert_conversation(
    cursor: psycopg.AsyncCursor[tuple[Any, ...]], conversation: Conversation
) -> None:
    await cursor.execute(
        """
        INSERT INTO conversation(conversation_id, created_at, updated_at)
        VALUES (%s, %s, %s)
        """,
        (
            conversation.conversation_id,
            conversation.created_at,
            conversation.updated_at,
        ),
    )


async def _lock_transcript(
    cursor: psycopg.AsyncCursor[tuple[Any, ...]], conversation_id: str
) -> datetime:
    await cursor.execute(
        "SELECT updated_at FROM conversation WHERE conversation_id=%s FOR UPDATE",
        (conversation_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        raise ConversationNotFoundError(conversation_id)
    return cast(datetime, row[0])


async def _store_messages(
    cursor: psycopg.AsyncCursor[tuple[Any, ...]],
    messages: tuple[ConversationMessage, ...],
) -> None:
    for message in messages:
        payload = message.assistant_payload
        await cursor.execute(
            """
            INSERT INTO conversation_message(
                message_id, conversation_id, role, content, created_at,
                assistant_payload
            ) VALUES (%s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                message.message_id,
                message.conversation_id,
                message.role.value,
                message.content,
                message.created_at,
                None
                if payload is None
                else json.dumps(
                    {"schema_version": payload.schema_version, "data": payload.data}
                ),
            ),
        )
    latest = messages[-1]
    await cursor.execute(
        "UPDATE conversation SET updated_at=%s WHERE conversation_id=%s",
        (latest.created_at, latest.conversation_id),
    )


def _message(row: dict[str, Any]) -> ConversationMessage:
    return ConversationMessage(
        message_id=str(row["message_id"]),
        conversation_id=str(row["conversation_id"]),
        role=ConversationRole(str(row["role"])),
        content=str(row["content"]),
        created_at=cast(datetime, row["created_at"]),
        assistant_payload=_assistant_payload(row.get("assistant_payload")),
    )


def _assistant_payload(value: object) -> AssistantMessagePayload | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise TypeError("Stored assistant payload must be a JSON object.")
    schema_version = value.get("schema_version")
    data = value.get("data")
    if not isinstance(schema_version, str) or not isinstance(data, dict):
        raise TypeError("Stored assistant payload envelope is malformed.")
    return AssistantMessagePayload(schema_version, cast(dict[str, Any], data))
