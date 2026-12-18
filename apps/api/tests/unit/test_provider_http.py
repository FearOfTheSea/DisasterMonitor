import httpx
import pytest

from disaster_monitor.application.ports.provider_failures import ProviderFailureReason
from disaster_monitor.infrastructure.disaster import http_backoff
from disaster_monitor.infrastructure.disaster.errors import (
    DisasterProviderError,
    ProviderFailure,
)
from disaster_monitor.infrastructure.disaster.http import get_bytes, get_json, get_text

URL = "https://example.test/feed"
HOSTS = frozenset({"example.test"})


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def failure_for(read, response, **options):
    async with _client(lambda _: response) as client:
        with pytest.raises(DisasterProviderError) as caught:
            await read(client, URL, allowed_hosts=HOSTS, **options)
        return caught.value.failure


@pytest.mark.parametrize(
    "body",
    [b"{bad", b"\xff", b"[" * 20000 + b"]" * 20000],
    ids=["syntax", "encoding", "nesting"],
)
async def test_malformed_json_is_a_typed_provider_failure(body):
    response = httpx.Response(
        200, headers={"Content-Type": "application/geo+json"}, content=body
    )
    failure = await failure_for(get_json, response)
    assert failure.reason_code is ProviderFailureReason.MALFORMED_JSON


@pytest.mark.parametrize(
    ("read", "mime"),
    [
        (get_json, "text/html; name=feed.json"),
        (get_text, "application/octet-stream; name=feed.xml"),
    ],
)
async def test_media_type_parameters_do_not_determine_payload_format(read, mime):
    response = httpx.Response(200, headers={"Content-Type": mime}, content=b"{}")
    failure = await failure_for(read, response)
    assert failure.reason_code is ProviderFailureReason.UNEXPECTED_CONTENT_TYPE


@pytest.mark.parametrize("read", [get_json, get_text, get_bytes])
async def test_declared_oversize_is_rejected_before_reading(read):
    headers = {"Content-Type": "text/json", "Content-Length": "500"}
    failure = await failure_for(
        read, httpx.Response(200, headers=headers, content=b"{}"), max_bytes=2
    )
    assert failure.reason_code is ProviderFailureReason.RESPONSE_TOO_LARGE


async def test_json_transport_distinguishes_valid_empty_and_no_content():
    responses = iter(
        [
            httpx.Response(200, json={"ok": True}),
            httpx.Response(204),
            httpx.Response(
                200, headers={"content-type": "application/json"}, content=b""
            ),
        ]
    )
    async with _client(lambda _: next(responses)) as client:
        assert await get_json(client, URL, allowed_hosts=HOSTS) == {"ok": True}
        assert await get_json(client, URL, allowed_hosts=HOSTS) is None
        with pytest.raises(DisasterProviderError) as caught:
            await get_json(client, URL, allowed_hosts=HOSTS)
        assert caught.value.failure.reason_code is ProviderFailureReason.INVALID_PAYLOAD


async def test_missing_endpoint_preserves_http_status():
    failure = await failure_for(get_json, httpx.Response(404))
    assert failure.reason_code is ProviderFailureReason.ENDPOINT_MISSING
    assert failure.http_status == 404


@pytest.mark.parametrize(
    ("headers", "attempts"), [({}, 2), ({"Retry-After": "120"}, 1)]
)
async def test_rate_limit_honors_retry_after_then_blocks_followups(headers, attempts):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers=headers)

    async with _client(handler) as client:
        for _ in range(2):
            with pytest.raises(DisasterProviderError) as caught:
                await get_json(client, URL, allowed_hosts=HOSTS)
            failure = caught.value.failure
            assert failure.reason_code is ProviderFailureReason.RATE_LIMITED
            assert failure.retryable and failure.http_status == 429
    assert len(calls) == attempts


async def test_final_timeout_backs_off_subsequent_queries():
    calls = []

    def timeout(request):
        calls.append(request)
        raise httpx.ReadTimeout("Unavailable", request=request)

    async with _client(timeout) as client:
        for _ in range(2):
            with pytest.raises(DisasterProviderError):
                await get_json(client, URL, allowed_hosts=HOSTS)
    assert len(calls) == 2


async def test_late_failure_cannot_shorten_an_existing_host_cooldown(monkeypatch):
    now = 0
    monkeypatch.setattr(http_backoff, "monotonic", lambda: now)
    failure = ProviderFailure("rate_limited", retryable=True, http_status=429)
    async with _client(lambda _: pytest.fail("unexpected request")) as client:
        for delay in (120, 10):
            response = httpx.Response(
                429,
                headers={"Retry-After": str(delay)},
                request=httpx.Request("GET", URL),
            )
            http_backoff.record_failure(client, response, failure, final_attempt=True)
        now = 60
        with pytest.raises(DisasterProviderError):
            http_backoff.check_cooldown(client, URL + "/other")
        now = 120
        http_backoff.check_cooldown(client, URL)
