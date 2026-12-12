from __future__ import annotations

import asyncio
import io
import json
import tarfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from disaster_monitor.application.ports.geography import (
    CountryCatalogUpdateState,
    CountryCatalogUpdateStatus,
    CountryCatalogUpdateTrigger,
)
from disaster_monitor.infrastructure.geography.country_catalog_updates import (
    AutonomousCountryCatalogUpdater,
    CountryCatalogAutomation,
    CountryCatalogSourceSnapshot,
    VersionedCountryCatalogStore,
    build_country_catalog_payload,
    next_country_catalog_update_at,
)
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)

NOW = datetime(2026, 8, 15, 8, tzinfo=UTC)


def test_direction_abbreviation_does_not_override_country_mention() -> None:
    catalog = StaticCountryCatalog()
    catalog.activate_payload(
        {
            "metadata": {},
            "countries": [
                {
                    "alpha3": "NER",
                    "name": "Niger",
                    "aliases": ["NE"],
                    "bounds": [0, 20, 0, 20],
                    "polygons": [],
                },
                {
                    "alpha3": "IDN",
                    "name": "Indonesia",
                    "aliases": ["ID"],
                    "bounds": [-11, 6, 95, 141],
                    "polygons": [],
                },
            ],
        }
    )

    assert tuple(
        country.alpha3_code
        for country in catalog.find_mentions("63 km NE of Ruteng, Indonesia")
    ) == ("IDN",)
    assert tuple(
        country.alpha3_code
        for country in catalog.find_mentions("Latest earthquake in NE")
    ) == ("NER",)


def test_gdacs_event_type_code_does_not_create_a_country_mention() -> None:
    catalog = StaticCountryCatalog()
    catalog.activate_payload(
        {
            "metadata": {},
            "countries": [
                {
                    "alpha3": "AGO",
                    "name": "Angola",
                    "aliases": ["AO"],
                    "bounds": [-19, -4, 11, 24],
                    "polygons": [],
                },
                {
                    "alpha3": "WLF",
                    "name": "Wallis and Futuna Islands",
                    "aliases": ["WF"],
                    "bounds": [-15, -13, -179, -175],
                    "polygons": [],
                },
            ],
        }
    )

    assert tuple(
        country.alpha3_code
        for country in catalog.find_mentions("Forest fire in Angola (GDACS WF 1032415)")
    ) == ("AGO",)
    assert tuple(
        country.alpha3_code for country in catalog.find_mentions("Wildfire in WF")
    ) == ("WLF",)


class FakeSource:
    def __init__(self, snapshot: CountryCatalogSourceSnapshot) -> None:
        self.snapshot = snapshot
        self.closed = False

    async def fetch(self) -> CountryCatalogSourceSnapshot:
        return self.snapshot

    async def aclose(self) -> None:
        self.closed = True


class FakeUpdater:
    def __init__(self) -> None:
        self.calls: list[CountryCatalogUpdateTrigger] = []
        self.current = CountryCatalogUpdateStatus(
            CountryCatalogUpdateState.NEVER_RUN,
            "1.0.0",
            3,
            True,
        )

    def status(self) -> CountryCatalogUpdateStatus:
        return self.current

    async def update(
        self, trigger: CountryCatalogUpdateTrigger
    ) -> CountryCatalogUpdateStatus:
        self.calls.append(trigger)
        self.current = CountryCatalogUpdateStatus(
            CountryCatalogUpdateState.UPDATED,
            "2.0.0",
            242,
            True,
            trigger=trigger,
            last_attempt_at=NOW,
            last_success_at=NOW,
        )
        return self.current

    async def aclose(self) -> None:
        return None


def _feature(alpha3: str, alpha2: str, name: str, offset: int) -> dict[str, object]:
    longitude = float(offset * 2)
    return {
        "type": "Feature",
        "properties": {
            "ISO_A3_EH": alpha3,
            "ISO_A3": alpha3,
            "ADM0_A3": alpha3,
            "ISO_A2_EH": alpha2,
            "NAME_LONG": name,
            "ADMIN": name,
            "NAME_ES": f"{name} ES",
            "LABEL_X": longitude + 0.5,
            "LABEL_Y": 0.5,
        },
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [
                    [longitude, 0.0],
                    [longitude + 1.0, 0.0],
                    [longitude + 1.0, 1.0],
                    [longitude, 1.0],
                    [longitude, 0.0],
                ]
            ],
        },
    }


def _tzdata() -> bytes:
    codes = [
        f"{first}{second}"
        for first in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        for second in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    ]
    required = {"FR", "JP", "TR", "US", "VE", "VN"}
    selected = sorted(required | set(codes[:200]))
    zone_lines = [f"{code}\t+0000+00000\tEtc/{code}" for code in selected]
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, content in (
            ("version", b"2026b\n"),
            ("zone.tab", ("\n".join(zone_lines) + "\n").encode()),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return output.getvalue()


def _snapshot() -> CountryCatalogSourceSnapshot:
    countries = (
        ("FRA", "FR", "France"),
        ("JPN", "JP", "Japan"),
        ("TUR", "TR", "Türkiye"),
        ("USA", "US", "United States"),
        ("VEN", "VE", "Venezuela"),
        ("VNM", "VN", "Vietnam"),
    )
    geography = {
        "type": "FeatureCollection",
        "features": [
            _feature(alpha3, alpha2, name, index)
            for index, (alpha3, alpha2, name) in enumerate(countries)
        ],
    }
    return CountryCatalogSourceSnapshot(
        natural_earth_version="v5.1.2",
        natural_earth_revision="a" * 40,
        natural_earth_published_at="2026-05-13T23:24:00Z",
        natural_earth_url=(
            "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/"
            f"{'a' * 40}/geojson/ne_50m_admin_0_countries.geojson"
        ),
        natural_earth_bytes=json.dumps(geography).encode(),
        tzdata_url="https://data.iana.org/time-zones/tzdata-latest.tar.gz",
        tzdata_bytes=_tzdata(),
    )


def test_generator_builds_deterministic_global_metadata() -> None:
    snapshot = _snapshot()

    first = build_country_catalog_payload(snapshot, minimum_country_count=6)
    second = build_country_catalog_payload(snapshot, minimum_country_count=6)

    assert first == second
    assert first["metadata"]["country_count"] == 6  # type: ignore[index]
    countries = {item["alpha3"]: item for item in first["countries"]}  # type: ignore[index]
    assert countries["JPN"]["timezone"] == "Etc/JP"
    assert countries["USA"]["timezone"] == "Etc/US"
    assert "United States ES" in countries["USA"]["aliases"]
    assert countries["JPN"]["polygons"]


def test_generator_keeps_dependencies_distinct_from_shared_iso_view() -> None:
    snapshot = _snapshot()
    geography = json.loads(snapshot.natural_earth_bytes)
    geography["features"].append(_feature("AUS", "AU", "Australia", 10))
    dependency = _feature("AUS", "AU", "Indian Ocean Territories", 11)
    dependency["properties"]["ISO_A3"] = "-99"  # type: ignore[index]
    dependency["properties"]["ADM0_A3"] = "IOA"  # type: ignore[index]
    geography["features"].append(dependency)

    payload = build_country_catalog_payload(
        replace(snapshot, natural_earth_bytes=json.dumps(geography).encode()),
        minimum_country_count=6,
    )

    codes = {item["alpha3"] for item in payload["countries"]}  # type: ignore[index]
    assert {"AUS", "IOA"}.issubset(codes)


@pytest.mark.asyncio
async def test_update_promotes_once_and_retains_last_good_on_failure(
    tmp_path: Path,
) -> None:
    catalog = StaticCountryCatalog(tmp_path)
    source = FakeSource(_snapshot())
    updater = AutonomousCountryCatalogUpdater(
        catalog=catalog,
        store=VersionedCountryCatalogStore(tmp_path, catalog),
        source=source,
        automatic_updates_enabled=True,
        clock=lambda: NOW,
        minimum_country_count=6,
    )

    promoted = await updater.update(CountryCatalogUpdateTrigger.SCRIPT)
    unchanged = await updater.update(CountryCatalogUpdateTrigger.MANUAL)
    source.snapshot = replace(source.snapshot, natural_earth_bytes=b"{}")
    failed = await updater.update(CountryCatalogUpdateTrigger.SCHEDULED)

    assert promoted.state == CountryCatalogUpdateState.UPDATED
    assert unchanged.state == CountryCatalogUpdateState.UNCHANGED
    assert failed.state == CountryCatalogUpdateState.FAILED
    assert failed.active_version == promoted.active_version
    assert catalog.get_by_alpha3("USA") is not None
    assert len(catalog.countries()) == 6
    assert (tmp_path / "active.json").is_file()


@pytest.mark.asyncio
async def test_update_holds_lease_until_terminal_status_is_written(
    tmp_path: Path,
) -> None:
    class TrackedStore(VersionedCountryCatalogStore):
        def write_status(self, status):
            assert self.lock_path.is_file()
            super().write_status(status)

    catalog = StaticCountryCatalog(tmp_path)
    store = TrackedStore(tmp_path, catalog)
    updater = AutonomousCountryCatalogUpdater(
        catalog=catalog,
        store=store,
        source=FakeSource(_snapshot()),
        automatic_updates_enabled=True,
        clock=lambda: NOW,
        minimum_country_count=6,
    )

    completed = await updater.update(CountryCatalogUpdateTrigger.SCRIPT)

    assert completed.state == CountryCatalogUpdateState.UPDATED
    assert updater.status() == completed
    assert not store.lock_path.exists()


@pytest.mark.asyncio
async def test_interrupted_update_records_failure_and_allows_retry(
    tmp_path: Path,
) -> None:
    started = asyncio.Event()

    class InterruptibleSource(FakeSource):
        async def fetch(self) -> CountryCatalogSourceSnapshot:
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return self.snapshot

    catalog = StaticCountryCatalog(tmp_path)
    store = VersionedCountryCatalogStore(tmp_path, catalog)
    updater = AutonomousCountryCatalogUpdater(
        catalog=catalog,
        store=store,
        source=InterruptibleSource(_snapshot()),
        automatic_updates_enabled=True,
        clock=lambda: NOW,
        minimum_country_count=6,
    )

    pending = asyncio.create_task(updater.update(CountryCatalogUpdateTrigger.MANUAL))
    await asyncio.wait_for(started.wait(), timeout=5)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    interrupted = updater.status()
    assert interrupted.state == CountryCatalogUpdateState.FAILED
    assert interrupted.failure_code == "update_interrupted"
    assert interrupted.active_version == "1.2.0"
    assert not store.lock_path.exists()
    retried = await updater.update(CountryCatalogUpdateTrigger.MANUAL)
    assert retried.state == CountryCatalogUpdateState.UPDATED


@pytest.mark.asyncio
async def test_manual_request_reports_existing_lease_before_running_status_is_written(
    tmp_path: Path,
) -> None:
    catalog = StaticCountryCatalog(tmp_path)
    store = VersionedCountryCatalogStore(tmp_path, catalog)
    automation = CountryCatalogAutomation(
        AutonomousCountryCatalogUpdater(
            catalog=catalog,
            store=store,
            source=FakeSource(_snapshot()),
            automatic_updates_enabled=False,
            clock=lambda: NOW,
            minimum_country_count=6,
        ),
        automatic_updates_enabled=False,
        retry_interval=timedelta(hours=6),
        clock=lambda: NOW,
    )
    assert store.acquire_lease(NOW)
    try:
        result = await automation.request_update(CountryCatalogUpdateTrigger.MANUAL)
        assert result.state == CountryCatalogUpdateState.RUNNING
        assert automation.status().state == CountryCatalogUpdateState.NEVER_RUN
    finally:
        store.release_lease()
        await automation.aclose()


def test_monthly_schedule_catches_up_and_retries_failures() -> None:
    base = CountryCatalogUpdateStatus(
        CountryCatalogUpdateState.NEVER_RUN,
        "1.0.0",
        3,
        True,
    )
    assert next_country_catalog_update_at(
        base, now=NOW, retry_interval=timedelta(hours=6)
    ) == datetime(2026, 8, 1, tzinfo=UTC)

    failed = CountryCatalogUpdateStatus(
        CountryCatalogUpdateState.FAILED,
        "1.0.0",
        3,
        True,
        last_attempt_at=NOW,
    )
    assert next_country_catalog_update_at(
        failed, now=NOW, retry_interval=timedelta(hours=6)
    ) == NOW + timedelta(hours=6)

    succeeded = CountryCatalogUpdateStatus(
        CountryCatalogUpdateState.UPDATED,
        "2.0.0",
        242,
        True,
        last_success_at=NOW,
    )
    assert next_country_catalog_update_at(
        succeeded, now=NOW, retry_interval=timedelta(hours=6)
    ) == datetime(2026, 9, 1, tzinfo=UTC)


def test_invalid_active_catalog_falls_back_to_packaged_metadata(tmp_path: Path) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "active.json").write_text(
        '{"metadata":{"version":"broken"},"countries":[]}', encoding="utf-8"
    )

    catalog = StaticCountryCatalog(tmp_path)

    assert catalog.metadata["version"] == "1.2.0"
    assert [country.alpha3_code for country in catalog.countries()] == [
        "JPN",
        "VNM",
        "VEN",
        "USA",
        "GEO",
        "IDN",
    ]


def test_short_country_codes_do_not_capture_ordinary_lowercase_words() -> None:
    catalog = StaticCountryCatalog()
    catalog.activate_payload(
        {
            "metadata": {"version": "collision-test"},
            "countries": [
                {
                    "alpha3": "CAN",
                    "name": "Canada",
                    "aliases": ["CA"],
                    "timezone": "America/Toronto",
                    "bounds": [41.0, 84.0, -141.0, -52.0],
                    "polygons": [],
                },
                {
                    "alpha3": "ARE",
                    "name": "United Arab Emirates",
                    "aliases": ["AE", "UAE"],
                    "timezone": "Asia/Dubai",
                    "bounds": [22.0, 27.0, 51.0, 57.0],
                    "polygons": [],
                },
                {
                    "alpha3": "THA",
                    "name": "Thailand",
                    "aliases": ["TH"],
                    "timezone": "Asia/Bangkok",
                    "bounds": [5.5, 20.5, 97.3, 105.7],
                    "polygons": [],
                },
                {
                    "alpha3": "VNM",
                    "name": "Vietnam",
                    "aliases": ["VN"],
                    "timezone": "Asia/Ho_Chi_Minh",
                    "bounds": [8.0, 24.0, 102.0, 110.0],
                    "polygons": [],
                },
            ],
        }
    )

    assert [
        country.alpha3_code
        for country in catalog.find_mentions(
            "Can you tell me what the latest earthquakes are in Vietnam?"
        )
    ] == ["VNM"]
    assert [
        country.alpha3_code
        for country in catalog.find_mentions(
            "What are the latest earthquakes in Thailand?"
        )
    ] == ["THA"]
    assert [
        country.alpha3_code
        for country in catalog.find_mentions("Latest earthquake in CAN")
    ] == ["CAN"]


@pytest.mark.asyncio
async def test_automation_runs_a_due_monthly_update_without_intervention() -> None:
    updater = FakeUpdater()
    automation = CountryCatalogAutomation(  # type: ignore[arg-type]
        updater,
        automatic_updates_enabled=True,
        retry_interval=timedelta(hours=6),
        clock=lambda: NOW,
    )

    await automation.start()
    for _ in range(20):
        if updater.calls:
            break
        await asyncio.sleep(0)
    await automation.aclose()

    assert updater.calls == [CountryCatalogUpdateTrigger.SCHEDULED]
