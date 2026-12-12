"""Read provider activity from the in-memory operational store."""

from collections import defaultdict

from disaster_monitor.application.ports.provider_status import (
    ProviderActivity,
    ProviderJobStatus,
)
from disaster_monitor.domain.operations import IngestJob, SourceSnapshotRecord
from disaster_monitor.infrastructure.operations.memory_evidence_port import (
    EvidenceMemoryPort,
)
from disaster_monitor.infrastructure.operations.memory_provider_news_port import (
    ProviderNewsMemoryPort,
)


class MemoryProviderStatusReader(EvidenceMemoryPort, ProviderNewsMemoryPort):
    async def read_provider_activity(
        self, source_ids: tuple[str, ...], *, history_limit: int
    ) -> dict[str, ProviderActivity]:
        if not 1 <= history_limit <= 500:
            raise ValueError(
                "Provider attempt history limit must be between 1 and 500."
            )
        selected = set(source_ids)
        snapshots: dict[str, SourceSnapshotRecord] = {}
        for snapshot in self.snapshot_records.values():
            if snapshot.source_id not in selected:
                continue
            previous = snapshots.get(snapshot.source_id)
            if previous is None or (snapshot.retrieved_at, snapshot.snapshot_id) > (
                previous.retrieved_at,
                previous.snapshot_id,
            ):
                snapshots[snapshot.source_id] = snapshot
        jobs: dict[str, list[IngestJob]] = defaultdict(list)
        for job in self.jobs.values():
            if job.source_id in selected:
                jobs[job.source_id].append(job)
        return {
            source_id: ProviderActivity(
                snapshots.get(source_id),
                tuple(self.provider_attempt_records.get(source_id, ())[:history_limit]),
                _recent_jobs(jobs[source_id], history_limit),
            )
            for source_id in selected
        }


def _recent_jobs(jobs: list[IngestJob], limit: int) -> tuple[ProviderJobStatus, ...]:
    jobs.sort(
        key=lambda job: (job.claimed_at or job.created_at, job.job_id), reverse=True
    )
    return tuple(
        ProviderJobStatus(
            job.claimed_at or job.created_at, job.status, job.last_error_code
        )
        for job in jobs[:limit]
    )
