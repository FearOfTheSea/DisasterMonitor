"""Stable selection identity shared by application and persistence adapters."""

from collections.abc import Iterator
from hashlib import sha256
from typing import NamedTuple

from disaster_monitor.application.ground_imagery.models import (
    GroundImageryRequest,
    GroundImagerySelection,
)
from disaster_monitor.domain.imagery.observations import Observation, Sensor


def stable_selection_id(
    request_id: str,
    sensor: str,
    role: str,
    observation_key: str,
) -> str:
    """Return the provider-independent identity of one selected acquisition."""
    payload = "|".join((request_id, sensor, role, observation_key))
    return f"selection:{sha256(payload.encode()).hexdigest()[:24]}"


class SelectedObservation(NamedTuple):
    selection_id: str
    sensor: Sensor
    outcome: GroundImagerySelection
    observation: Observation


def selected_observations(
    request: GroundImageryRequest,
) -> Iterator[SelectedObservation]:
    """Yield identified observations in requested sensor and temporal role order."""
    if request.selection is None:
        return
    for sensor in request.requested_sensors:
        for outcome in request.selection.for_sensor(sensor).selections:
            observation = outcome.observation
            if observation is not None:
                key = stable_selection_id(
                    request.request_id,
                    sensor.value,
                    outcome.role.value,
                    observation.identity.stable_key,
                )
                yield SelectedObservation(key, sensor, outcome, observation)


def request_has_selection(
    request: GroundImageryRequest, selection_id_value: str
) -> bool:
    return any(
        item.selection_id == selection_id_value
        for item in selected_observations(request)
    )


__all__ = [
    "stable_selection_id",
    "selected_observations",
    "SelectedObservation",
    "request_has_selection",
]
