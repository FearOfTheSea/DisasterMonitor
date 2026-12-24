from datetime import UTC, datetime

import pytest

from disaster_monitor.application.evidence.standalone import StandaloneEvidenceService
from disaster_monitor.application.media import (
    DisasterMediaGallery,
    MediaContinuationError,
    MediaEventContext,
)
from disaster_monitor.application.ports.standalone_evidence import (
    IncidentEvidenceContext,
)
from disaster_monitor.domain.disaster_types import Disaster

NOW = datetime(2026, 10, 11, tzinfo=UTC)


class Contexts:
    async def read(self, identifier):
        return IncidentEvidenceContext(
            media=MediaEventContext(
                identifier,
                "physical:test",
                Disaster.FLOOD,
                "Offshore",
                NOW,
                (),
                None,
                (),
                0,
                0,
            ),
            event=None,
            geometry=None,
        )


async def test_media_page_caches_and_restart_after_source_change():
    class Media:
        calls = []

        async def discover(self, context, *, cursor=None):
            self.calls.append(cursor)
            if cursor == "changed":
                raise MediaContinuationError("Source changed. Restart photographs.")
            return DisasterMediaGallery(
                context.event_id,
                context.physical_event_id,
                NOW,
                (),
                0,
                (),
                next_cursor="second" if cursor is None else None,
            )

    media = Media()
    service = StandaloneEvidenceService(Contexts(), media=media, clock=lambda: NOW)
    first = await service.execute("event", "media")
    second = await service.execute("event", "media", cursor="second")
    assert first.media.next_cursor == "second" and second.media.next_cursor is None
    assert await service.execute("event", "media") == first
    assert await service.execute("event", "media", cursor="second") == second
    assert media.calls == [None, "second"]
    with pytest.raises(MediaContinuationError):
        await service.execute("event", "media", cursor="changed")
    await service.execute("event", "media")
    await service.execute("event", "media", cursor="second")
    assert media.calls == [None, "second", "changed", None, "second"]


async def test_media_cache_keeps_distinct_admission_contexts_separate():
    class Media:
        calls = []

        async def discover(self, context, *, cursor=None):
            self.calls.append(context.event_id)
            return DisasterMediaGallery(
                context.event_id, context.physical_event_id, NOW, (), 0, ()
            )

    media = Media()
    service = StandaloneEvidenceService(Contexts(), media=media, clock=lambda: NOW)
    first = await service.execute("first", "media")
    second = await service.execute("second", "media")
    assert first.media.event_id == "first"
    assert second.media.event_id == "second"
    assert media.calls == ["first", "second"]


@pytest.mark.asyncio
async def test_countryless_event_does_not_invent_country_or_impacts():
    service = StandaloneEvidenceService(Contexts(), clock=lambda: NOW)
    result = await service.execute("test", "impacts")
    assert result.state == "empty"
    assert not result.facts
    assert "country_unresolved" in result.reason_codes


@pytest.mark.asyncio
async def test_missing_datasets_are_unconfigured_not_zero_exposure():
    service = StandaloneEvidenceService(Contexts(), clock=lambda: NOW)
    result = await service.execute("test", "exposure")
    assert result.state == "unconfigured"
    assert result.exposure is None


@pytest.mark.asyncio
async def test_sections_are_independent_without_model():
    service = StandaloneEvidenceService(Contexts(), clock=lambda: NOW)
    assert (await service.execute("test", "media")).state == "unconfigured"
    assert (await service.execute("test", "warnings")).state == "unconfigured"
    with pytest.raises(ValueError):
        await service.execute("test", "assistant")


class CountryContexts:
    async def read(self, identifier):
        from disaster_monitor.domain.disaster import (
            Country,
            DisasterEvent,
            GeographicArea,
            SourceReference,
        )

        source = SourceReference(
            "gdacs-floods",
            "GDACS",
            "Flood in River Town",
            "https://www.gdacs.org/report/1",
            NOW,
            NOW,
            NOW,
        )
        event = DisasterEvent(
            "gdacs:fl:1",
            Disaster.FLOOD,
            "River Town",
            Country("VNM", "Vietnam", (), GeographicArea(8, 24, 102, 110)),
            NOW,
            source,
            provider_ids=("gdacs:fl:1",),
        )
        media = MediaEventContext(
            event.event_id,
            "physical:flood:1",
            event.disaster,
            event.location,
            NOW,
            event.provider_ids,
            "VNM",
            ("Vietnam",),
            10,
            106,
        )
        return IncidentEvidenceContext(media, event, None)


async def test_event_specific_impacts_are_available_without_assistant_messages():
    from disaster_monitor.application.disaster import ProviderBatch
    from disaster_monitor.domain.disaster import (
        FactStatus,
        ReportedFact,
        SituationReport,
    )

    context = await CountryContexts().read("selected")

    class Reports:
        async def get_situation_reports(self, event, query, *, now):
            return ProviderBatch(
                (
                    SituationReport(
                        context.event.source,
                        "2 roads damaged in River Town.",
                        facts=(
                            ReportedFact(
                                "infrastructure",
                                "Damaged roads",
                                "2",
                                FactStatus.PRELIMINARY,
                                context.event.source,
                                event_id=event.event_id,
                                observed_at=NOW,
                            ),
                        ),
                        event_id=event.event_id,
                        disaster=event.disaster,
                    ),
                )
            )

    result = await StandaloneEvidenceService(
        CountryContexts(), situation=Reports(), clock=lambda: NOW
    ).execute("selected", "impacts")
    assert result.state in ("available", "degraded")
    assert result.facts[0].value == "2"
    assert result.facts[0].source.publisher == "GDACS"


async def test_impact_inspection_exposes_all_accounts_not_only_selected_facts():
    from dataclasses import replace

    from disaster_monitor.application.disaster import ProviderBatch
    from disaster_monitor.domain.evidence import ReportedFact, SituationReport
    from disaster_monitor.domain.evidence_types import FactStatus

    context = await CountryContexts().read("selected")

    class Reports:
        async def get_situation_reports(self, event, query, *, now):
            reports = []
            for i, value in enumerate(("0", "10", "12")):
                source = replace(
                    context.event.source, canonical_url=f"https://daily.example/{i}"
                )
                reports.append(
                    SituationReport(
                        source,
                        f"Officials reported {value} deaths.",
                        facts=(
                            ReportedFact(
                                "casualties",
                                "Deaths",
                                value,
                                FactStatus.PRELIMINARY,
                                source,
                            ),
                            ReportedFact(
                                "buildings",
                                "Schools destroyed",
                                "5",
                                FactStatus.PRELIMINARY,
                                source,
                            ),
                        ),
                        event_id=event.event_id,
                        disaster=event.disaster,
                    )
                )
            return ProviderBatch(tuple(reports))

    result = await StandaloneEvidenceService(
        CountryContexts(), situation=Reports(), clock=lambda: NOW
    ).execute("selected", "impacts")
    assert [f.value for f in result.facts] == ["0", "10", "12"]
    assert len(result.reported_accounts) == 3
    assert len({c.fact.source.canonical_url for c in result.reported_accounts}) == 3
    assert all(c.excerpt for c in result.reported_accounts)


async def test_broad_country_report_cannot_become_impacts_from_requested_fact_id():
    from dataclasses import replace

    from disaster_monitor.application.disaster import ProviderBatch
    from disaster_monitor.domain.disaster import (
        FactStatus,
        ReportedFact,
        SituationReport,
    )

    context = await CountryContexts().read("selected")
    source = replace(
        context.event.source,
        source_id="reliefweb-reports",
        publisher="ReliefWeb",
        title="Regional humanitarian overview",
    )

    class Reports:
        async def get_situation_reports(self, event, query, *, now):
            return ProviderBatch(
                (
                    SituationReport(
                        source,
                        "A country-wide review reports 500 homes damaged.",
                        facts=(
                            ReportedFact(
                                "buildings",
                                "Damaged homes",
                                "500",
                                FactStatus.PRELIMINARY,
                                source,
                                event_id=event.event_id,
                            ),
                        ),
                        countries=("Vietnam",),
                        disaster=event.disaster,
                    ),
                )
            )

    result = await StandaloneEvidenceService(
        CountryContexts(), situation=Reports(), clock=lambda: NOW
    ).execute("selected", "impacts")
    assert result.facts == ()
    assert result.narratives == ()
    assert any("excluded" in detail for detail in result.limitations)


@pytest.mark.parametrize("refresh", ["expired", "cancelled"])
async def test_only_current_explicit_warnings_are_retained(refresh):
    from dataclasses import replace
    from datetime import timedelta

    from disaster_monitor.application.ports.weather_alerts import (
        WeatherAlertBatch,
        WeatherAlertProviderIssue,
    )
    from disaster_monitor.domain.warnings import (
        CapAlert,
        CapInfo,
        CapMessageReference,
        CapMessageType,
        CapScope,
        CapStatus,
        WarningCertainty,
        WarningSeverity,
        WarningUrgency,
    )

    info = CapInfo(
        "en",
        ("Met",),
        "Flood Warning",
        (),
        WarningUrgency.EXPECTED,
        WarningSeverity.SEVERE,
        WarningCertainty.LIKELY,
        NOW,
        NOW,
        NOW + timedelta(minutes=1 if refresh == "expired" else 30),
        "Official authority",
        "Flood Warning",
        "Source warning",
        "Follow local instructions",
        (),
    )
    unrelated = CapAlert(
        "US-warning",
        "authority.example",
        NOW,
        CapStatus.ACTUAL,
        CapMessageType.ALERT,
        CapScope.PUBLIC,
        "fixture-cap",
        "Official authority",
        (info,),
        NOW,
        "Source attribution",
        (),
        incidents=("unrelated:1",),
    )
    matching = replace(unrelated, identifier="matching", incidents=("gdacs:fl:1",))

    current = [NOW]

    class Warnings:
        async def current_messages(self):
            if current[0] > NOW and refresh == "cancelled":
                cancel = replace(
                    matching,
                    identifier="cancel",
                    sent=current[0],
                    message_type=CapMessageType.CANCEL,
                    references=(CapMessageReference(*matching.message_key),),
                )
                return WeatherAlertBatch(
                    (matching, cancel),
                    WeatherAlertProviderIssue("partial", "Limited feed", partial=True),
                )
            return WeatherAlertBatch((unrelated, matching))

    service = StandaloneEvidenceService(
        CountryContexts(), warnings=Warnings(), clock=lambda: current[0]
    )
    result = await service.execute("selected", "warnings")
    assert [item.alert.identifier for item in result.warnings] == ["matching"]
    assert result.warnings[0].association.confirmed
    current[0] += timedelta(minutes=1 if refresh == "expired" else 3)
    updated = await service.execute("selected", "warnings")
    assert not updated.warnings
    assert updated.state == ("empty" if refresh == "expired" else "degraded")


async def test_operator_inspection_is_explicit_and_point_is_not_a_source_footprint():
    from disaster_monitor.application.exposure.analysis import ExposureAnalysisService

    service = StandaloneEvidenceService(
        CountryContexts(), exposure=ExposureAnalysisService(), clock=lambda: NOW
    )
    assert (await service.execute("selected", "exposure")).reason_codes == (
        "supported_geometry_missing",
    )
    result = await service.execute_inspection("selected", (105.95, 9.95, 106.05, 10.05))
    assert result.exposure.geometry.role.value == "operator_inspection"
    assert "operator inspection area" in result.exposure.display_label.lower()
    with pytest.raises(ValueError, match="bounded"):
        await service.execute_inspection("selected", (-180, -90, 180, 90))


async def test_empty_failed_source_is_degraded_instead_of_no_impacts():
    from disaster_monitor.application.disaster import ProviderBatch, ProviderIssue

    class FailedReports:
        async def get_situation_reports(self, event, query, *, now):
            return ProviderBatch(
                issues=(
                    ProviderIssue(
                        "fixture",
                        "Unavailable",
                        reason_code="timeout",
                        retryable=True,
                        detail="Source timed out.",
                    ),
                )
            )

    result = await StandaloneEvidenceService(
        CountryContexts(), situation=FailedReports(), clock=lambda: NOW
    ).execute("selected", "impacts")
    assert result.state == "degraded"
    assert not result.facts
    assert "Source timed out." in result.limitations


async def test_retained_section_is_backed_off_after_failed_refresh():
    from datetime import timedelta

    from disaster_monitor.application.media import DisasterMediaGallery

    current = [NOW]

    class Media:
        calls = 0

        async def discover(self, context):
            self.calls += 1
            if self.calls > 1:
                raise TimeoutError()
            return DisasterMediaGallery(
                context.event_id, context.physical_event_id, NOW, (), (), 0
            )

    media = Media()
    service = StandaloneEvidenceService(
        Contexts(), media=media, clock=lambda: current[0]
    )
    first = await service.execute("selected", "media")
    current[0] += timedelta(minutes=6)
    second = await service.execute("selected", "media")
    third = await service.execute("selected", "media")
    assert second.state == "degraded"
    assert second.retrieved_at == first.retrieved_at
    assert third == second
    assert media.calls == 2
    current[0] += timedelta(minutes=2)
    fourth = await service.execute("selected", "media")
    assert fourth.limitations == second.limitations


@pytest.mark.parametrize(
    "section", ["impacts", "warnings", "forecast", "exposure", "humanitarian"]
)
async def test_related_events_do_not_share_evidence_sections(section):
    service = StandaloneEvidenceService(Contexts(), clock=lambda: NOW)
    first = await service.execute("first", section)
    second = await service.execute("second", section)
    assert first.physical_event_id == second.physical_event_id
    assert second.event_id == "second"


async def test_new_country_resolution_invalidates_unresolved_impacts():
    from dataclasses import replace

    class RevisedContext(CountryContexts):
        resolved = False

        async def read(self, identifier):
            context = await super().read(identifier)
            return context if self.resolved else replace(context, event=None)

    contexts = RevisedContext()
    service = StandaloneEvidenceService(contexts, clock=lambda: NOW)
    first = await service.execute("selected", "impacts")
    assert "country_unresolved" in first.reason_codes
    contexts.resolved = True
    second = await service.execute("selected", "impacts")
    assert "country_unresolved" not in second.reason_codes


async def test_abandoned_evidence_load_does_not_reset_ttl_on_later_request():
    import asyncio
    from datetime import timedelta

    current = [NOW]
    started, release, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class SlowMedia:
        calls = 0

        async def discover(self, context):
            self.calls += 1
            started.set()
            await release.wait()
            completed.set()
            return DisasterMediaGallery(
                context.event_id, context.physical_event_id, current[0], (), 0, ()
            )

    media = SlowMedia()
    service = StandaloneEvidenceService(
        Contexts(), media=media, clock=lambda: current[0]
    )
    viewer = asyncio.create_task(service.execute("selected", "media"))
    await started.wait()
    viewer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await viewer
    release.set()
    await completed.wait()
    await asyncio.sleep(0)
    current[0] += timedelta(minutes=6)
    latest = await service.execute("selected", "media")
    assert latest.retrieved_at == current[0]
    assert media.calls == 2


async def test_old_media_load_cannot_repopulate_a_restarted_gallery():
    import asyncio

    started, release = asyncio.Event(), asyncio.Event()

    class Media:
        calls = 0

        async def discover(self, context, *, cursor=None):
            if cursor:
                raise MediaContinuationError("Source changed")
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
            return DisasterMediaGallery(
                context.event_id, context.physical_event_id, NOW, (), 0, ()
            )

    media = Media()
    service = StandaloneEvidenceService(Contexts(), media=media, clock=lambda: NOW)
    old = asyncio.create_task(service.execute("selected", "media"))
    await started.wait()
    with pytest.raises(MediaContinuationError):
        await service.execute("selected", "media", cursor="changed")
    fresh = await service.execute("selected", "media")
    release.set()
    with pytest.raises(MediaContinuationError):
        await old
    assert await service.execute("selected", "media") is fresh
    assert media.calls == 2
