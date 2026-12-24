"""Typed, user-inspectable models for bounded disaster investigations."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Self

from disaster_monitor.application.agent.trace import ExecutionTrace, TraceEventKind
from disaster_monitor.application.disaster import (
    DisasterQuery,
    DisasterReport,
    EvidencePacket,
    GeographicScope,
    ProviderBatch,
    WorldwideDisasterQuery,
)
from disaster_monitor.domain.coordination import (
    CollaborativeInvestigation,
    CoordinationSupervision,
    HandoffArtifactType,
    SpecialistHandoff,
)
from disaster_monitor.domain.decision import (
    DecisionExecutionOutcome,
    DecisionSupportArtifact,
)
from disaster_monitor.domain.disaster import (
    Country,
    Disaster,
    DisasterEvent,
    EvidenceWorldState,
    HypothesisArtifact,
    IncidentPriorityAssessment,
    InternalTriageDecision,
    PhysicalEventIdentity,
    SituationReport,
)
from disaster_monitor.domain.memory import MemoryContextArtifact
from disaster_monitor.domain.multimodal import (
    AssetEventAssociation,
    CommonOperationalPicture,
    MultimodalAsset,
    MultimodalEvidenceState,
    VisualObservation,
)

if TYPE_CHECKING:
    from disaster_monitor.application.agent.investigation_cases import (
        InvestigationCaseArtifact,
        InvestigationCaseReport,
    )


class TaskKind(StrEnum):
    NON_DISASTER = "non_disaster"
    GENERAL_KNOWLEDGE = "general_knowledge"
    INVESTIGATION = "investigation"


class InformationNeed(StrEnum):
    EVENT_OVERVIEW = "event_overview"
    FATALITIES = "fatalities"
    INJURIES = "injuries"
    MISSING_PERSONS = "missing_persons"
    EVACUATIONS = "evacuations"
    PHYSICAL_DAMAGE = "physical_damage"
    INFRASTRUCTURE_DISRUPTION = "infrastructure_disruption"
    WARNINGS = "warnings"
    EMERGENCY_RESPONSE = "emergency_response"
    GENERAL_INFORMATION = "general_information"
    IMAGES = "images"
    MAP_VISUALIZATION = "map_visualization"
    TIMELINE = "timeline"
    DECISION_SUPPORT = "decision_support"


class OutputModality(StrEnum):
    TEXT = "text"
    FOCUSED_FACT = "focused_fact"
    TABLE = "table"
    IMAGES = "images"
    MAP = "map"
    TIMELINE = "timeline"


class ValidationStatus(StrEnum):
    VALID = "valid"
    CLARIFICATION_REQUIRED = "clarification_required"
    CATALOG_LIMITATION = "catalog_limitation"
    COVERAGE_UNAVAILABLE = "coverage_unavailable"


class PlanStatus(StrEnum):
    READY = "ready"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class AgentStatus(StrEnum):
    DELEGATED = "delegated"
    CLARIFICATION_REQUIRED = "clarification_required"
    COVERAGE_UNAVAILABLE = "coverage_unavailable"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class EvidenceSufficiencyState(StrEnum):
    """Stable outcomes of the application evidence gate."""

    SUFFICIENT = "sufficient"
    FOLLOWUP_AVAILABLE = "followup_available"
    TERMINAL_GAP = "terminal_gap"


class EvidenceGapCode(StrEnum):
    """Bounded, provider-neutral explanations for an evidence gap."""

    EVENT_NOT_ESTABLISHED = "event_not_established"
    RETRYABLE_EVENT_DISCOVERY = "retryable_event_discovery"
    SITUATION_EVIDENCE_MISSING = "situation_evidence_missing"
    RETRYABLE_SITUATION_EVIDENCE = "retryable_situation_evidence"
    NON_RETRYABLE_PROVIDER_ISSUE = "non_retryable_provider_issue"
    UNSUPPORTED_INFORMATION_ROLE = "unsupported_information_role"
    MISSING_PROVIDER_CONFIGURATION = "missing_provider_configuration"
    ORDINARY_CAPABILITY_GAP = "ordinary_capability_gap"
    PARTIAL_EVIDENCE = "partial_evidence"


class FollowUpOptionId(StrEnum):
    """The only follow-up actions production policy can authorize."""

    RETRY_EVENT_DISCOVERY = "retry_event_discovery"
    RETRY_SITUATION_EVIDENCE = "retry_situation_evidence"


@dataclass(frozen=True, slots=True)
class FollowUpOption:
    """A bounded option exposed to the review model."""

    option_id: str
    description: str


@dataclass(frozen=True, slots=True)
class EvidenceSufficiencyAssessment:
    """A model-independent assessment of the currently admitted workspace."""

    state: EvidenceSufficiencyState
    gap_codes: tuple[EvidenceGapCode, ...] = ()
    follow_up_options: tuple[FollowUpOption, ...] = ()

    @property
    def status(self) -> EvidenceSufficiencyState:
        """Compatibility spelling for callers that call the state a status."""
        return self.state

    @property
    def gaps(self) -> tuple[EvidenceGapCode, ...]:
        return self.gap_codes

    @property
    def option_ids(self) -> tuple[str, ...]:
        return tuple(option.option_id for option in self.follow_up_options)


class ReviewDecision(StrEnum):
    FINISH = "finish"
    REPLAN = "replan"
    CLARIFY = "clarify"


class SourceInformationRole(StrEnum):
    EVENT_DISCOVERY = "event_discovery"
    SCIENTIFIC_EVENT_VERIFICATION = "scientific_event_verification"
    OFFICIAL_WARNING = "official_warning"
    CASUALTY_REPORTING = "casualty_reporting"
    PHYSICAL_DAMAGE = "physical_damage"
    INFRASTRUCTURE_STATUS = "infrastructure_status"
    EMERGENCY_RESPONSE = "emergency_response"
    HUMANITARIAN_REPORTING = "humanitarian_situation_reporting"
    SATELLITE_OBSERVATION = "satellite_observation"
    ANALYTICAL_MODEL = "analytical_model"
    IMAGERY = "imagery"
    MAP_LAYERS = "map_layers"


@dataclass(frozen=True, slots=True)
class DisasterTaskDraft:
    disaster_related: bool
    current_or_event_specific: bool
    disaster_mentions: tuple[str, ...] = ()
    place_mentions: tuple[str, ...] = ()
    time_expression: str | None = None
    information_needs: tuple[str, ...] = ()
    output_modalities: tuple[str, ...] = ()
    event_discriminators: tuple[str, ...] = ()
    ambiguities: tuple[str, ...] = ()
    clarification_question: str | None = None
    task_kind: TaskKind | None = None
    disaster: Disaster | None = None
    country_code: str | None = None
    country_name: str | None = None
    geographic_scope: GeographicScope | None = None
    date_from: str | None = None
    date_to: str | None = None
    requested_response_language: str | None = None
    response_language_explicit: bool = False
    worldwide_selection: str | None = None
    operator_action_ids: tuple[str, ...] = ()
    canonical: bool = False

    def __post_init__(self) -> None:
        if (
            self.task_kind is not None
            or self.disaster is not None
            or self.country_code is not None
            or self.country_name is not None
            or self.geographic_scope is not None
            or self.date_from is not None
            or self.date_to is not None
            or self.requested_response_language is not None
            or self.operator_action_ids
        ):
            object.__setattr__(self, "canonical", True)


@dataclass(frozen=True, slots=True)
class InvestigationTarget:
    """One application-owned branch of a bounded multi-hazard investigation."""

    target_id: str
    disaster: Disaster
    country: Country
    query: DisasterQuery
    information_needs: tuple[InformationNeed, ...]
    output_modalities: tuple[OutputModality, ...]

    def __post_init__(self) -> None:
        if not self.target_id.strip():
            raise ValueError("Investigation targets require stable IDs.")
        if self.query.disaster is not self.disaster:
            raise ValueError("Investigation target query disaster must match target.")
        if self.query.country.alpha3_code != self.country.alpha3_code:
            raise ValueError("Investigation target query country must match target.")
        if not self.information_needs or not self.output_modalities:
            raise ValueError(
                "Investigation targets require needs and output modalities."
            )


@dataclass(frozen=True, slots=True)
class ValidatedDisasterTask:
    question: str
    kind: TaskKind
    requires_evidence: bool
    disaster: Disaster | None = None
    country: Country | None = None
    countries: tuple[Country, ...] = ()
    geographic_scope: GeographicScope = GeographicScope.COUNTRY
    unresolved_place: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    event_discriminators: tuple[str, ...] = ()
    information_needs: tuple[InformationNeed, ...] = ()
    output_modalities: tuple[OutputModality, ...] = (OutputModality.TEXT,)
    validation_status: ValidationStatus = ValidationStatus.VALID
    detail: str | None = None
    query: DisasterQuery | None = None
    worldwide_query: WorldwideDisasterQuery | None = None
    response_language: str | None = None
    response_language_explicit: bool = False
    operator_action_ids: tuple[str, ...] = ()
    investigation_targets: tuple[InvestigationTarget, ...] = ()

    def __post_init__(self) -> None:
        if not self.investigation_targets:
            return
        if not 2 <= len(self.investigation_targets) <= 4:
            raise ValueError("Investigations require between two and four targets.")
        if self.disaster is not None or self.query is not None:
            raise ValueError("Multi-hazard parent tasks cannot select one disaster.")
        if self.geographic_scope is not GeographicScope.COUNTRY:
            raise ValueError("Multi-hazard targets require country scope.")
        if len({item.target_id for item in self.investigation_targets}) != len(
            self.investigation_targets
        ):
            raise ValueError("Investigation target IDs must be distinct.")
        target_countries = tuple(
            dict.fromkeys(
                item.country.alpha3_code for item in self.investigation_targets
            )
        )
        declared_countries = self.countries or (
            () if self.country is None else (self.country,)
        )
        if tuple(item.alpha3_code for item in declared_countries) != target_countries:
            raise ValueError("Investigation countries must match target countries.")
        if self.country is not None and len(declared_countries) != 1:
            raise ValueError(
                "The singular country projection is only valid for one country."
            )
        if len({item.query.time_intent for item in self.investigation_targets}) != 1:
            raise ValueError("Investigation targets must share one time intent.")


@dataclass(frozen=True, slots=True)
class PlanStep:
    step_id: str
    tool_name: str
    arguments: tuple[tuple[str, str], ...]
    purpose: str
    dependencies: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InvestigationPlan:
    plan_id: str
    objective: str
    steps: tuple[PlanStep, ...]
    maximum_steps: int = 8
    status: PlanStatus = PlanStatus.READY
    capability_gaps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InvestigationAction:
    step_id: str
    description: str
    status: str = "completed"


@dataclass(frozen=True, slots=True)
class SourceSelectionSummary:
    configured_source_ids: tuple[str, ...] = ()
    unconfigured_source_ids: tuple[str, ...] = ()
    known_not_executable_source_ids: tuple[str, ...] = ()
    supplementary_source_ids: tuple[str, ...] = ()
    unsupported_roles: tuple[str, ...] = ()
    coverage_gaps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SpecialistProjectionItem:
    """One bounded canonical value exposed read-only to a specialist model."""

    key: str
    value: str
    evidence_ids: tuple[str, ...]
    source_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SpecialistArtifactProjection:
    """Compact typed projection with no provider or mutation capability."""

    artifact_id: str
    artifact_type: HandoffArtifactType
    state_version: str
    physical_event_id: str
    items: tuple[SpecialistProjectionItem, ...]
    admitted_evidence_ids: tuple[str, ...]
    admitted_source_ids: tuple[str, ...]


@dataclass(slots=True)
class EvidenceWorkspace:
    source_selection: SourceSelectionSummary | None = None
    event_batch: ProviderBatch[DisasterEvent] | None = None
    physical_events: tuple[PhysicalEventIdentity, ...] = ()
    selected_physical_event: PhysicalEventIdentity | None = None
    selected_event: DisasterEvent | None = None
    alternatives: tuple[DisasterEvent, ...] = ()
    place_candidates: tuple[DisasterEvent, ...] = ()
    situation_batch: ProviderBatch[SituationReport] | None = None
    evidence_state: EvidenceWorldState | None = None
    hypotheses: tuple[HypothesisArtifact, ...] = ()
    incident_priority: IncidentPriorityAssessment | None = None
    triage_decision: InternalTriageDecision | None = None
    decision_support: DecisionSupportArtifact | None = None
    decision_outcome: DecisionExecutionOutcome | None = None
    specialist_handoffs: tuple[SpecialistHandoff, ...] = ()
    collaborative_investigation: CollaborativeInvestigation | None = None
    coordination_supervision: CoordinationSupervision | None = None
    evidence_packet: EvidencePacket | None = None
    report: DisasterReport | None = None
    multimodal_assets: tuple[MultimodalAsset, ...] = ()
    multimodal_associations: tuple[AssetEventAssociation, ...] = ()
    visual_observations: tuple[VisualObservation, ...] = ()
    multimodal_state: MultimodalEvidenceState | None = None
    common_operational_picture: CommonOperationalPicture | None = None
    memory_context: MemoryContextArtifact | None = None
    investigation_case: "InvestigationCaseArtifact | None" = None
    investigation_case_report: "InvestigationCaseReport | None" = None
    source_ids: list[str] = field(default_factory=list)


@dataclass(slots=True)
class AgentExecutionState:
    task: ValidatedDisasterTask
    plan: InvestigationPlan
    conversation_id: str | None = None
    workspace: EvidenceWorkspace = field(default_factory=EvidenceWorkspace)
    completed_steps: list[str] = field(default_factory=list)
    pending_steps: list[str] = field(default_factory=list)
    tool_call_count: int = 0
    model_call_count: int = 0
    specialist_model_call_count: int = 0
    visual_model_call_count: int = 0
    replan_count: int = 0
    warnings: list[str] = field(default_factory=list)
    capability_gaps: list[str] = field(default_factory=list)
    actions: list[InvestigationAction] = field(default_factory=list)
    final_status: AgentStatus = AgentStatus.FAILED
    termination_reason: str = "not_started"
    specialist_fallback_reason: str | None = None
    specialist_provenance_validation_failures: int = 0
    specialist_latency_ms: float = 0.0
    allow_model_backed_specialists: bool = True
    sufficiency_assessment: EvidenceSufficiencyAssessment | None = None
    followup_plan: InvestigationPlan | None = None
    trace: ExecutionTrace = field(default_factory=ExecutionTrace)

    agent_model_unavailable: bool = False

    def finish(self, status: AgentStatus, reason: str) -> Self:
        """Publish one terminal outcome to both the caller and decision trace."""
        self.final_status = status
        self.termination_reason = reason
        self.trace.record(TraceEventKind.TERMINATION, reason=reason)
        return self


@dataclass(frozen=True, slots=True)
class AgentReview:
    decision: ReviewDecision
    detail: str = ""
    selected_follow_up_option_id: str | None = None

    @property
    def follow_up_option_id(self) -> str | None:
        """Short compatibility spelling for the selected bounded option."""
        return self.selected_follow_up_option_id


@dataclass(frozen=True, slots=True)
class SourceDescriptor:
    source_id: str
    organization_name: str
    display_name: str
    jurisdiction: str
    authority_level: str
    information_roles: tuple[SourceInformationRole, ...]
    supported_disasters: tuple[Disaster, ...]
    country_codes: tuple[str, ...] | None
    supported_languages: tuple[str, ...]
    endpoint_kind: str
    requires_configuration: bool
    configured: bool
    expected_freshness: str
    attribution_guidance: str
    limitations: tuple[str, ...]
    registered_tool_names: tuple[str, ...]
    provider_registration_name: str
    implementation_status: str
    geographic_scopes: tuple[GeographicScope, ...]
    allowed_hosts: tuple[str, ...] = ()
    documentation_path: str | None = None
    rights_id: str | None = None
    access_model: str | None = None
    license_name: str | None = None
    rights_reviewed_at: str | None = None
