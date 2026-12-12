"""FastAPI routes for the MVP."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from disaster_monitor.application.ports.event_media import MediaAssetStore
from disaster_monitor.application.ports.satellite_imagery import (
    SatelliteImageryInputError,
    SatelliteProductAvailability,
    SatelliteTileRequest,
)
from disaster_monitor.application.satellite_imagery import (
    SatelliteImageryService,
    SatelliteImageryUnavailableError,
    SatelliteImageryUpstreamError,
)
from disaster_monitor.application.sources.catalog_projection import SourceCatalogService
from disaster_monitor.application.warnings.service import WeatherAlertsService
from disaster_monitor.presentation.http.common_response_serialization import (
    project_response,
)
from disaster_monitor.presentation.http.schemas import (
    SatelliteImageryCatalogResponse,
    SatelliteImageryProductResponse,
    SourceCatalogResponse,
    WeatherAlertCoordinateResponse,
    WeatherAlertCoverageResponse,
    WeatherAlertGeometryResponse,
    WeatherAlertResponse,
    WeatherAlertsSnapshotResponse,
    WeatherAlertWarningResponse,
)

router = APIRouter()


def get_satellite_imagery_service(request: Request) -> SatelliteImageryService:
    """Retrieve the validated imagery use case built by the composition root."""
    return cast(
        SatelliteImageryService, request.app.state.dependencies.satellite_imagery
    )


def get_source_catalog_service(request: Request) -> SourceCatalogService:
    return cast(SourceCatalogService, request.app.state.dependencies.source_catalog)


def get_weather_alerts_service(request: Request) -> WeatherAlertsService:
    return cast(WeatherAlertsService, request.app.state.dependencies.weather_alerts)


def get_media_asset_store(request: Request) -> MediaAssetStore:
    return cast(MediaAssetStore, request.app.state.dependencies.media_assets)


@router.get(
    "/satellite-imagery",
    tags=["satellite-imagery"],
)
async def satellite_imagery_catalog(
    service: Annotated[SatelliteImageryService, Depends(get_satellite_imagery_service)],
) -> SatelliteImageryCatalogResponse:
    """Return product capabilities and configuration availability without secrets."""
    return SatelliteImageryCatalogResponse(
        products=[
            SatelliteImageryProductResponse.model_validate(
                product, from_attributes=True
            )
            for product in service.catalog()
        ]
    )


class SatelliteAvailabilityResponse(BaseModel):
    products: tuple[SatelliteProductAvailability, ...]


@router.get(
    "/satellite-imagery/availability",
    tags=["satellite-imagery"],
)
async def satellite_availability(
    service: Annotated[SatelliteImageryService, Depends(get_satellite_imagery_service)],
) -> SatelliteAvailabilityResponse:
    return SatelliteAvailabilityResponse(products=await service.availability())


@router.get(
    "/sources",
    tags=["sources"],
)
async def source_catalog(
    service: Annotated[SourceCatalogService, Depends(get_source_catalog_service)],
) -> SourceCatalogResponse:
    """Return maintained source metadata plus separately labelled runtime state."""
    snapshot = service.read()
    return SourceCatalogResponse.model_validate(snapshot, from_attributes=True)


@router.get(
    "/weather-alerts",
    tags=["weather-alerts"],
)
async def weather_alerts(
    service: Annotated[WeatherAlertsService, Depends(get_weather_alerts_service)],
) -> WeatherAlertsSnapshotResponse:
    """Return bounded authoritative warnings without physical-event conversion."""
    snapshot = await service.execute()
    return WeatherAlertsSnapshotResponse(
        retrieved_at=snapshot.retrieved_at,
        alerts=[
            project_response(
                WeatherAlertResponse,
                alert,
                severity=alert.severity.value,
                urgency=alert.urgency.value,
                certainty=alert.certainty.value,
                geometry=(
                    WeatherAlertGeometryResponse(
                        rings=[
                            [
                                WeatherAlertCoordinateResponse(
                                    latitude=coordinate.latitude,
                                    longitude=coordinate.longitude,
                                )
                                for coordinate in ring
                            ]
                            for ring in alert.geometry.rings
                        ]
                    )
                    if alert.geometry is not None
                    else None
                ),
                lifecycle_state=alert.lifecycle_state.value,
            )
            for alert in snapshot.alerts
        ],
        coverage=WeatherAlertCoverageResponse.model_validate(
            snapshot.coverage, from_attributes=True
        ),
        warnings=[
            WeatherAlertWarningResponse.model_validate(warning, from_attributes=True)
            for warning in snapshot.warnings
        ],
    )


@router.get(
    "/satellite-imagery/tiles/{provider_id}/{source_id}/{z}/{x}/{y}",
    tags=["satellite-imagery"],
)
async def satellite_imagery_tile(
    provider_id: str,
    source_id: str,
    z: int,
    x: int,
    y: int,
    service: Annotated[SatelliteImageryService, Depends(get_satellite_imagery_service)],
    time: Annotated[str | None, Query(min_length=10, max_length=32)] = None,
) -> Response:
    """Fetch one validated protected tile from a fixed configured upstream."""
    try:
        tile = await service.fetch_tile(
            SatelliteTileRequest(provider_id, source_id, z, x, y, time)
        )
    except SatelliteImageryInputError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except SatelliteImageryUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except SatelliteImageryUpstreamError as error:
        status_code = 504 if error.reason_code == "timeout" else 502
        raise HTTPException(status_code=status_code, detail=str(error)) from error
    return Response(
        content=tile.content,
        media_type=tile.media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get(
    "/media/{media_id}",
    name="event_media_asset",
    status_code=status.HTTP_200_OK,
    tags=["assistant"],
)
async def event_media_asset(
    media_id: str,
    store: Annotated[MediaAssetStore, Depends(get_media_asset_store)],
) -> Response:
    """Serve only bounded image bytes already admitted by source-media policy."""
    asset = store.get(media_id)
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Media not found."
        )
    return Response(
        content=asset.content,
        media_type=asset.media_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
