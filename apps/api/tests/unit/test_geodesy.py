"""All map sources must agree on what represents a WGS84 position."""

import pytest

from disaster_monitor.domain.events import EventCoordinate
from disaster_monitor.domain.field_reports import FieldCoordinate
from disaster_monitor.domain.imagery.regions import Coordinate
from disaster_monitor.domain.multimodal import GeoPoint


@pytest.mark.parametrize(
    "point", [EventCoordinate, FieldCoordinate, Coordinate, GeoPoint]
)
@pytest.mark.parametrize("invalid", [True, 10**400, float("nan"), float("inf")])
def test_invalid_axes_do_not_become_map_points(point, invalid):
    with pytest.raises(ValueError):
        point(latitude=invalid, longitude=0)
    with pytest.raises(ValueError):
        point(latitude=0, longitude=invalid)
