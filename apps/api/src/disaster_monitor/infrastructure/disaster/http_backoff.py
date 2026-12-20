"""Bounded request cooldowns and host-wide advertised Retry-After delays."""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from weakref import WeakKeyDictionary

import httpx

from disaster_monitor.infrastructure.disaster.errors import (
    DisasterProviderError,
    ProviderFailure,
)

_COOLDOWNS: WeakKeyDictionary[
    httpx.AsyncClient, dict[str, tuple[float, ProviderFailure]]
] = WeakKeyDictionary()


def active_cooldown(
    client: httpx.AsyncClient, url: str
) -> tuple[float, ProviderFailure] | None:
    """Return the longest active delay and its cause for this request."""
    entries = _COOLDOWNS.get(client, {})
    now = monotonic()
    active = None
    for key in ("host:" + httpx.URL(url).host, _request_key(url)):
        blocked = entries.get(key)
        if blocked and blocked[0] > now and (active is None or blocked[0] > active[0]):
            active = blocked
    return (active[0] - now, active[1]) if active else None


def check_cooldown(client: httpx.AsyncClient, url: str) -> None:
    if blocked := active_cooldown(client, url):
        raise DisasterProviderError(
            "The provider is in backoff after a failed request. Retry later.",
            failure=blocked[1],
        )


def retry_after_seconds(
    value: str | None, *, now: datetime | None = None
) -> float | None:
    """Ignore invalid delays that cannot be scheduled on a UTC clock."""
    if not value:
        return None
    now = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = max(0, (parsedate_to_datetime(value) - now).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None
    if 0 <= seconds < (datetime.max.replace(tzinfo=UTC) - now).total_seconds():
        return seconds
    return None


def record_failure(
    client: httpx.AsyncClient,
    response: httpx.Response,
    failure: ProviderFailure,
    *,
    final_attempt: bool,
    now: datetime | None = None,
) -> bool:
    delay = retry_after_seconds(response.headers.get("Retry-After"), now=now)
    defer = delay is not None and delay > 0
    if failure.retryable and (final_attempt or defer):
        _set_cooldown(
            client,
            "host:" + response.url.host
            if defer or response.status_code == 429
            else _request_key(str(response.url)),
            failure,
            max(1, delay if defer and delay is not None else 30),
        )
    return defer


def record_transport_failure(
    client: httpx.AsyncClient, url: str, failure: ProviderFailure
) -> None:
    _set_cooldown(client, _request_key(url), failure, 30)


def _request_key(url: str) -> str:
    parsed = httpx.URL(url)
    return "url:" + str(parsed.copy_with(fragment=""))


def _set_cooldown(
    client: httpx.AsyncClient, host: str, failure: ProviderFailure, delay: float
) -> None:
    hosts = _COOLDOWNS.setdefault(client, {})
    until = monotonic() + delay
    # Concurrent requests can finish after a longer Retry-After was recorded.
    if host in hosts and hosts[host][0] >= until:
        return
    if len(hosts) >= 128 and host not in hosts:
        hosts.pop(min(hosts, key=lambda key: hosts[key][0]))
    hosts[host] = (until, failure)
