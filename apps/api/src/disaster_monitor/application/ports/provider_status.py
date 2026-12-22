"""Read provider activity and retain attributable acquisition attempts."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from disaster_monitor.domain.operations import (
    IngestJobStatus,
    ProviderAttempt,
    SourceSnapshotRecord,
)


@dataclass(frozen=True, slots=True)
class ProviderJobStatus:
    occurred_at: datetime
    status: IngestJobStatus
    last_error_code: str | None
    completed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProviderActivity:
    """Latest snapshot and bounded activity records, ordered newest first."""

    snapshot: SourceSnapshotRecord | None
    attempts: tuple[ProviderAttempt, ...]
    jobs: tuple[ProviderJobStatus, ...]


class ProviderStatusReader(Protocol):
    async def read_provider_activity(
        self, source_ids: tuple[str, ...], *, history_limit: int
    ) -> dict[str, ProviderActivity]:
        """Read bounded activity for each requested source from one store snapshot."""
        ...


class ProviderAttemptWriter(Protocol):
    async def record_provider_attempt(self, attempt: ProviderAttempt) -> None: ...
