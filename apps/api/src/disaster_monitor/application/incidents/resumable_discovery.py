"""Durable collection, independent article workers and progressive projection."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from random import random
from time import monotonic
from typing import Literal
from uuid import uuid4

from disaster_monitor.application.incidents.collection_planning import (
    plan_alternate_reports,
    plan_collection,
)
from disaster_monitor.application.incidents.discovery_report_versions import (
    assess_article_versions,
    publication_notice,
)
from disaster_monitor.application.ports.collection import (
    COLLECTION_RATE_LIMIT_MINIMUM_SECONDS,
    CollectionArticleReader,
    CollectionJournal,
    CollectionProvider,
)
from disaster_monitor.application.ports.discovery import (
    DiscoveryCapacityError,
    UnreadableDiscoveryRun,
)
from disaster_monitor.domain.collection import (
    ClaimedCollectionWork,
    CollectionProviderError,
)
from disaster_monitor.domain.discovery import (
    CollectionProgress,
    DiscoveryRun,
    ReportingInterval,
    group_reports,
    supplement_events,
)

logger = logging.getLogger(__name__)
_PUBLISHER_WORKERS = 4
_COLLECTION_INTERRUPTED = (
    "Collection paused after an internal error. Remaining work can be retried."
)


def _retry_delay(error: CollectionProviderError, now: datetime) -> float:
    delay = error.retry_after_seconds or 0
    # Reserve the final second for rounding on timestamp conversion.
    latest = datetime.max.replace(tzinfo=UTC, microsecond=0)
    return delay if 0 < delay < (latest - now).total_seconds() else 0


@asynccontextmanager
async def _pass_timeout(deadline: float) -> AsyncIterator[None]:
    # Release the lease for continuation without treating the end of this
    # pass as a provider failure or imposing a host-wide cooldown.
    remaining = deadline - monotonic()
    timeout = asyncio.timeout(remaining)
    try:
        async with timeout:
            if remaining <= 0:
                raise TimeoutError
            yield
    except TimeoutError as error:
        if remaining > 0 and not timeout.expired():
            raise
        raise CollectionProviderError(
            "work_deferred", "Collection pass time limit reached."
        ) from error


class ResumableDiscovery:
    def __init__(
        self,
        providers: tuple[CollectionProvider, ...],
        reader: CollectionArticleReader,
        journal: CollectionJournal,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        page_budget: int = 28,
        pass_seconds: float = 180,
        search_timeout: float = 60,
        article_timeout: float = 20,
        country_names: frozenset[str] = frozenset(),
    ) -> None:
        self._providers = providers
        self._by_provider = {p.source_id: p for p in providers}
        self._reader = reader
        self._journal = journal
        self._clock = clock
        self._budget = page_budget
        self._pass_seconds = pass_seconds
        self._search_timeout = search_timeout
        self._article_timeout = article_timeout
        self._country_names = country_names
        self._pump_task: asyncio.Task[None] | None = None
        self._restart_requested = False
        self._projection_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._closing = False
        self._dirty = asyncio.Event()

    async def start(self, days: int = 7) -> DiscoveryRun:
        now = self._clock()
        run = DiscoveryRun(
            str(uuid4()),
            ReportingInterval.at_start(days, now),
            collection=CollectionProgress(),
        )
        partitions = plan_collection(run.interval, self._providers, observed_at=now)
        async with self._lifecycle_lock:
            await self._accept(
                self._journal.attach(run, partitions, now=now, budget=self._budget)
            )
        return run

    async def get(self, scan_id: str) -> DiscoveryRun:
        run = await self._journal.read(scan_id)
        if run is None:
            raise LookupError("Scan not found or retained scan expired.")
        return run

    async def continue_collection(self, scan_id: str) -> DiscoveryRun:
        async with self._lifecycle_lock:
            run = await self.get(scan_id)
            now = self._clock()
            await self._accept(
                self._journal.continue_scan(
                    scan_id,
                    now=now,
                    budget=self._budget,
                    partitions=plan_collection(
                        run.interval, self._providers, observed_at=now
                    ),
                )
            )
        return await self.get(scan_id)

    async def _accept(self, write: Coroutine[object, object, None]) -> None:
        # A dispatched journal transaction may commit after the caller leaves.
        # Keep the lifecycle lock until its work is scheduled or left for recovery.
        saving = asyncio.create_task(write)
        try:
            await asyncio.shield(saving)
        except asyncio.CancelledError:
            await saving
            self._kick()
            raise
        self._kick()

    def _kick(self) -> None:
        if self._closing:
            return
        self._dirty.set()
        if self._pump_task is None or self._pump_task.done():
            self._restart_requested = False
            self._pump_task = asyncio.create_task(self._pump())
            self._pump_task.add_done_callback(self._pump_finished)
        else:
            self._restart_requested = True

    def _pump_finished(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        task.exception()
        if self._pump_task is task and self._restart_requested:
            self._kick()

    async def recover(self) -> None:
        # Persisted cursors, attempts, budgets, leases and cooldowns remain unchanged.
        if await self._journal.active_scans():
            self._kick()

    async def wait(self, scan_id: str) -> None:
        while task := self._pump_task:
            await asyncio.shield(task)
            if self._pump_task is task:
                return

    async def _pump(self) -> None:
        finishing_ids: tuple[str, ...] = ()
        try:
            deadline = monotonic() + self._pass_seconds
            while True:
                self._restart_requested = False
                await self._collect_with_projection(deadline)
                async with self._lifecycle_lock:
                    # An attachment can land after the final queue check. Drain it
                    # under the same time and page budgets before closing the pass.
                    if self._restart_requested and monotonic() < deadline:
                        continue
                    self._restart_requested = False
                    finishing_ids = await self._journal.active_scans()
                    await self._journal.finish_pass(now=self._clock())
                    for scan_id in finishing_ids:
                        await self._project(scan_id)
                    return
        except DiscoveryCapacityError:
            async with self._lifecycle_lock:
                self._restart_requested = False
                await self._journal.suspend_at_capacity(
                    now=self._clock(), scan_ids=finishing_ids
                )
        except asyncio.CancelledError:
            # No terminal rewrite: startup reclaims expired leases and continues
            # the same pass. Budget consumption already survived the interruption.
            raise
        except Exception:
            logger.exception("Durable discovery worker failed; journal retained")
            # A stopped worker must not leave a live pass and disable Continue.
            # Finish only the pass: work, leases, attempts and cooldowns survive.
            try:
                async with self._lifecycle_lock:
                    self._restart_requested = False
                    ids = await self._journal.active_scans()
                    await self._journal.finish_pass(now=self._clock())
                    for scan_id in ids:
                        try:
                            await self._project(scan_id, interrupted=True)
                        except DiscoveryCapacityError:
                            raise
                        except Exception:
                            # Keep this scan pending for recovery, but close siblings.
                            logger.exception("Failed to finalize scan %s", scan_id)
            except Exception:
                logger.exception("Failed to persist paused discovery state")
            raise

    async def _collect_with_projection(self, deadline: float) -> None:
        collecting = asyncio.create_task(self._collect_pass(deadline))
        projector = asyncio.create_task(self._project_periodically())
        try:
            done, _ = await asyncio.wait(
                (collecting, projector), return_when=asyncio.FIRST_COMPLETED
            )
            if projector in done:
                await projector
            await collecting
        finally:
            collecting.cancel()
            projector.cancel()
            await asyncio.gather(collecting, projector, return_exceptions=True)

    async def _collect_pass(self, deadline: float) -> None:
        # A restart can remove a provider. Preserve its queue for continuation
        # without waiting for work that no worker in this pass can claim.
        available = frozenset(self._by_provider)
        while monotonic() < deadline:
            await self._collect_batch(deadline)
            retry = await self._journal.next_retry(
                now=self._clock(), available_search_providers=available
            )
            if retry is None:
                break
            wait = max(0, (retry - self._clock()).total_seconds())
            if monotonic() + wait >= deadline:
                break
            await asyncio.sleep(min(max(wait, 0.05), 1))

    async def _collect_batch(self, deadline: float) -> None:
        searches_done = asyncio.Event()
        retrievals = [
            asyncio.create_task(
                self._article_worker(searches_done, str(index), deadline)
            )
            for index in range(_PUBLISHER_WORKERS)
        ]
        searches = [
            asyncio.create_task(self._search_worker(provider.source_id, deadline))
            for provider in self._providers
        ]
        search_group = asyncio.gather(*searches)
        search_group.add_done_callback(lambda _: searches_done.set())
        try:
            await asyncio.gather(search_group, *retrievals)
        finally:
            for task in (*searches, *retrievals):
                if not task.done():
                    task.cancel()
            await asyncio.gather(*searches, *retrievals, return_exceptions=True)

    async def _search_worker(self, worker: str, deadline: float) -> None:
        while monotonic() < deadline:
            work = await self._journal.claim(
                "search", "search:" + worker, now=self._clock(), provider=worker
            )
            if work is None:
                retry = await self._journal.next_retry(
                    now=self._clock(), search_provider=worker
                )
                if retry is None:
                    return
                delay = max(0.05, (retry - self._clock()).total_seconds())
                if monotonic() + delay >= deadline:
                    return
                # A provider with an expiring cooldown can resume while a
                # different provider still has an in-flight page.
                await asyncio.sleep(min(delay, 1))
                continue
            try:
                if work.partition is None or work.provider not in self._by_provider:
                    raise CollectionProviderError(
                        "access_refused",
                        "Configured discovery provider is unavailable.",
                    )
                async with (
                    _pass_timeout(deadline),
                    asyncio.timeout(self._search_timeout),
                ):
                    page = await self._by_provider[work.provider].fetch_page(
                        work.partition
                    )
            except DiscoveryCapacityError:
                raise
            except CollectionProviderError as error:
                await self._record_error(work, error)
            except Exception:
                await self._record_error(
                    work,
                    CollectionProviderError(
                        "transport_failed", "News service attempt failed."
                    ),
                )
            else:
                await self._journal.commit_page(work, page, now=self._clock())
            self._dirty.set()

    async def _record_error(
        self, work: ClaimedCollectionWork, error: CollectionProviderError
    ) -> None:
        now = self._clock()
        delay = _retry_delay(error, now)
        if error.outcome in ("policy_deferred", "work_deferred"):
            delay = max(0.1, delay)
        elif error.outcome in ("rate_limited", "transport_failed"):
            minimum = (
                COLLECTION_RATE_LIMIT_MINIMUM_SECONDS
                if error.outcome == "rate_limited"
                else min(300, 30 * 2 ** (work.attempts - work.policy_deferrals - 1))
            )
            delay = max(delay, minimum + random() * 5)
        await self._journal.fail(
            work,
            outcome=error.outcome,
            detail=f"{work.provider}: {error.detail}",
            now=now,
            retry_at=now + timedelta(seconds=delay) if delay else None,
            alternates=plan_alternate_reports(work, self._providers, observed_at=now)
            if work.kind == "retrieve"
            and work.attempts - work.policy_deferrals == 1
            and error.outcome not in ("policy_deferred", "work_deferred")
            else (),
        )

    async def _article_worker(
        self, searches_done: asyncio.Event, worker: str, deadline: float
    ) -> None:
        while monotonic() < deadline:
            work = await self._journal.claim(
                "retrieve", "article:" + worker, now=self._clock()
            )
            if work is None:
                if searches_done.is_set():
                    return
                await asyncio.sleep(0.05)
                continue
            assert work.lead is not None
            try:
                async with (
                    _pass_timeout(deadline),
                    asyncio.timeout(self._article_timeout),
                ):
                    article = await self._reader.retrieve(work.lead)
            except TimeoutError:
                await self._record_error(
                    work,
                    CollectionProviderError(
                        "transport_failed", "Publisher request timed out."
                    ),
                )
            except DiscoveryCapacityError:
                raise
            except Exception as error:
                if isinstance(error, CollectionProviderError) and error.outcome in (
                    "rate_limited",
                    "transport_failed",
                    "policy_deferred",
                    "work_deferred",
                ):
                    await self._record_error(work, error)
                    self._dirty.set()
                    continue
                # A bounded outcome retains the lead and actual provider attribution.
                # Do not retain exception messages that may contain sensitive URLs.
                now = self._clock()
                delay = (
                    _retry_delay(error, now)
                    if isinstance(error, CollectionProviderError)
                    else 0
                )
                await self._journal.fail(
                    work,
                    outcome="article_unavailable",
                    retry_at=now + timedelta(seconds=delay) if delay else None,
                    detail=error.detail
                    if isinstance(error, CollectionProviderError)
                    else f"Publisher article unavailable ({type(error).__name__}).",
                    now=now,
                    alternates=plan_alternate_reports(
                        work,
                        self._providers,
                        observed_at=now,
                        publisher_unavailable=True,
                    ),
                )
            else:
                now = self._clock()
                await self._journal.commit_article(
                    work,
                    article,
                    now=now,
                    alternates=plan_alternate_reports(
                        work, self._providers, observed_at=now, article=article
                    ),
                )
            self._dirty.set()

    async def _project_periodically(self) -> None:
        while True:
            await self._dirty.wait()
            self._dirty.clear()
            for scan_id in await self._journal.active_scans():
                await self._project(scan_id)
            await asyncio.sleep(1)

    async def _project(self, scan_id: str, *, interrupted: bool = False) -> None:
        async with self._projection_lock:
            try:
                snapshot = await self._journal.snapshot(scan_id, now=self._clock())
            except UnreadableDiscoveryRun:
                # Preserve the damaged projection for repair and finish siblings.
                logger.warning("Cannot project unreadable discovery scan %s", scan_id)
                return
            run = snapshot.run
            progress = snapshot.progress
            reports = await assess_article_versions(
                snapshot.articles,
                run.reports,
                run.interval,
                country_names=self._country_names,
            )
            grouped = await asyncio.to_thread(group_reports, reports, run.events)
            events = await asyncio.to_thread(
                supplement_events, grouped, snapshot.supplemental
            )
            status: Literal["running", "completed", "incomplete"] = (
                "running"
                if progress.state in ("collecting", "waiting")
                else "completed"
                if progress.state == "finished"
                else "incomplete"
            )
            notices = progress.notices
            if notice := publication_notice(reports):
                notices = (*notices, notice)
            if interrupted and progress.can_continue:
                notices = (*notices, _COLLECTION_INTERRUPTED)
            if progress.searches_pending or progress.articles_pending:
                notices = (
                    *notices,
                    "Collection has remaining work. Continue collection "
                    "keeps this reporting interval.",
                )
            result = replace(
                run,
                reports=reports,
                events=events,
                collection=progress,
                supplemental=snapshot.supplemental,
                status=status,
                finished_at=None if status == "running" else self._clock(),
                issues=notices,
                successful_operations=progress.pages_acquired,
                failed_operations=progress.searches_refused
                + progress.articles_unavailable,
                truncated=bool(
                    progress.searches_pending
                    or progress.articles_pending
                    or progress.searches_saturated
                ),
            )
            # Once persistence has begun, cancellation cannot roll back a journal
            # adapter's background transaction. Drain it before releasing the
            # projection lock or recording a capacity stop.
            saving = asyncio.create_task(self._journal.save(result))
            try:
                await asyncio.shield(saving)
            except asyncio.CancelledError:
                await saving
                raise

    async def aclose(self) -> None:
        self._closing = True
        self._restart_requested = False
        if self._pump_task and not self._pump_task.done():
            self._pump_task.cancel()
            await asyncio.gather(self._pump_task, return_exceptions=True)
        # Drain any attachment still writing before closing journal resources.
        async with self._lifecycle_lock:
            self._restart_requested = False
