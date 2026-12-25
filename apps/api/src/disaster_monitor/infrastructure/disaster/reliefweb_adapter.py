"""Supplementary ReliefWeb situation-report adapter."""

import html
import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import httpx

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ProviderBatch,
    ProviderIssue,
)
from disaster_monitor.application.ports.provider_text import sanitize_provider_text
from disaster_monitor.application.ports.temporal_normalization import (
    normalize_timestamp,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    DisasterEvent,
    EventMeasurement,
    FactStatus,
    MeasurementKind,
    ReportedFact,
    SituationReport,
    SourceAuthority,
    SourceReference,
)
from disaster_monitor.infrastructure.disaster.errors import (
    DisasterProviderResponseError,
)
from disaster_monitor.infrastructure.disaster.feed_adapter import FeedAdapter
from disaster_monitor.infrastructure.disaster.http import (
    HttpParam,
    SourcePayloadRecorder,
    captured_snapshot_id,
    validate_network_target,
)

RELIEFWEB_REPORTS_URL = "https://api.reliefweb.int/v2/reports"
_NUMBER = (
    r"(?:about\s+|approximately\s+)?"
    r"(?P<number>[0-9][0-9,]*|one|two|three|four|five|six|seven|eight|nine|ten)"
)
_NUMBER_WORDS = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}
_RELIEFWEB_DISASTERS = {
    Disaster.EARTHQUAKE: "Earthquake",
    Disaster.FLOOD: "Flood",
    Disaster.WILDFIRE: "Wild Fire",
    Disaster.LANDSLIDE: "Land Slide",
    Disaster.TROPICAL_CYCLONE: "Tropical Cyclone",
    Disaster.VOLCANIC_ERUPTION: "Volcano",
    Disaster.DROUGHT: "Drought",
}


def _report_bounds(query: DisasterQuery, now: datetime) -> tuple[datetime, datetime]:
    """Use the same inclusive UTC seconds for the request and local admission."""

    def utc_second(value: datetime) -> datetime:
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).replace(microsecond=0)

    return (
        utc_second(query.date_from or now - timedelta(days=query.time_window_days)),
        utc_second(query.date_to or now + timedelta(minutes=5)),
    )


def build_reliefweb_params(
    event: DisasterEvent,
    query: DisasterQuery,
    *,
    now: datetime,
    app_name: str,
) -> dict[str, HttpParam]:
    """Build bounded ReliefWeb scope filters for one normalized query.

    Event location is deliberately not sent as a free-text query. ReliefWeb's
    query parser treats whitespace-separated terms as required when the
    operator is ``AND``; requiring every selected-provider location token
    makes otherwise relevant country/disaster reports disappear. Event-specific
    correlation remains application-owned after retrieval.
    """
    fields = (
        "id",
        "title",
        "body",
        "url",
        "date",
        "disaster",
        "country",
        "primary_country",
        "disaster_type",
        "format",
        "source",
        "theme",
    )
    start, end = _report_bounds(query, now)
    params: dict[str, HttpParam] = {
        "appname": app_name,
        "filter[operator]": "AND",
        "filter[conditions][0][field]": "country.name",
        "filter[conditions][0][value]": query.country.canonical_name,
        "filter[conditions][1][field]": "disaster_type.name",
        "filter[conditions][1][value]": _RELIEFWEB_DISASTERS[query.disaster],
        "filter[conditions][2][field]": "date.created",
        "filter[conditions][2][value][from]": start.isoformat(),
        "filter[conditions][2][value][to]": end.isoformat(),
        "limit": 20,
        "sort[]": "date.created:desc",
    }
    for index, field in enumerate(fields):
        params[f"fields[include][{index}]"] = field
    return params


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _nested_text(value: object) -> str:
    if isinstance(value, dict):
        return _text(value.get("name")) or _text(value.get("title"))
    if isinstance(value, list):
        for item in value:
            result = _nested_text(item)
            if result:
                return result
    return ""


def _names(value: object) -> tuple[str, ...]:
    values = value if isinstance(value, list) else [value]
    names: list[str] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        name = (
            _text(item.get("longname"))
            or _text(item.get("name"))
            or _text(item.get("shortname"))
            or _text(item.get("title"))
        )
        if name:
            names.append(name)
    return tuple(dict.fromkeys(names))


def _metadata(
    fields: dict[str, object],
    narrative: str = "",
) -> tuple[
    datetime | None,
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    float | None,
]:
    """Extract only bounded event metadata from the ReliefWeb shape."""
    event_time: datetime | None = None
    event_ids: list[str] = []
    locations: list[str] = []
    countries: list[str] = []
    magnitude: float | None = None
    disasters = fields.get("disaster")
    items = disasters if isinstance(disasters, list) else [disasters]
    for item in items:
        if not isinstance(item, dict):
            continue
        identifier = _text(item.get("id"))
        if identifier:
            event_ids.append(f"reliefweb:{identifier}")
        date_value = item.get("date")
        if isinstance(date_value, dict):
            date_value = date_value.get("occurred") or date_value.get("start")
        parsed = normalize_timestamp(date_value)
        if parsed is not None:
            event_time = event_time or parsed
    for key in ("location", "primary_location", "affected_location"):
        value = fields.get(key)
        if isinstance(value, list):
            locations.extend(
                item for item in (_nested_text(entry) for entry in value) if item
            )
        else:
            value_text = _nested_text(value)
            if value_text:
                locations.append(value_text)
    for key in ("country", "primary_country", "affected_country"):
        value = fields.get(key)
        if isinstance(value, list):
            countries.extend(
                item for item in (_nested_text(entry) for entry in value) if item
            )
        else:
            value_text = _nested_text(value)
            if value_text:
                countries.append(value_text)
    magnitude_values: list[float] = []
    for expression in (
        r"(?:\bm\s*|magnitude\s*(?:of\s*)?|earthquake\s+measuring\s+)"
        r"(?P<magnitude>[0-9]+(?:\.[0-9]+)?)\b",
        r"\b(?P<magnitude>[0-9]+(?:\.[0-9]+)?)\s+earthquake\b",
        r"\b(?P<magnitude>[0-9]+(?:\.[0-9]+)?)\s+magnitude\s+earthquake\b",
    ):
        magnitude_values.extend(
            float(match.group("magnitude"))
            for match in re.finditer(expression, narrative, re.IGNORECASE)
        )
    if magnitude_values:
        magnitude = max(magnitude_values)
    return (
        event_time,
        tuple(dict.fromkeys(locations)),
        tuple(dict.fromkeys(countries)),
        tuple(dict.fromkeys(event_ids)),
        magnitude,
    )


def _find_number(text: str, expressions: tuple[str, ...]) -> str | None:
    for expression in expressions:
        match = re.search(expression, text, re.IGNORECASE)
        if match:
            value = match.group("number")
            return _NUMBER_WORDS.get(value.lower(), value.replace(",", ""))
    return None


def _make_fact(
    category: str,
    label: str,
    value: str | None,
    source: SourceReference,
    event: DisasterEvent,
    observed_at: datetime | None,
) -> ReportedFact | None:
    if value is None:
        return None
    return ReportedFact(
        category=category,
        label=label,
        value=value,
        status=FactStatus.PRELIMINARY,
        source=source,
        event_id=event.event_id,
        observed_at=observed_at,
        claim_id=category,
    )


class ReliefWebSituationAdapter(FeedAdapter):
    """Retrieve supplementary reports without treating them as official totals."""

    provider_name = "ReliefWeb"
    source_id = "reliefweb-situation-reports"
    allowed_hosts = frozenset(
        {"api.reliefweb.int", "reliefweb.int", "www.reliefweb.int"}
    )

    def __init__(
        self,
        *,
        app_name: str | None = None,
        client: httpx.AsyncClient | None = None,
        snapshot_recorder: SourcePayloadRecorder | None = None,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 1_000_000,
    ) -> None:
        self._app_name = app_name
        super().__init__(
            client=client,
            snapshot_recorder=snapshot_recorder,
            timeout_seconds=timeout_seconds,
            max_response_bytes=max_response_bytes,
        )

    @property
    def configured(self) -> bool:
        """Return whether an explicitly supplied, non-placeholder app name exists."""
        return bool(
            self._app_name
            and self._app_name.strip()
            and self._app_name.strip().lower()
            not in {
                "disaster-monitor-local",
                "change-me",
                "your-app-name",
            }
        )

    async def get_situation_reports(
        self,
        event: DisasterEvent,
        query: DisasterQuery,
        *,
        now: datetime,
    ) -> ProviderBatch[SituationReport]:
        if not self.configured:
            return ProviderBatch(records=())
        assert self._app_name is not None
        params = build_reliefweb_params(event, query, now=now, app_name=self._app_name)
        capture = self._capture(
            parameters={
                "country": query.country.alpha3_code,
                "disaster": query.disaster.value,
                "event": event.event_id,
            },
            rights_id="reliefweb-api-partner-rights-2026-08",
            retrieved_at=now,
        )
        payload = await self._get_json(
            RELIEFWEB_REPORTS_URL,
            params=params,
            capture=capture,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise DisasterProviderResponseError(
                "The ReliefWeb response had no report list."
            )
        reports: list[SituationReport] = []
        malformed = False
        minimum_date, maximum_date = _report_bounds(query, now)
        for item in payload["data"]:
            if not isinstance(item, dict) or not isinstance(item.get("fields"), dict):
                malformed = True
                continue
            fields = item["fields"]
            title = _text(fields.get("title"))
            url = _text(fields.get("url"))
            if not title or not url or not url.startswith("https://"):
                malformed = True
                continue
            try:
                validate_network_target(url, self.allowed_hosts)
            except DisasterProviderResponseError:
                malformed = True
                continue
            published_at = normalize_timestamp(
                fields.get("date", {}).get("created")
                if isinstance(fields.get("date"), dict)
                else None
            )
            if published_at is None:
                malformed = True
                continue
            if not minimum_date <= published_at <= maximum_date:
                continue
            updated_at = normalize_timestamp(
                fields.get("date", {}).get("changed")
                if isinstance(fields.get("date"), dict)
                else None
            )
            source = SourceReference(
                source_id=self.source_id,
                publisher="ReliefWeb",
                title=title,
                canonical_url=url,
                published_at=published_at,
                updated_at=updated_at,
                retrieved_at=now,
                authority=SourceAuthority.HUMANITARIAN_AGGREGATOR,
                snapshot_id=captured_snapshot_id(capture),
            )
            raw_body = fields.get("body") or ""
            if not raw_body:
                malformed = True
            narrative = sanitize_provider_text(html.unescape(_text(raw_body)))
            facts = self._extract_facts(narrative, source, event, published_at)
            (
                reported_event_time,
                locations,
                countries,
                provider_event_ids,
                magnitude,
            ) = _metadata(fields, narrative)
            provider_report_id = _text(item.get("id")) or _text(fields.get("id"))
            report_id = (
                f"reliefweb:{provider_report_id}" if provider_report_id else None
            )
            revision_identity = sha256(
                f"{report_id or url}|{updated_at or published_at or now}".encode()
            ).hexdigest()[:24]
            chronology = tuple(
                dict.fromkeys(
                    value for value in (published_at, updated_at) if value is not None
                )
            )
            report = SituationReport(
                source=source,
                narrative=narrative,
                facts=tuple(facts),
                reported_event_time=reported_event_time,
                locations=locations,
                countries=countries,
                disaster=query.disaster,
                measurements=(
                    (
                        EventMeasurement(
                            MeasurementKind.MAGNITUDE,
                            magnitude,
                            source=source,
                        ),
                    )
                    if magnitude is not None
                    else ()
                ),
                provider_event_ids=provider_event_ids,
                report_id=report_id,
                revision_id=f"reliefweb-revision:{revision_identity}",
                themes=_names(fields.get("theme")),
                organizations=_names(fields.get("source")),
                publication_chronology=chronology,
                stale=now - source.effective_at > timedelta(days=14),
            )
            reports.append(report)
        issues: tuple[ProviderIssue, ...] = ()
        if malformed and reports:
            issues = (
                ProviderIssue(
                    self.provider_name,
                    f"{self.provider_name}: Some reports had unusable fields.",
                    reason_code="invalid_record",
                ),
            )
        elif malformed:
            issues = (
                ProviderIssue(
                    self.provider_name,
                    f"{self.provider_name}: Required report fields were missing.",
                    reason_code="invalid_payload",
                ),
            )
        elif not reports:
            issues = (
                ProviderIssue(
                    self.provider_name,
                    f"{self.provider_name}: No report matched the bounded window; "
                    "this is not evidence of no impact.",
                    reason_code="empty_result",
                ),
            )
        return ProviderBatch(records=tuple(reports), issues=issues)

    @staticmethod
    def _extract_facts(
        narrative: str,
        source: SourceReference,
        event: DisasterEvent,
        observed_at: datetime | None,
    ) -> list[ReportedFact]:
        facts: list[ReportedFact] = []
        patterns: tuple[tuple[str, str, tuple[str, ...]], ...] = (
            (
                "fatalities",
                "Fatalities",
                (
                    rf"{_NUMBER}\s+(?:people\s+)?(?:were\s+)?"
                    r"(?:killed|dead|reported dead|fatalities)",
                ),
            ),
            (
                "injuries",
                "Injuries",
                (rf"{_NUMBER}\s+(?:people\s+)?(?:were\s+)?injured",),
            ),
            (
                "missing",
                "Missing people",
                (rf"{_NUMBER}\s+(?:people\s+)?(?:are\s+)?missing",),
            ),
            (
                "evacuations",
                "Evacuations",
                (rf"{_NUMBER}\s+(?:people\s+)?(?:were\s+)?evacuated",),
            ),
            (
                "buildings",
                "Buildings damaged or destroyed",
                (
                    rf"{_NUMBER}\s+(?:buildings|homes|houses)\s+(?:were\s+)?(?:damaged|destroyed)",
                ),
            ),
        )
        for category, label, expressions in patterns:
            fact = _make_fact(
                category,
                label,
                _find_number(narrative, expressions),
                source,
                event,
                observed_at,
            )
            if fact is not None:
                facts.append(fact)
        if re.search(
            r"\b(?:roads?|rail|airport|port|utility|power|communications?)\b.*\b(?:closed|blocked|disrupted|cut)",
            narrative,
            re.I,
        ):
            facts.append(
                ReportedFact(
                    category="utilities",
                    label="Infrastructure disruption",
                    value="Disruption reported in the source narrative",
                    status=FactStatus.PRELIMINARY,
                    source=source,
                    event_id=event.event_id,
                    observed_at=observed_at,
                    claim_id="utilities",
                )
            )
        if re.search(
            r"\b(?:rescue|search and rescue|emergency|government|authorit)",
            narrative,
            re.I,
        ):
            facts.append(
                ReportedFact(
                    category="response",
                    label="Emergency or government response",
                    value="Response action reported in the source narrative",
                    status=FactStatus.PRELIMINARY,
                    source=source,
                    event_id=event.event_id,
                    observed_at=observed_at,
                    claim_id="response",
                )
            )
        if re.search(
            r"\bno\s+(?:significant\s+)?damage\s+(?:reported|found)\b",
            narrative,
            re.I,
        ):
            facts.append(
                ReportedFact(
                    category="damage_status",
                    label="Damage status",
                    value="No damage reported in this source",
                    status=FactStatus.CONFIRMED,
                    source=source,
                    event_id=event.event_id,
                    observed_at=observed_at,
                    claim_id="damage_status",
                )
            )
        return facts
