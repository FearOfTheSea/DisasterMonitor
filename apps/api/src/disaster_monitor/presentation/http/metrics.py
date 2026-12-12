"""Low-cardinality Prometheus metrics for API and durable queue operations."""

from time import perf_counter

from fastapi.routing import APIRoute
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from disaster_monitor.application.agent.diagnostics import AgentCapabilityDiagnostic
from disaster_monitor.domain.operations import IngestJobStatus

_HTTP_METHODS = frozenset(
    {"CONNECT", "DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT", "TRACE"}
)


class OperationalMetrics:
    """Application-local registry so test/application factories remain isolated."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "disastermonitor_http_requests_total",
            "Completed API requests.",
            ("method", "path", "status"),
            registry=self.registry,
        )
        self.request_duration = Histogram(
            "disastermonitor_http_request_duration_seconds",
            "API request duration.",
            ("method", "path"),
            registry=self.registry,
        )
        self.in_progress = Gauge(
            "disastermonitor_http_requests_in_progress",
            "API requests currently in progress.",
            registry=self.registry,
        )
        self.jobs = Gauge(
            "disastermonitor_ingest_jobs",
            "Durable ingestion jobs by queue state.",
            ("status",),
            registry=self.registry,
        )
        self.agent_capability_failures = Counter(
            "disastermonitor_agent_optional_capability_failures_total",
            "Optional agent capability failures by bounded capability and kind.",
            ("capability", "failure"),
            registry=self.registry,
        )

    def record(self, diagnostic: AgentCapabilityDiagnostic) -> None:
        self.agent_capability_failures.labels(
            capability=diagnostic.capability.value,
            failure=diagnostic.failure.value,
        ).inc()

    def update_jobs(self, counts: dict[IngestJobStatus, int]) -> None:
        for status in IngestJobStatus:
            self.jobs.labels(status=status.value).set(counts.get(status, 0))

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST


class HttpMetricsMiddleware:
    """Measure requests without using client input as metric labels."""

    def __init__(self, app: ASGIApp, *, metrics: OperationalMetrics) -> None:
        self._app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        method = scope["method"]
        if method not in _HTTP_METHODS:
            method = "OTHER"
        status: int | None = None

        async def record_response(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        started = perf_counter()
        with self._metrics.in_progress.track_inprogress():
            try:
                await self._app(scope, receive, record_response)
            except Exception:
                if status is None:
                    status = 500
                raise
            finally:
                route = scope.get("route")
                path = route.path_format if isinstance(route, APIRoute) else "unmatched"
                if status is not None:
                    self._metrics.requests.labels(method, path, str(status)).inc()
                self._metrics.request_duration.labels(method, path).observe(
                    perf_counter() - started
                )
