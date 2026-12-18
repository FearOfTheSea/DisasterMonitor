"""Validate GeoJSON feed envelopes and retain per-feature diagnostics."""

from collections.abc import Callable, Mapping

from disaster_monitor.application.disaster import ProviderIssue
from disaster_monitor.application.ports.provider_failures import ProviderFailureReason

from .errors import DisasterProviderResponseError
from .feed_fields import require_mapping, require_number, trimmed_text


def feature_list(
    document: Mapping[str, object],
    label: str,
    reason: ProviderFailureReason | str = "invalid_schema",
) -> list[object]:
    features = document.get("features")
    if not isinstance(features, list):
        raise DisasterProviderResponseError(
            f"The {label} response had no feature list.", reason_code=reason
        )
    return features


def feature_collection(
    payload: object,
    label: str,
    *,
    reason: ProviderFailureReason | str = "invalid_schema",
    list_label: str | None = None,
) -> list[object]:
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        raise DisasterProviderResponseError(
            f"The {label} response was not a GeoJSON FeatureCollection.",
            reason_code=reason,
        )
    return feature_list(payload, list_label or label, reason)


def point_feature(
    feature: Mapping[str, object],
) -> tuple[Mapping[str, object], list[object]]:
    if trimmed_text(feature.get("type")) != "Feature":
        raise ValueError("feature type is invalid")
    geometry = require_mapping(feature.get("geometry"), "geometry")
    if trimmed_text(geometry.get("type")) != "Point":
        raise ValueError("geometry is not a point")
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list):
        raise ValueError("coordinates are invalid")
    return require_mapping(feature.get("properties"), "properties"), coordinates


def position(value: object, label: str) -> tuple[float, float]:
    """Validate GeoJSON longitude/latitude and return domain latitude/longitude."""
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        raise ValueError(f"{label} is incomplete")
    longitude = require_number(value[0], "longitude")
    latitude = require_number(value[1], "latitude")
    if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        raise ValueError(f"{label} is outside WGS84")
    return latitude, longitude


def parse_features[T](
    features: list[object],
    parse: Callable[[object, int], tuple[T | None, ProviderIssue | None]],
) -> tuple[list[T], list[ProviderIssue]]:
    records: list[T] = []
    issues: list[ProviderIssue] = []
    for index, raw in enumerate(features):
        record, issue = parse(raw, index)
        if record is not None:
            records.append(record)
        if issue is not None:
            issues.append(issue)
    return records, issues


def invalid_event(provider: str, index: int, error: Exception) -> ProviderIssue:
    return ProviderIssue(
        provider,
        f"{provider}: A malformed event record was skipped.",
        reason_code="invalid_record",
        detail=f"feature[{index}]: {error}",
    )


def projection_issue(provider: str, index: int, message: str) -> ProviderIssue:
    return ProviderIssue(
        provider,
        message,
        reason_code="country_projection_unusable",
        detail="country catalog projection unavailable"
        if index < 0
        else f"feature[{index}] has no usable country projection",
    )
