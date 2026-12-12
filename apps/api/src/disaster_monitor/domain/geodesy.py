"""Great-circle distance between named WGS84 coordinates."""

from math import asin, cos, radians, sin, sqrt
from typing import Protocol


class GeographicPoint(Protocol):
    @property
    def latitude(self) -> float: ...

    @property
    def longitude(self) -> float: ...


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
