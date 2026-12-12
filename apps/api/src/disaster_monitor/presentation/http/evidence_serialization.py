"""Serialize claim and timeline application records for the HTTP boundary."""

from disaster_monitor.application.evidence.inspection import (
    EvidenceClaimInspection,
    EvidenceClaimVariant,
    EvidenceTimelineEntry,
)
from disaster_monitor.presentation.http.common_response_serialization import (
    _source_response,
    project_response,
)
from disaster_monitor.presentation.http.evidence_schemas import (
    EvidenceClaimResponse,
    EvidenceClaimVariantResponse,
    EvidenceTimelineEntryResponse,
)


def evidence_claim_response(value: EvidenceClaimInspection) -> EvidenceClaimResponse:
    return project_response(
        EvidenceClaimResponse,
        value,
        source=(_source_response(value.source) if value.source is not None else None),
        alternatives=[_claim_variant_response(item) for item in value.alternatives],
        contradictions=[_claim_variant_response(item) for item in value.contradictions],
    )


def evidence_timeline_response(
    value: EvidenceTimelineEntry,
) -> EvidenceTimelineEntryResponse:
    return project_response(
        EvidenceTimelineEntryResponse,
        value,
        source=(_source_response(value.source) if value.source is not None else None),
    )


def _claim_variant_response(
    value: EvidenceClaimVariant,
) -> EvidenceClaimVariantResponse:
    return project_response(
        EvidenceClaimVariantResponse,
        value,
        source=_source_response(value.source),
    )
