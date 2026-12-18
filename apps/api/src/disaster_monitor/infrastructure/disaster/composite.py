"""Bounded composites that isolate failures from individual sources."""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import replace
from datetime import datetime
from typing import Protocol

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ProviderBatch,
    ProviderIssue,
)
from disaster_monitor.application.ports.disaster_information import (
    DisasterEventProvider,
    SituationReportProvider,
)
from disaster_monitor.application.ports.provider_failures import ProviderFailureReason
from disaster_monitor.application.ports.provider_registry import (
    ProviderRegistration,
    ProviderRegistryPort,
    ProviderRole,
)
from disaster_monitor.application.ports.source_evidence import (
    EventEvidenceValidator,
    SituationEvidenceValidator,
    SourceEvidencePolicyError,
)
from disaster_monitor.domain.disaster import DisasterEvent, SituationReport
from disaster_monitor.infrastructure.disaster.errors import DisasterProviderError

_SAFE_MESSAGES = {
    "timeout": "The provider request timed out.",
    "network_error": "The provider network request failed.",
    "http_client_error": "The provider rejected the request.",
    "http_server_error": "The provider returned a server error.",
    "rate_limited": "The provider rate-limited the request.",
    "endpoint_missing": "The provider endpoint was not found.",
    "configuration_rejected": "The provider configuration was rejected.",
    "response_too_large": "The provider response exceeded the configured size limit.",
    "unexpected_content_type": "The provider returned an unexpected content type.",
    "malformed_json": "The provider returned malformed JSON.",
    "invalid_payload": "The provider returned an unsupported payload.",
    "empty_result": "The provider returned no matching records.",
    "source_policy_violation": "The provider record violated source policy.",
    "invalid_schema": "The provider returned an unsupported schema.",
    "pagination_limit_reached": "The provider scan reached its pagination limit.",
}


def _issue(provider: str, error: DisasterProviderError) -> ProviderIssue:
    failure = error.failure
    message = (
        "The provider denied access to this endpoint."
        if failure.http_status == 403
        else _SAFE_MESSAGES.get(failure.reason_code, _SAFE_MESSAGES["invalid_payload"])
    )
    return error.as_issue(
        provider=provider,
        message=f"{provider}: {message}",
    )


def _policy_issue(provider: str, error: SourceEvidencePolicyError) -> ProviderIssue:
    return ProviderIssue(
        provider=provider,
        message=f"{provider}: {_SAFE_MESSAGES['source_policy_violation']}",
        reason_code=ProviderFailureReason.SOURCE_POLICY_VIOLATION,
        detail=str(error),
    )


def _safe_batch_issues(
    provider: str, value: tuple[object, ...]
) -> tuple[ProviderIssue, ...]:
    issues = tuple(item for item in value if isinstance(item, ProviderIssue))
    if len(issues) == len(value):
        return issues
    return (
        *issues,
        ProviderIssue(
            provider,
            f"{provider}: {_SAFE_MESSAGES['invalid_payload']}",
            reason_code="invalid_payload",
        ),
    )


class _EvidenceValidator[Record](Protocol):
    def __call__(
        self,
        record: object,
        query: DisasterQuery,
        *,
        source_id: str,
        allowed_hosts: frozenset[str],
    ) -> Record: ...


class _Composite[Provider, Record]:
    """Collect accepted records and diagnostics from ordered provider ports."""

    def __init__(
        self,
        providers: Iterable[Provider] | ProviderRegistryPort,
        *,
        label: str,
        role: ProviderRole,
        port: Callable[[ProviderRegistration], Provider | None],
        record_type: type[Record],
        validate: _EvidenceValidator[Record] | None,
    ) -> None:
        if isinstance(providers, ProviderRegistryPort):
            if validate is None:
                raise ValueError(
                    f"Registry-backed {label} providers require validation."
                )
            self._registry: ProviderRegistryPort | None = providers
            self._providers: tuple[Provider, ...] = ()
        else:
            self._registry = None
            self._providers = tuple(providers)
        self._label = label
        self._role = role
        self._port = port
        self._record_type = record_type
        self._validate = validate
        self.last_diagnostics: tuple[ProviderIssue, ...] = ()
        self.last_record_counts: dict[str, int] = {}

    @property
    def providers(self) -> tuple[Provider, ...]:
        if self._registry is None:
            return self._providers
        return tuple(
            provider
            for registration in self._registry.registrations
            if self._role in registration.capabilities.roles
            and (provider := self._port(registration)) is not None
        )

    def _selected(
        self, query: DisasterQuery, event: DisasterEvent | None
    ) -> tuple[tuple[ProviderRegistration | None, Provider], ...]:
        if self._registry is None:
            return tuple((None, provider) for provider in self._providers)
        selection = (
            self._registry.select(query, self._role)
            if event is None
            else self._registry.select(query, self._role, event=event)
        )
        return tuple(
            (registration, provider)
            for registration in selection.registrations
            if (provider := self._port(registration)) is not None
        )

    def _validate_record(
        self, record: Record, query: DisasterQuery, registration: ProviderRegistration
    ) -> Record:
        assert self._validate is not None
        return self._validate(
            record,
            query,
            source_id=registration.source_id or "",
            allowed_hosts=registration.allowed_hosts,
        )

    async def _collect(
        self,
        query: DisasterQuery,
        read: Callable[[Provider], Awaitable[ProviderBatch[Record] | Iterable[Record]]],
        *,
        event: DisasterEvent | None = None,
    ) -> ProviderBatch[Record]:
        records: list[Record] = []
        issues: list[ProviderIssue] = []
        scan_complete = True
        records_seen = 0 if self._role == ProviderRole.EVENT_DISCOVERY else None
        self.last_record_counts = {}
        for registration, provider in self._selected(query, event):
            name = (
                registration.name
                if registration is not None
                else provider.__class__.__name__
            )
            try:
                result = await read(provider)
                batch = (
                    result
                    if isinstance(result, ProviderBatch)
                    else ProviderBatch(tuple(result))
                )
                accepted: list[Record] = []
                for record in batch.records:
                    if registration is None:
                        if not isinstance(record, self._record_type):
                            raise SourceEvidencePolicyError(
                                f"The {self._label} provider returned a wrong "
                                "record type."
                            )
                        accepted.append(record)
                    else:
                        try:
                            accepted.append(
                                self._validate_record(record, query, registration)
                            )
                        except SourceEvidencePolicyError as error:
                            issues.append(_policy_issue(name, error))
                records.extend(accepted)
                issues.extend(_safe_batch_issues(name, tuple(batch.issues)))
                if records_seen is not None:
                    scan_complete = scan_complete and batch.scan_complete
                    records_seen += (
                        batch.records_seen
                        if batch.records_seen is not None
                        else len(batch.records)
                    )
                self.last_record_counts[name] = len(accepted)
            except Exception as error:
                if self._role == ProviderRole.EVENT_DISCOVERY:
                    scan_complete = False
                if isinstance(error, DisasterProviderError):
                    issues.append(_issue(name, error))
                elif isinstance(error, SourceEvidencePolicyError):
                    issues.append(_policy_issue(name, error))
                else:
                    issues.append(
                        ProviderIssue(
                            name,
                            f"{name}: The provider returned an unsupported payload.",
                            reason_code="invalid_payload",
                        )
                    )
                self.last_record_counts[name] = 0
        self.last_diagnostics = tuple(issues)
        return ProviderBatch(
            records=tuple(records),
            issues=self.last_diagnostics,
            scan_complete=scan_complete,
            records_seen=records_seen,
        )

    async def aclose(self) -> None:
        for provider in self.providers:
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()


class CompositeDisasterEventProvider(_Composite[DisasterEventProvider, DisasterEvent]):
    """Query a small ordered list of event sources and retain partial success."""

    def __init__(
        self,
        providers: Iterable[DisasterEventProvider] | ProviderRegistryPort,
        *,
        validate: EventEvidenceValidator | None = None,
    ) -> None:
        super().__init__(
            providers,
            label="event",
            role=ProviderRole.EVENT_DISCOVERY,
            port=lambda registration: registration.event_provider,
            record_type=DisasterEvent,
            validate=validate,
        )

    async def find_recent_events(
        self, query: DisasterQuery, *, now: datetime
    ) -> ProviderBatch[DisasterEvent]:
        return await self._collect(
            query,
            lambda provider: provider.find_recent_events(query, now=now),
        )

    def _validate_record(
        self,
        record: DisasterEvent,
        query: DisasterQuery,
        registration: ProviderRegistration,
    ) -> DisasterEvent:
        accepted = super()._validate_record(record, query, registration)
        return replace(accepted, provider_tier=registration.tier)


class CompositeSituationReportProvider(
    _Composite[SituationReportProvider, SituationReport]
):
    """Query official and supplementary situation sources with bounded fan-out."""

    def __init__(
        self,
        providers: Iterable[SituationReportProvider] | ProviderRegistryPort,
        *,
        validate: SituationEvidenceValidator | None = None,
    ) -> None:
        super().__init__(
            providers,
            label="situation",
            role=ProviderRole.SITUATION_EVIDENCE,
            port=lambda registration: registration.situation_provider,
            record_type=SituationReport,
            validate=validate,
        )

    async def get_situation_reports(
        self, event: DisasterEvent, query: DisasterQuery, *, now: datetime
    ) -> ProviderBatch[SituationReport]:
        return await self._collect(
            query,
            lambda provider: provider.get_situation_reports(event, query, now=now),
            event=event,
        )
