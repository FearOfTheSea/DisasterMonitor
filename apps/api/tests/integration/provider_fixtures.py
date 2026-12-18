"""Deterministic provider responses for disaster adapter integration tests."""

import json
from pathlib import Path

import httpx

from disaster_monitor.application.disaster import DisasterQuery
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)

FIXTURES = Path(__file__).parents[1] / "fixtures"


def load_fixture(name: str) -> dict[str, object]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def five_day_query(disaster: Disaster, country_code: str = "JPN") -> DisasterQuery:
    country = StaticCountryCatalog().get_by_alpha3(country_code)
    assert country is not None
    return DisasterQuery(disaster, country, "recent", ("latest",), time_window_days=5)


def client_for(
    payload: object,
    requests: list[httpx.Request],
    *,
    status: int = 200,
    content_type: str = "application/json",
) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        content = (
            payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        )
        return httpx.Response(
            status,
            headers={"content-type": content_type},
            content=content,
            request=request,
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))
