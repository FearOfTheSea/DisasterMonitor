"""Quarter-hour GKG themes select publisher leads, never establish event facts."""

import html
import io
import re
import zipfile
import zlib
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.ports.provider_text import has_unstorable_text
from disaster_monitor.domain.collection import (
    CollectionProviderError,
)
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.news.gdelt_index import (
    GdeltIndexProvider,
    archive_publisher,
)

_THEMES = {
    "earthquake": ("EARTHQUAKE", "EARTHQUAKES"),
    "flood": ("FLOOD", "FLOODS", "FLOODING", "FLOODED"),
    "wildfire": ("WILDFIRE", "WILDFIRES", "FOREST_FIRE", "FOREST_FIRES"),
    "landslide": ("LANDSLIDE", "LANDSLIDES", "MUDSLIDE", "MUDSLIDES"),
    "tropical cyclone": (
        "CYCLONE",
        "CYCLONES",
        "HURRICANE",
        "HURRICANES",
        "TYPHOON",
        "TYPHOONS",
    ),
    "volcanic eruption": ("VOLCANO", "VOLCANOES", "VOLCANIC", "ERUPTION", "ERUPTIONS"),
    "drought": ("DROUGHT", "DROUGHTS"),
}
_HAZARD_THEMES = {
    "NATURAL_DISASTER_" + theme: hazard
    for hazard, themes in _THEMES.items()
    for theme in themes
}
_TITLE = re.compile(r"<PAGE_TITLE>([^\r\n]{1,12000}?)</PAGE_TITLE>")
_NOTICE = (
    "GDELT GKG archive: body-derived themes and native titles select leads only. "
    "Index metadata never establishes publisher publication, onset, casualties, "
    "location or photographs. Publisher retrieval determines eligibility. "
    "Continuation checks both language streams at quarter-hour resolution. "
    "The newest fifteen minutes, missing files and unrecognized themes remain "
    "coverage gaps; cold historical scans require thousands of archive requests."
)


class GdeltGkgCollectionProvider(GdeltIndexProvider):
    source_id = "gdelt-gkg-discovery"
    index_availability_delay = timedelta(minutes=15)
    queries = ("english-body-themes", "translated-body-themes")
    endpoint = "https://data.gdeltproject.org/gdeltv2/"

    _step = timedelta(minutes=15)
    _notice = _NOTICE
    _missing_notice = (
        "GDELT GKG HTTP404: a requested archive file was unavailable. "
        "Journal request bounds retain this gap; "
        "it is not absence of reporting."
    )
    _invalid_notice = "GDELT GKG excluded {} unusable metadata rows."
    _cursor_error = "GKG continuation is invalid."
    _default_timeout = 30
    _default_decoded_bytes = 128_000_000
    _decoded_limit = 128_000_000
    _download_limit = 16_000_000

    def _floor(self, stamp: datetime) -> datetime:
        stamp = stamp.astimezone(UTC).replace(second=0, microsecond=0)
        return stamp - timedelta(minutes=stamp.minute % 15)

    def _filename(self, stamp: str, query: str) -> str:
        suffix = ".translation.gkg.csv" if query == self.queries[1] else ".gkg.csv"
        return stamp + suffix + ".zip"

    def _leads(
        self, body: bytes, stamp: datetime, filename: str, url: str
    ) -> tuple[tuple[NewsFeedItem, ...], int]:
        member = filename.removesuffix(".zip")
        leads: dict[str, NewsFeedItem] = {}
        invalid = 0
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                infos = archive.infolist()
                if (
                    len(infos) != 1
                    or infos[0].filename != member
                    or infos[0].flag_bits & 1
                    or not 0 < infos[0].file_size <= self._maximum_decoded_bytes
                ):
                    raise ValueError("Unbounded or unexpected archive member")
                decoded = 0
                rows = 0
                valid_rows = 0
                with archive.open(infos[0]) as stream:
                    while line := stream.readline(1_000_001):
                        decoded += len(line)
                        rows += 1
                        if (
                            len(line) > 1_000_000
                            or decoded > self._maximum_decoded_bytes
                            or rows > 25_000
                        ):
                            raise ValueError("Archive row or decoded bound exceeded")
                        try:
                            fields = line.decode("utf8").rstrip("\r\n").split("\t")
                        except UnicodeError:
                            invalid += 1
                            continue
                        if len(fields) != 27:
                            invalid += 1
                            continue
                        valid_rows += 1
                        if fields[2] != "1":
                            continue
                        hint = _hazard_hint(fields[7])
                        if not hint:
                            continue
                        lead = _lead(fields, stamp, url, hint)
                        if lead:
                            leads.setdefault(lead.canonical_url, lead)
                        else:
                            invalid += 1
                if not valid_rows:
                    raise ValueError("Archive has no valid UTF8 schema rows")
        except (
            ValueError,
            zlib.error,
            OSError,
            EOFError,
            zipfile.BadZipFile,
            RuntimeError,
        ) as error:
            raise CollectionProviderError(
                "invalid_response",
                "GDELT GKG archive is malformed or exceeds its bounds.",
            ) from error
        return tuple(leads.values()), invalid


def _hazard_hint(value: str) -> str | None:
    themes = set(value.split(";"))
    hazards = {_HAZARD_THEMES[t] for t in themes if t in _HAZARD_THEMES}
    if not hazards:
        return None
    hint = " ".join(sorted(hazards))
    if themes & {"KILL", "CRISISLEX_T03_DEAD"}:
        hint += "; death-related index theme (unverified)"
    return hint


def _lead(
    fields: list[str], stamp: datetime, archive_url: str, hint: str
) -> NewsFeedItem | None:
    title_match = _TITLE.search(fields[26])
    title = " ".join(html.unescape(title_match[1]).split()) if title_match else ""
    url = fields[4]
    host = archive_publisher(url)
    name = stamp.strftime("%Y%m%d%H%M%S")
    if (
        not 0 < len(title) <= 2000
        or has_unstorable_text(title)
        or not host
        or len(url) > 4096
        or fields[1] != name
        or not re.fullmatch(name + r"-T?\d{1,12}", fields[0])
    ):
        return None
    return NewsFeedItem(
        external_id=f"{archive_url}#{fields[0]}",
        publisher=host,
        title=title,
        canonical_url=url,
        published_at=None,
        updated_at=None,
        indexed_at=stamp,
        discovery_hint=hint,
        search_title=title[:300],
    )
