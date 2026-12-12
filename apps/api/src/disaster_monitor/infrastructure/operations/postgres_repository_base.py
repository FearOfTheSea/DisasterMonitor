"""Shared PostgreSQL connection behavior for persistence adapters."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, LiteralString

import psycopg
from psycopg.abc import Params
from psycopg.rows import dict_row


class PostgresRepositoryBase:
    _dsn: str

    async def _connection(self) -> psycopg.AsyncConnection[Any]:
        return await psycopg.AsyncConnection.connect(self._dsn)

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[psycopg.AsyncCursor[tuple[Any, ...]]]:
        """Commit after cursor cleanup, or roll back on an exception."""
        async with await self._connection() as connection:
            async with connection.cursor() as cursor:
                yield cursor

    @asynccontextmanager
    async def _dict_transaction(
        self,
    ) -> AsyncIterator[psycopg.AsyncCursor[dict[str, Any]]]:
        """Use named result columns for the duration of one transaction."""
        async with await self._connection() as connection:
            async with connection.cursor(row_factory=dict_row) as cursor:
                yield cursor

    async def _insert(self, query: LiteralString, params: Params) -> bool:
        """Report whether a single-row insert succeeded or skipped a conflict."""
        return await self._execute(query, params) == 1

    async def _execute(self, query: LiteralString, params: Params) -> int:
        """Return the affected row count for a standalone statement."""
        async with self._transaction() as cursor:
            await cursor.execute(query, params)
            return cursor.rowcount

    async def _fetchone(
        self, query: LiteralString, params: Params | None = None
    ) -> dict[str, Any] | None:
        async with self._dict_transaction() as cursor:
            await cursor.execute(query, params)
            return await cursor.fetchone()

    async def _fetchall(
        self, query: LiteralString, params: Params | None = None
    ) -> list[dict[str, Any]]:
        async with self._dict_transaction() as cursor:
            await cursor.execute(query, params)
            return await cursor.fetchall()


class PostgresRepository(PostgresRepositoryBase):
    """Own a validated DSN for a standalone PostgreSQL adapter."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("PostgreSQL DSN must not be empty.")
        self._dsn = dsn
