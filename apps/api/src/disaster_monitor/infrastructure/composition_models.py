"""Typed inputs and resources for API composition."""

from __future__ import annotations

from dataclasses import dataclass, field

from disaster_monitor.application.agent.diagnostics import AgentDiagnostics
from disaster_monitor.application.agent.tooling import (
    DisasterToolDependencies,
    build_disaster_tool_registry,
)
from disaster_monitor.application.earthquake_context import EarthquakeContextService
from disaster_monitor.application.evidence.operational_evidence import (
    OperationalEvidenceRecorder,
)
from disaster_monitor.application.evidence.snapshot_persistence import (
    SnapshotPersistenceService,
)
from disaster_monitor.application.exposure.access_context import (
    RouteAccessContextService,
)
from disaster_monitor.application.field_reports.service import FieldReportService
from disaster_monitor.application.ground_imagery.service import GroundImageryService
from disaster_monitor.application.humanitarian.context import HumanitarianContextService
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsService,
)
from disaster_monitor.application.incidents.discovery_scan import DiscoveryScanService
from disaster_monitor.application.investigation.disaster_query_parser import (
    DisasterQueryParser,
)
from disaster_monitor.application.investigation.workflow import (
    DisasterInvestigationWorkflow,
)
from disaster_monitor.application.investigation.worldwide_disaster import (
    WorldwideDisasterReportService,
)
from disaster_monitor.application.operator_workspace.service import (
    OperatorWorkspaceService,
)
from disaster_monitor.application.ports.agent_model import AgentModel
from disaster_monitor.application.ports.conversation_deletion import (
    ConversationDeletionStore,
)
from disaster_monitor.application.ports.conversation_store import ConversationStore
from disaster_monitor.application.ports.event_media import (
    EventMediaDiscovery,
    MediaAssetStore,
)
from disaster_monitor.application.ports.field_reports import FieldMediaStore
from disaster_monitor.application.ports.geography import CountryCatalogUpdateAutomation
from disaster_monitor.application.ports.language_model import LanguageModel
from disaster_monitor.application.ports.memory_store import MemoryStore
from disaster_monitor.application.ports.operational_state import OperationalRepository
from disaster_monitor.application.ports.provider_budget import ProviderBudgetLedger
from disaster_monitor.application.ports.specialist_model import SpecialistModel
from disaster_monitor.application.ports.visual_analysis import VisualAnalyzer
from disaster_monitor.application.satellite_imagery import SatelliteImageryService
from disaster_monitor.application.sources.catalog_projection import SourceCatalogService
from disaster_monitor.application.warnings.service import WeatherAlertsService
from disaster_monitor.infrastructure.app_dependencies import AppLifecycle


@dataclass(frozen=True, slots=True)
class OperationalServices:
    """Explicit operational persistence dependencies for API composition."""

    repository: OperationalRepository
    snapshots: SnapshotPersistenceService
    evidence: OperationalEvidenceRecorder
    provider_budget: ProviderBudgetLedger | None = None


@dataclass(frozen=True, slots=True)
class EventMediaServices:
    discovery: EventMediaDiscovery | None
    store: MediaAssetStore


@dataclass(frozen=True, slots=True)
class AppDependencyOverrides:
    """Typed test and embedding overrides for the application object graph."""

    model: LanguageModel | None = None
    discovery_scans: DiscoveryScanService | None = None
    investigation: InvestigationResources | None = None
    disaster_query_parser: DisasterQueryParser | None = None
    agent_model: AgentModel | None = None
    visual_analyzer: VisualAnalyzer | None = None
    operational_repository: OperationalRepository | None = None
    country_catalog_automation: CountryCatalogUpdateAutomation | None = None
    worldwide_disaster_report: WorldwideDisasterReportService | None = None
    event_media: EventMediaDiscovery | None = None
    media_asset_store: MediaAssetStore | None = None
    active_incidents_service: ActiveIncidentsService | None = None
    conversation_repository: ConversationStore | None = None
    satellite_imagery_service: SatelliteImageryService | None = None
    ground_imagery_service: GroundImageryService | None = None
    source_catalog_service: SourceCatalogService | None = None
    weather_alerts_service: WeatherAlertsService | None = None
    earthquake_context_service: EarthquakeContextService | None = None
    humanitarian_context_service: HumanitarianContextService | None = None
    field_report_service: FieldReportService | None = None
    field_media_store: FieldMediaStore | None = None
    operator_workspace_service: OperatorWorkspaceService | None = None
    specialist_model: SpecialistModel | None = None
    memory_repository: MemoryStore | None = None
    conversation_deletion_store: ConversationDeletionStore | None = None
    agent_diagnostics: AgentDiagnostics | None = None
    route_access_service: RouteAccessContextService | None = None


@dataclass(frozen=True, slots=True)
class InvestigationResources:
    dependencies: DisasterToolDependencies
    lifecycle: AppLifecycle = field(default_factory=AppLifecycle)
    workflow: DisasterInvestigationWorkflow = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "workflow",
            DisasterInvestigationWorkflow(
                build_disaster_tool_registry(self.dependencies)
            ),
        )
