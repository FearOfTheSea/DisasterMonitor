from datetime import UTC, datetime, timedelta

import pytest

from disaster_monitor.application.incidents.active_incidents import ActiveIncident
from disaster_monitor.application.ports.weather_alerts import (
    WeatherAlertBatch,
    WeatherAlertProvider,
    WeatherAlertProviderIssue,
    WeatherAlertSource,
)
from disaster_monitor.application.warnings.service import (
    WeatherAlertCoverageState,
    WeatherAlertsService,
)
from disaster_monitor.domain.warnings import (
    CapAlert,
    CapInfo,
    CapMessageType,
    CapScope,
    CapStatus,
    WarningCertainty,
    WarningSeverity,
    WarningUrgency,
)
from disaster_monitor.infrastructure.composition import build_investigation_resources
from disaster_monitor.infrastructure.configuration import Settings
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)
from disaster_monitor.infrastructure.weather.composite import (
    CompositeCapWarningProvider,
)

NOW = datetime(2026, 9, 1, 2, tzinfo=UTC)
FIXTURE_SOURCE = WeatherAlertSource(
    source_id="fixture-weather",
    publisher="Fixture Weather Authority",
    geographic_scope="Fixture County",
    limitations=("Fixture limitation",),
)


class FakeWeatherProvider:
    async def fetch_active_alerts(self, *, now: datetime) -> WeatherAlertBatch:
        return WeatherAlertBatch(
            alerts=(
                CapAlert(
                    identifier="fixture-alert",
                    sender="fixture.example",
                    sent=now - timedelta(minutes=5),
                    status=CapStatus.ACTUAL,
                    message_type=CapMessageType.ALERT,
                    scope=CapScope.PUBLIC,
                    source_id="fixture-weather",
                    publisher="Fixture Weather Authority",
                    infos=(
                        CapInfo(
                            language="en-US",
                            categories=("Met",),
                            event="Severe Thunderstorm Warning",
                            event_codes=(),
                            urgency=WarningUrgency.IMMEDIATE,
                            severity=WarningSeverity.SEVERE,
                            certainty=WarningCertainty.OBSERVED,
                            effective=now - timedelta(minutes=5),
                            onset=None,
                            expires=now + timedelta(minutes=30),
                            sender_name="Fixture Weather Authority",
                            headline="Source-backed warning",
                            description=None,
                            instruction=None,
                            areas=(),
                        ),
                    ),
                    canonical_url="https://weather.example/alerts/fixture-alert",
                    retrieved_at=now,
                    attribution="Fixture attribution",
                    limitations=("Fixture limitation",),
                ),
            )
        )


class EmptyWeatherProvider:
    async def fetch_active_alerts(self, *, now: datetime) -> WeatherAlertBatch:
        return WeatherAlertBatch()


class PartialWeatherProvider(FakeWeatherProvider):
    async def fetch_active_alerts(self, *, now: datetime) -> WeatherAlertBatch:
        batch = await super().fetch_active_alerts(now=now)
        return WeatherAlertBatch(
            batch.alerts,
            WeatherAlertProviderIssue(
                "record_limit_reached",
                "The bounded fixture retained only part of the provider response.",
                partial=True,
            ),
        )


@pytest.mark.asyncio
async def test_weather_alerts_are_a_distinct_artifact_not_an_active_incident() -> None:
    snapshot = await WeatherAlertsService(
        FakeWeatherProvider(), source=FIXTURE_SOURCE, clock=lambda: NOW
    ).execute()

    assert snapshot.coverage.state is WeatherAlertCoverageState.ALERTS_FOUND
    assert snapshot.coverage.source_id == "fixture-weather"
    assert snapshot.coverage.publisher == "Fixture Weather Authority"
    assert len(snapshot.alerts) == 1
    assert not isinstance(snapshot.alerts[0], ActiveIncident)

    disaster_registration_ids = {
        registration.source_id
        for registration in build_investigation_resources(
            Settings(_env_file=None), StaticCountryCatalog()
        ).dependencies.provider_registry.registrations
    }
    assert snapshot.alerts[0].source_id not in disaster_registration_ids
    assert snapshot.alerts[0].message_type == "alert"


@pytest.mark.asyncio
async def test_weather_alerts_distinguish_successful_empty_from_partial_coverage() -> (
    None
):
    empty = await WeatherAlertsService(
        EmptyWeatherProvider(), source=FIXTURE_SOURCE, clock=lambda: NOW
    ).execute()
    partial = await WeatherAlertsService(
        PartialWeatherProvider(), source=FIXTURE_SOURCE, clock=lambda: NOW
    ).execute()

    assert empty.coverage.state is WeatherAlertCoverageState.NO_ACTIVE_ALERTS
    assert empty.alerts == ()
    assert empty.warnings == ()
    assert partial.coverage.state is WeatherAlertCoverageState.DEGRADED
    assert len(partial.alerts) == 1
    assert partial.warnings[0].reason_code == "record_limit_reached"


async def test_failed_warning_refresh_preserves_successful_retrieval_time():
    current = [NOW]

    class Flaky(FakeWeatherProvider):
        failed = False

        async def fetch_active_alerts(self, *, now):
            if self.failed:
                raise TimeoutError()
            return await super().fetch_active_alerts(now=now)

    provider = Flaky()
    service = WeatherAlertsService(
        provider, source=FIXTURE_SOURCE, clock=lambda: current[0]
    )
    first = await service.execute()
    provider.failed = True
    current[0] += timedelta(minutes=3)
    retained = await service.execute()
    assert retained.coverage.state is WeatherAlertCoverageState.DEGRADED
    assert retained.retrieved_at == first.retrieved_at
    assert retained.alerts == first.alerts


@pytest.mark.parametrize(
    ("peer", "expected_sources"),
    [
        (FakeWeatherProvider(), ["fixture-weather"]),
        (EmptyWeatherProvider(), []),
    ],
)
async def test_one_warning_source_failure_keeps_other_source_evidence(
    peer: WeatherAlertProvider, expected_sources: list[str]
) -> None:
    class FailedWeatherProvider:
        async def fetch_active_alerts(self, *, now: datetime) -> WeatherAlertBatch:
            raise TimeoutError("Fixture transport details must stay private.")

    composite = CompositeCapWarningProvider((FailedWeatherProvider(), peer))

    snapshot = await WeatherAlertsService(
        composite, source=composite.source, clock=lambda: NOW
    ).execute()

    assert snapshot.coverage.state is WeatherAlertCoverageState.DEGRADED
    assert [alert.source_id for alert in snapshot.alerts] == expected_sources
    assert snapshot.warnings[0].reason_code == "warning_sources_degraded"
    assert snapshot.warnings[0].retryable
    assert "Fixture transport details" not in snapshot.warnings[0].detail


async def test_partial_cancellation_is_not_undone_by_a_later_outage():
    from dataclasses import replace

    from disaster_monitor.domain.warnings import CapMessageReference

    current = [NOW]
    initial = await FakeWeatherProvider().fetch_active_alerts(now=NOW)
    (original,) = initial.alerts
    cancel = replace(
        original,
        identifier="cancel",
        sent=NOW,
        message_type=CapMessageType.CANCEL,
        references=(CapMessageReference(*original.message_key),),
    )

    class Flaky:
        async def fetch_active_alerts(self, *, now):
            if now == NOW:
                return initial
            if now == NOW + timedelta(minutes=3):
                return WeatherAlertBatch(
                    (original, cancel),
                    WeatherAlertProviderIssue("partial", "Partial feed", partial=True),
                )
            raise TimeoutError()

    service = WeatherAlertsService(
        Flaky(), source=FIXTURE_SOURCE, clock=lambda: current[0]
    )
    assert (await service.execute()).alerts[0].message_type == "alert"
    current[0] += timedelta(minutes=3)
    partial = await service.execute()
    assert partial.alerts[0].message_type == "cancel"
    current[0] += timedelta(minutes=3)
    outage = await service.execute()
    assert outage.retrieved_at == partial.retrieved_at
    assert outage.alerts == partial.alerts


async def test_expired_alert_history_does_not_count_as_active_coverage():
    from dataclasses import replace

    class Expired(FakeWeatherProvider):
        async def fetch_active_alerts(self, *, now):
            batch = await super().fetch_active_alerts(now=now)
            (alert,) = batch.alerts
            return WeatherAlertBatch(
                (replace(alert, infos=(replace(alert.infos[0], expires=now),)),)
            )

    result = await WeatherAlertsService(
        Expired(), source=FIXTURE_SOURCE, clock=lambda: NOW
    ).execute()
    assert result.coverage.state is WeatherAlertCoverageState.NO_ACTIVE_ALERTS
    assert result.alerts[0].lifecycle_state.value == "expired"


@pytest.mark.parametrize("minutes", [3, -3])
async def test_disconnected_viewer_does_not_pin_a_completed_warning_batch(minutes):
    import asyncio

    current = [NOW]
    started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Delayed(FakeWeatherProvider):
        calls = 0

        async def fetch_active_alerts(self, *, now):
            self.calls += 1
            started.set()
            await release.wait()
            finished.set()
            return await super().fetch_active_alerts(now=now)

    provider = Delayed()
    service = WeatherAlertsService(
        provider, source=FIXTURE_SOURCE, clock=lambda: current[0]
    )
    first = asyncio.create_task(service.execute())
    await started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    await finished.wait()
    await asyncio.sleep(0)
    current[0] += timedelta(minutes=minutes)
    snapshot = await service.execute()
    assert provider.calls == 2
    assert snapshot.retrieved_at == current[0]
