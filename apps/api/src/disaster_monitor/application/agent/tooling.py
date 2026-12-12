"""Composition for bounded disaster-agent tools."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from disaster_monitor.application.agent.tools import (
    AgentTool,
    ToolDescription,
    ToolRegistry,
    execute_plan,
)
from disaster_monitor.application.agent.tools.coordination_tools import (
    ComposeDisasterAnswerTool,
    CoordinationToolDependencies,
    compose_report,
)
from disaster_monitor.application.agent.tools.decision_tools import (
    DecisionToolDependencies,
    DecisionTools,
)
from disaster_monitor.application.agent.tools.evidence_tools import (
    EvidenceToolDependencies,
    ReconcileDisasterEvidenceTool,
)
from disaster_monitor.application.agent.tools.source_tools import (
    FindDisasterEventTool,
    ListSourcesForTaskTool,
    RetrieveSituationEvidenceTool,
    SourceToolDependencies,
)
from disaster_monitor.application.conversations.memory_recall import MemoryRecallService
from disaster_monitor.application.decision.decision_autonomy import (
    DecisionAutonomyController,
)
from disaster_monitor.application.decision.decision_support import (
    DecisionOptionGenerator,
)
from disaster_monitor.application.decision.hypothesis_reasoning import (
    HypothesisGenerator,
)
from disaster_monitor.application.decision.triage_autonomy import TriageAutonomyPolicy
from disaster_monitor.application.evidence.event_resolution import (
    EventPolicyRegistry,
    default_event_policy_registry,
)
from disaster_monitor.application.evidence.evidence_reconciliation import (
    EvidenceReconciler,
)
from disaster_monitor.application.evidence.operational_evidence import (
    OperationalEvidenceRecorder,
)
from disaster_monitor.application.incidents.incident_priority import (
    IncidentPriorityRanker,
)
from disaster_monitor.application.investigation.coordination_handoffs import (
    CoordinationHandoffPlanner,
)
from disaster_monitor.application.investigation.coordination_supervision import (
    CoordinationSupervisor,
)
from disaster_monitor.application.investigation.disaster_report_renderer import (
    DisasterReportRenderer,
)
from disaster_monitor.application.investigation.specialist_executor import (
    SpecialistExecutor,
)
from disaster_monitor.application.ports.disaster_information import (
    DisasterEventProvider,
    SituationReportProvider,
)
from disaster_monitor.application.ports.source_catalog import SourceCatalog
from disaster_monitor.application.sources.provider_registry import ProviderRegistry


@dataclass(frozen=True, slots=True)
class DisasterToolDependencies:
    """Inputs used to assemble the capability-specific investigation tools."""

    provider_registry: ProviderRegistry
    source_catalog: SourceCatalog
    event_provider: DisasterEventProvider
    situation_provider: SituationReportProvider
    event_policies: EventPolicyRegistry = field(
        default_factory=default_event_policy_registry
    )
    evidence_reconciler: EvidenceReconciler = field(default_factory=EvidenceReconciler)
    renderer: DisasterReportRenderer = field(default_factory=DisasterReportRenderer)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    hypothesis_generator: HypothesisGenerator = field(
        default_factory=HypothesisGenerator
    )
    priority_ranker: IncidentPriorityRanker = field(
        default_factory=IncidentPriorityRanker
    )
    triage_policy: TriageAutonomyPolicy = field(default_factory=TriageAutonomyPolicy)
    decision_option_generator: DecisionOptionGenerator = field(
        default_factory=DecisionOptionGenerator
    )
    decision_autonomy: DecisionAutonomyController = field(
        default_factory=DecisionAutonomyController
    )
    handoff_planner: CoordinationHandoffPlanner = field(
        default_factory=CoordinationHandoffPlanner
    )
    coordination_supervisor: CoordinationSupervisor = field(
        default_factory=CoordinationSupervisor
    )
    operational_evidence: OperationalEvidenceRecorder | None = None
    specialist_executor: SpecialistExecutor | None = None
    memory_recall: MemoryRecallService | None = None


def build_disaster_tool_registry(
    dependencies: DisasterToolDependencies,
    additional_tools: Iterable[AgentTool] = (),
) -> ToolRegistry:
    """Compose capability-specific tools from narrow dependency bundles."""
    source = SourceToolDependencies(
        provider_registry=dependencies.provider_registry,
        source_catalog=dependencies.source_catalog,
        event_provider=dependencies.event_provider,
        situation_provider=dependencies.situation_provider,
        event_policies=dependencies.event_policies,
        clock=dependencies.clock,
    )
    decision = DecisionTools(
        DecisionToolDependencies(
            option_generator=dependencies.decision_option_generator,
            autonomy=dependencies.decision_autonomy,
            handoff_planner=dependencies.handoff_planner,
        )
    )
    evidence = EvidenceToolDependencies(
        evidence_reconciler=dependencies.evidence_reconciler,
        hypothesis_generator=dependencies.hypothesis_generator,
        priority_ranker=dependencies.priority_ranker,
        triage_policy=dependencies.triage_policy,
        decision_tools=decision,
        clock=dependencies.clock,
        operational_evidence=dependencies.operational_evidence,
        memory_recall=dependencies.memory_recall,
    )
    coordination = CoordinationToolDependencies(
        renderer=dependencies.renderer,
        coordination_supervisor=dependencies.coordination_supervisor,
        clock=dependencies.clock,
        specialist_executor=dependencies.specialist_executor,
    )
    return ToolRegistry(
        (
            ListSourcesForTaskTool(source),
            FindDisasterEventTool(source),
            RetrieveSituationEvidenceTool(source),
            ReconcileDisasterEvidenceTool(evidence),
            ComposeDisasterAnswerTool(coordination),
            *tuple(additional_tools),
        )
    )


__all__ = [
    "AgentTool",
    "ComposeDisasterAnswerTool",
    "DisasterToolDependencies",
    "FindDisasterEventTool",
    "ListSourcesForTaskTool",
    "ReconcileDisasterEvidenceTool",
    "RetrieveSituationEvidenceTool",
    "ToolDescription",
    "ToolRegistry",
    "build_disaster_tool_registry",
    "compose_report",
    "execute_plan",
]
