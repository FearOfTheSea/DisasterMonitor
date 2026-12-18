"""Validation and distance calculations for named WGS84 coordinates."""

from math import asin, cos, radians, sin, sqrt
from typing import Protocol


class GeographicPoint(Protocol):
    @property
    def latitude(self) -> float: ...

    @property
    def longitude(self) -> float: ...


def validate_wgs84(*, latitude: float, longitude: float) -> None:
    """Check numeric axes before coercion can turn a boolean into a coordinate."""
    if any(
        isinstance(axis, bool) or not isinstance(axis, (int, float))
        for axis in (latitude, longitude)
    ):
        raise ValueError("WGS84 coordinates must be numeric.")
    if not -90 <= latitude <= 90:
        raise ValueError("WGS84 latitude must be between -90 and 90.")
    if not -180 <= longitude <= 180:
        raise ValueError("WGS84 longitude must be between -180 and 180.")


def geojson_pair(value: object) -> tuple[float, float]:
    """Parse a two-dimensional position in GeoJSON longitude, latitude order."""
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("GeoJSON coordinates require one longitude and latitude pair.")
    longitude, latitude = value
    validate_wgs84(latitude=latitude, longitude=longitude)
    return float(longitude), float(latitude)


def great_circle_km(
    first: GeographicPoint, second: GeographicPoint, *, clamp: bool = False
) -> float:
    """Use the haversine formula, optionally bounding antipodal rounding errors."""
    latitude_delta = radians(second.latitude - first.latitude)
    longitude_delta = radians(second.longitude - first.longitude)
    value = (
        sin(latitude_delta / 2) ** 2
        + cos(radians(first.latitude))
        * cos(radians(second.latitude))
        * sin(longitude_delta / 2) ** 2
    )
    chord = sqrt(value)
    return 2 * 6_371.0088 * asin(min(1.0, chord) if clamp else chord)
