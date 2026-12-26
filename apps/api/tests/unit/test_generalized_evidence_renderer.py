from dataclasses import replace
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.disaster import DisasterQuery, EvidencePacket
from disaster_monitor.application.evidence.evidence_reconciliation import (
    build_evidence_packet,
    correlate_situation_report,
)
from disaster_monitor.application.investigation.disaster_report_renderer import (
    DisasterReportRenderer,
)
from disaster_monitor.domain.disaster import (
    CorrelationStatus,
    Disaster,
    DisasterEvent,
    EventMeasurement,
    EventTimePrecision,
    FactStatus,
    MeasurementKind,
    ReportedFact,
    SituationReport,
    SourceAuthority,
    SourceReference,
    point_event_geometry,
)
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)

NOW = datetime(2026, 8, 6, 3, 0, tzinfo=UTC)
CATALOG = StaticCountryCatalog()
JAPAN = CATALOG.get_by_alpha3("JPN")
VENEZUELA = CATALOG.get_by_alpha3("VEN")
assert JAPAN is not None and VENEZUELA is not None


def _source(
    publisher: str,
    authority: SourceAuthority = SourceAuthority.SECONDARY,
    *,
    age: timedelta = timedelta(),
) -> SourceReference:
    timestamp = NOW - age
    return SourceReference(
        f"test-{publisher.lower().replace(' ', '-')}",
        publisher,
        f"{publisher} update",
        f"https://example.test/{publisher.lower()}",
        timestamp,
        timestamp,
        NOW,
        authority,
    )


def _event(disaster: Disaster = Disaster.EARTHQUAKE) -> DisasterEvent:
    source = _source("USGS", SourceAuthority.SCIENTIFIC_AUTHORITY)
    return DisasterEvent(
        "usgs:target",
        disaster,
        "Sucre, Venezuela",
        VENEZUELA,
        NOW - timedelta(hours=2),
        source,
        geometry=point_event_geometry(10.4, -63.5, source),
        measurements=(
            (EventMeasurement(MeasurementKind.MAGNITUDE, 6.2, source=source),)
            if disaster == Disaster.EARTHQUAKE
            else ()
        ),
    )


def test_country_neutral_correlation_uses_disaster_and_country_code() -> None:
    event = _event()
    report = SituationReport(
        _source("Authority", SourceAuthority.NATIONAL_AUTHORITY),
        "Impacts were reported in Sucre.",
        reported_event_time=event.event_time,
        locations=("Sucre",),
        countries=("Venezuela",),
        country_codes=("VEN",),
        disaster=Disaster.EARTHQUAKE,
    )

    assert correlate_situation_report(report, event) == CorrelationStatus.MATCHED
    assert (
        correlate_situation_report(
            SituationReport(
                report.source,
                report.narrative,
                reported_event_time=event.event_time,
                locations=("Sucre",),
                country_codes=("JPN",),
                disaster=Disaster.EARTHQUAKE,
            ),
            event,
        )
        == CorrelationStatus.UNMATCHED
    )
    assert (
        correlate_situation_report(
            SituationReport(
                report.source,
                report.narrative,
                reported_event_time=event.event_time,
                locations=("Sucre",),
                country_codes=("VEN",),
                disaster=Disaster.FLOOD,
            ),
            event,
        )
        == CorrelationStatus.UNMATCHED
    )


def test_typed_authority_outranks_newer_secondary_fact() -> None:
    event = _event()
    query = DisasterQuery(Disaster.EARTHQUAKE, VENEZUELA, "recent", ("damage",))
    official = _source(
        "National authority", SourceAuthority.NATIONAL_AUTHORITY, age=timedelta(hours=2)
    )
    secondary = _source("Secondary bulletin", age=timedelta(minutes=5))

    def report(source: SourceReference, value: str) -> SituationReport:
        return SituationReport(
            source,
            f"Buildings damaged: {value}",
            facts=(
                ReportedFact(
                    "buildings",
                    "Buildings damaged",
                    value,
                    FactStatus.CONFIRMED,
                    source,
                    event.event_id,
                    claim_id="buildings",
                ),
            ),
            event_id=event.event_id,
            country_codes=("VEN",),
            disaster=Disaster.EARTHQUAKE,
        )

    packet = build_evidence_packet(
        query,
        event,
        (report(secondary, "9"), report(official, "4")),
        warnings=(),
        retrieved_at=NOW,
    )

    assert packet.facts[0].value == "4"
    assert packet.facts[0].source.authority == SourceAuthority.NATIONAL_AUTHORITY


def test_generic_renderer_uses_selected_disaster_and_country_without_japan_prose() -> (
    None
):
    event = _event(Disaster.FLOOD)
    query = DisasterQuery(Disaster.FLOOD, VENEZUELA, "recent", ("latest",))
    packet = EvidencePacket(
        query,
        event,
        (),
        (),
        (event.source,),
        (),
        (),
        NOW,
        False,
    )

    message, sections = DisasterReportRenderer().render(packet)

    assert "flood" in message.casefold()
    assert "Venezuela" in message
    assert "Japan" not in message
    assert "earthquake" not in message
    assert all(section.title != "Secondary impacts" for section in sections)


def test_renderer_deduplicates_corroborating_measurement_values() -> None:
    event = _event()
    corroborating_source = _source("EMSC", SourceAuthority.SCIENTIFIC_AUTHORITY)
    event = replace(
        event,
        measurements=(
            *event.measurements,
            EventMeasurement(
                MeasurementKind.MAGNITUDE,
                6.2,
                source=corroborating_source,
            ),
        ),
    )
    packet = EvidencePacket(
        DisasterQuery(Disaster.EARTHQUAKE, VENEZUELA, "recent", ("latest",)),
        event,
        (),
        (),
        (event.source, corroborating_source),
        (),
        (),
        NOW,
        False,
    )

    _, sections = DisasterReportRenderer().render(packet)

    event_details = next(
        section.content for section in sections if section.title == "Event details"
    )
    assert event_details.count("magnitude 6.2") == 1
    assert len(packet.event.measurements) == 2


def test_summary_prioritizes_magnitude_and_one_depth_for_merged_quake() -> None:
    event = _event()
    secondary = _source("EMSC", SourceAuthority.SCIENTIFIC_AUTHORITY)
    event = replace(
        event,
        measurements=(
            EventMeasurement(
                MeasurementKind.DEPTH, 10.0, unit="km", source=event.source
            ),
            EventMeasurement(MeasurementKind.DEPTH, 12.1, unit="km", source=secondary),
            EventMeasurement(MeasurementKind.INTENSITY, "MMI 6.7", source=event.source),
            EventMeasurement(MeasurementKind.MAGNITUDE, 6.2, source=secondary),
            *event.measurements,
        ),
    )
    packet = EvidencePacket(
        DisasterQuery(Disaster.EARTHQUAKE, VENEZUELA, "recent", ("latest",)),
        event,
        (),
        (),
        (event.source, secondary),
        (),
        (),
        NOW,
        False,
    )

    _, sections = DisasterReportRenderer().render(packet)

    summary = sections[0].content
    assert "magnitude 6.2; depth 10.0 km; intensity MMI 6.7" in summary
    assert "depth 12.1" not in summary
    assert "depth 12.1" in sections[1].content


def test_report_preserves_calendar_precision_and_limits_flood_caveat() -> None:
    start = NOW.replace(day=3, hour=0)
    for hazard in (Disaster.EARTHQUAKE, Disaster.FLOOD):
        event = replace(
            _event(hazard),
            event_time=start,
            event_time_precision=EventTimePrecision.RANGE,
            event_time_end=start + timedelta(days=2),
        )
        query = DisasterQuery(hazard, VENEZUELA, "recent", ("latest",))
        packet = EvidencePacket(
            query, event, (), (), (event.source,), (), (), NOW, False
        )
        _, sections = DisasterReportRenderer().render(packet)
        for section in sections[:2]:
            assert "2026-08-03 to 2026-08-04" in section.content
            assert "00:00" not in section.content
        assert ("flooding at every location" in sections[0].content) == (
            hazard is Disaster.FLOOD
        )
        day = replace(
            event, event_time_precision=EventTimePrecision.DAY, event_time_end=None
        )
        _, sections = DisasterReportRenderer().render(replace(packet, event=day))
        for section in sections[:2]:
            assert "2026-08-03 (date only)" in section.content
            assert "00:00" not in section.content
