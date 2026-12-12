"""FastAPI routes for the MVP."""

from datetime import UTC, datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request, Response

from disaster_monitor.application.dto import ModelReadiness
from disaster_monitor.application.ingestion.provider_freshness import (
    ProviderFreshnessService,
)
from disaster_monitor.application.ingestion.queries import (
    MonitoringReadinessQuery,
    QueueStatusQuery,
)
from disaster_monitor.application.ports.geography import (
    CountryCatalogUpdateAutomation,
    CountryCatalogUpdateTrigger,
)
from disaster_monitor.application.ports.language_model import LanguageModel
from disaster_monitor.application.ports.provider_budget import ProviderBudgetLedger
from disaster_monitor.presentation.http.metrics import OperationalMetrics
from disaster_monitor.presentation.http.response_serialization import (
    _country_catalog_response,
)
from disaster_monitor.presentation.http.schemas import (
    CountryCatalogUpdateResponse,
    HealthResponse,
    MonitoringReadinessResponse,
    ProviderBudgetResponse,
    ProviderFreshnessResponse,
    ReadinessResponse,
)

router = APIRouter()


def get_language_model(request: Request) -> LanguageModel:
    """Retrieve the provider-neutral model port built by the composition root."""
    return cast(LanguageModel, request.app.state.dependencies.language_model)


def get_queue_status_query(request: Request) -> QueueStatusQuery:
    """Retrieve the operational store built by the composition root."""
    return cast(QueueStatusQuery, request.app.state.dependencies.queue_status)


def get_monitoring_readiness_query(request: Request) -> MonitoringReadinessQuery:
    return cast(
        MonitoringReadinessQuery, request.app.state.dependencies.monitoring_readiness
    )


def get_operational_metrics() -> OperationalMetrics:
    """Require the HTTP bootstrap to provide its presentation metrics adapter."""
    raise RuntimeError("Operational metrics were not configured.")


def get_provider_freshness(request: Request) -> ProviderFreshnessService:
    return cast(
        ProviderFreshnessService, request.app.state.dependencies.provider_freshness
    )


def get_provider_budget(request: Request) -> ProviderBudgetLedger:
    ledger = request.app.state.dependencies.provider_budget
    if ledger is None:
        raise RuntimeError("Provider budget accounting was not configured.")
    return cast(ProviderBudgetLedger, ledger)


def get_country_catalog_automation(request: Request) -> CountryCatalogUpdateAutomation:
    """Retrieve autonomous catalog updates from the composition root."""
    return cast(
        CountryCatalogUpdateAutomation,
        request.app.state.dependencies.country_catalog_automation,
    )


@router.get("/health", tags=["system"])
async def health() -> HealthResponse:
    """Return API liveness without contacting the model provider."""
    return HealthResponse(status="ok", service="disaster-monitor-api", version="0.1.0")


@router.get("/ready", tags=["system"])
async def readiness(
    language_model: Annotated[LanguageModel, Depends(get_language_model)],
) -> ReadinessResponse:
    """Check the configured model provider without running inference."""
    result: ModelReadiness = await language_model.check_readiness()
    return ReadinessResponse(
        status="ready"
        if result.provider_available and result.model_available
        else "unavailable",
        provider_available=result.provider_available,
        model_available=result.model_available,
        model=result.model,
    )


@router.get(
    "/operations/monitoring",
    tags=["operations"],
)
async def monitoring_readiness(
    query: Annotated[MonitoringReadinessQuery, Depends(get_monitoring_readiness_query)],
) -> MonitoringReadinessResponse:
    """Report durable monitoring posture without conflating it with model readiness."""
    result = await query.execute()
    return MonitoringReadinessResponse.model_validate(result, from_attributes=True)


@router.get(
    "/operations/providers",
    tags=["operations"],
)
async def provider_freshness(
    service: Annotated[ProviderFreshnessService, Depends(get_provider_freshness)],
) -> list[ProviderFreshnessResponse]:
    """Expose upstream freshness and failures without hiding unavailable sources."""
    values = await service.list()
    return [
        ProviderFreshnessResponse.model_validate(item, from_attributes=True)
        for item in values
    ]


@router.get(
    "/operations/provider-budgets",
    tags=["operations"],
)
async def provider_budgets(request: Request) -> list[ProviderBudgetResponse]:
    """Expose reserved/settled provider request units without credentials."""
    ledger = get_provider_budget(request)
    values = await ledger.status(now=datetime.now(UTC))
    return [
        ProviderBudgetResponse.model_validate(value, from_attributes=True)
        for value in values
    ]


@router.get(
    "/operations/country-catalog",
    tags=["operations"],
)
async def country_catalog_status(
    automation: Annotated[
        CountryCatalogUpdateAutomation, Depends(get_country_catalog_automation)
    ],
) -> CountryCatalogUpdateResponse:
    """Expose active provenance and the next autonomous monthly attempt."""
    return _country_catalog_response(automation.status())


@router.post(
    "/operations/country-catalog/update",
    tags=["operations"],
)
async def update_country_catalog(
    automation: Annotated[
        CountryCatalogUpdateAutomation, Depends(get_country_catalog_automation)
    ],
) -> CountryCatalogUpdateResponse:
    """Run the same fail-closed path used by monthly automation immediately."""
    result = await automation.request_update(CountryCatalogUpdateTrigger.MANUAL)
    return _country_catalog_response(result)


@router.get("/metrics", tags=["operations"])
async def metrics(
    repository: Annotated[QueueStatusQuery, Depends(get_queue_status_query)],
    operational_metrics: Annotated[
        OperationalMetrics, Depends(get_operational_metrics)
    ],
) -> Response:
    """Expose API and durable queue metrics for an owner-selected scraper."""
    operational_metrics.update_jobs(await repository.execute())
    content, content_type = operational_metrics.render()
    return Response(content=content, media_type=content_type)
