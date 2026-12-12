"""Serialization from application/domain results to HTTP response models."""

from disaster_monitor.application.ports.geography import CountryCatalogUpdateStatus
from disaster_monitor.presentation.http.common_response_serialization import (
    project_response,
)
from disaster_monitor.presentation.http.schemas import (
    CountryCatalogSourceResponse,
    CountryCatalogUpdateResponse,
)


def _country_catalog_response(
    value: CountryCatalogUpdateStatus,
) -> CountryCatalogUpdateResponse:
    return project_response(
        CountryCatalogUpdateResponse,
        value,
        state=value.state.value,
        trigger=value.trigger.value if value.trigger else None,
        sources=[
            CountryCatalogSourceResponse.model_validate(source, from_attributes=True)
            for source in value.sources
        ],
    )
