"""Deterministic in-memory operational repository for tests and safe fallback."""

from disaster_monitor.infrastructure.operations.memory_provider_status import (
    MemoryProviderStatusReader,
)
from disaster_monitor.infrastructure.operations.memory_queue_port import QueueMemoryPort
from disaster_monitor.infrastructure.operations.memory_watch_port import WatchMemoryPort


class InMemoryOperationalRepository(
    QueueMemoryPort, WatchMemoryPort, MemoryProviderStatusReader
):
    """Reference implementation with the same idempotency and retry semantics."""

    durable = False
