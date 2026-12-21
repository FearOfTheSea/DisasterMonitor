"""Source-supported occurrence clocks and temporal account boundaries, without I/O."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from disaster_monitor.domain.event_mentions import MentionTime
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.domain.hazards.news_classification import disasters_in_text
from disaster_monitor.domain.mention_occurrence import (
    date_is_occurrence,
    has_distinct_occurrence,
    has_later_physical_occurrence,
    occurrence_role,
    occurrence_years,
)
from disaster_monitor.domain.reported_number_wording import REPORTED_NUMBER

_MONTHS = (
    "January February March April May June July August September "
    "October November December"
).split()


MONTH_WORDING = (
    "|".join(
        name + ("|" + name[:3] + r"\.?" if len(name) > 3 else "") for name in _MONTHS
    )
    + r"|Sept\.?"
)

_SPANISH_MONTHS = (
    "enero febrero marzo abril mayo junio julio agosto septiembre "
    "octubre noviembre diciembre"
).split()
_SPANISH_MONTH_NUMBER = {
    month: number for number, month in enumerate(_SPANISH_MONTHS, 1)
}
_SPANISH_MONTH_NUMBER["setiembre"] = 9
_SPANISH_MONTH_WORDING = "|".join(_SPANISH_MONTH_NUMBER)
_MONTH_PERIOD = re.compile(
    rf"\b(?:(?P<english>{MONTH_WORDING})\s+|"
    rf"(?P<spanish>{_SPANISH_MONTH_WORDING})\s+de\s+)"
    r"(?P<year>(?:19|20)\d{2})\b",
    re.I,
)


_DAY_OR_RANGE = (
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
    r"(?:(?:[-–]|\s+to\s+)(?P<last>\d{1,2})(?:st|nd|rd|th)?)?"
)
_OPTIONAL_YEAR = r"(?:,?\s+(?P<year>(?:19|20)\d{2}))?(?!\w)"
DAY_MONTH_DATE = re.compile(
    rf"\b{_DAY_OR_RANGE}\s+(?P<month>{MONTH_WORDING}){_OPTIONAL_YEAR}", re.I
)
MONTH_DAY_DATE = re.compile(
    rf"\b(?P<month>{MONTH_WORDING})\s+{_DAY_OR_RANGE}{_OPTIONAL_YEAR}", re.I
)


WEEKDAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()


WEEKDAY_WORDING = re.compile(r"\b(" + "|".join(WEEKDAYS) + r")\b", re.I)

_EARLIER_PERIOD = re.compile(
    rf"\b(?P<period>(?:last|previous)\s+(?:{MONTH_WORDING}|"
    r"year|summer|winter|spring|autumn|fall))\s*,",
    re.I,
)
_LATER_CLOCK = re.compile(
    rf"^(?:yesterday\b|today\b|this\s+morning\b|last\s+night\b|"
    rf"(?:on\s+)?(?:{'|'.join(WEEKDAYS)}|\d{{1,2}}\s+(?:{MONTH_WORDING})|"
    rf"(?:{MONTH_WORDING})\s+\d{{1,2}})\b)",
    re.I,
)
_SPANISH_PERIOD_QUANTITY = (
    r"(?:\d+|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|"
    r"diez|once|doce|varios|varias|algunos|algunas|pocos|pocas)"
)
_RELATIVE_EARLIER = re.compile(
    rf"^[\"'“‘«]?\s*(?P<period>"
    rf"(?:only\s+|just\s+)?(?:{REPORTED_NUMBER})\s+"
    r"(?:days?|weeks?|months?|years?)\s+(?:ago|earlier|before)"
    rf"|hace\s+(?:(?:apenas|solo|sólo|tan\s+solo)\s+)?{_SPANISH_PERIOD_QUANTITY}\s+"
    r"(?:días?|semanas?|mes(?:es)?|años?))\b",
    re.I,
)
_OTHER_ACCIDENT = re.compile(
    r"\b(?:another|separate|different)\s+(?:[\w.-]+\s+){0,2}"
    r"(?:accident|incident|disaster)\b|"
    r"\b(?:otr[oa]s?|distint[oa]s?|diferentes?)\s+(?:[\w.-]+\s+){0,2}"
    r"(?:accidentes?|sucesos?|desastres?|eventos?|derrumbes?|deslizamientos?|"
    r"inundaci(?:ón|ones)|terremotos?|incendios?|sequías?|erupci(?:ón|ones)|"
    r"hurac(?:án|anes)|tif(?:ón|ones)|cicl(?:ón|ones))\b",
    re.I,
)
_NEARBY_EARLIER_OCCURRENCE = re.compile(
    r"^(?:(?:el|este|ese)\s+(?:incidente|suceso|evento)|"
    r"(?:el|este|ese)\s+(?:deslave|deslizamiento))\s+"
    r"(?:ocurri[oó]|se produjo|tuvo lugar)\s+a\s+(?:solo\s+)?"
    rf"{_SPANISH_PERIOD_QUANTITY}\s+(?:kil[oó]metros?|metros?)\s+del\s+lugar\s+"
    rf"donde,?\s+(?P<earlier>en\s+(?:{_SPANISH_MONTH_WORDING})\s+de\s+"
    r"(?:19|20)\d{2}\b[^.!?;]*)[.!?]?$",
    re.I,
)


def _distinct_earlier_period(text: str) -> str | None:
    """A past clock alone cannot detach recovery or another victim of this event."""
    period = _RELATIVE_EARLIER.match(text)
    if (
        period is not None
        and (has_distinct_occurrence(text) or _OTHER_ACCIDENT.search(text))
        and occurrence_role(text) != "forecast"
    ):
        return period["period"]
    return None


@dataclass(frozen=True, slots=True)
class OccurrenceAccount:
    text: str
    separate: bool = False
    historical: bool = False
    period_wording: str | None = None


def separate_earlier_occurrence(text: str) -> tuple[OccurrenceAccount, ...]:
    """Keep a leading earlier event apart from an explicitly later physical event.

    Every part is an unchanged source span. Recovery work, statements and response
    clocks alone do not establish another physical event. Relative earlier periods
    remain wording rather than acquiring an assumed year or exact onset.
    """
    earlier_period = _distinct_earlier_period(text)
    if earlier_period is not None:
        # An untyped different accident cannot inherit the previous hazard.
        # Typed older hazards keep their own account and literal relative clock.
        return (OccurrenceAccount(text, True, True, earlier_period),)
    nearby = _NEARBY_EARLIER_OCCURRENCE.fullmatch(text)
    if nearby and occurrence_role(nearby["earlier"]) == "reported":
        # The introductory occurrence and distance only refer to the current
        # incident. The clause after "donde" supplies the older physical account.
        earlier = text[nearby.start("earlier") :]
        return (OccurrenceAccount(earlier, separate=True, historical=True),)
    if re.match(r"^[\"'“‘]?\s*(?:After|Following)\b", text, re.I):
        for period in _EARLIER_PERIOD.finditer(text):
            earlier, later = text[: period.end()], text[period.end() :].strip()
            clock = _LATER_CLOCK.match(later)
            if (
                disasters_in_text(earlier)
                and occurrence_role(earlier) != "forecast"
                and clock is not None
                and date_is_occurrence(later, clock.start(), clock.end())
                and has_later_physical_occurrence(later)
            ):
                dates = [
                    m
                    for pattern in (DAY_MONTH_DATE, MONTH_DAY_DATE)
                    for m in pattern.finditer(earlier)
                    if date_is_occurrence(earlier, m.start(), m.end())
                ]
                wording = (
                    earlier[min(m.start() for m in dates) : period.end("period")]
                    if dates
                    else period["period"]
                )
                return (
                    OccurrenceAccount(earlier, True, True, wording),
                    OccurrenceAccount(later, True),
                )
    return (OccurrenceAccount(text),)


def _unresolved_period(text: str, matches: list[re.Match[str]]) -> MentionTime:
    return MentionTime(
        text[min(m.start() for m in matches) : max(m.end() for m in matches)]
    )


def _month_period(text: str) -> MentionTime | None:
    full_dates = [
        m.span() for p in (DAY_MONTH_DATE, MONTH_DAY_DATE) for m in p.finditer(text)
    ]
    matches = [
        match
        for match in _MONTH_PERIOD.finditer(text)
        if not any(
            start <= match.start() and match.end() <= end for start, end in full_dates
        )
        and date_is_occurrence(text, match.start(), match.end())
    ]
    if not matches:
        return None
    if len({m[0].casefold() for m in matches}) > 1:
        return _unresolved_period(text, matches)
    match = matches[0]
    year = int(match["year"])
    month = (
        _SPANISH_MONTH_NUMBER[match["spanish"].casefold()]
        if match["spanish"]
        else next(
            i + 1
            for i, name in enumerate(_MONTHS)
            if name[:3].casefold() == match["english"][:3].casefold()
        )
    )
    return MentionTime(
        match[0],
        datetime(year, month, 1, tzinfo=UTC),
        datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC),
        "range",
    )


def _publication_reference(source: SourceReference) -> datetime | None:
    # Placeholder timestamps cannot anchor a weekday or supply a missing year.
    publication = source.published_at
    if (
        source.publication_precision == "unknown"
        or publication is None
        or publication.year in (datetime.min.year, datetime.max.year)
    ):
        return None
    return publication


_MONTH = rf"(?:{MONTH_WORDING})"
_DAY_RANGE = r"\d{1,2}\s*(?:[-–—]|to)\s*\d{1,2}"
_TRAILING_MONTH = rf"(?:\s+{_MONTH}|/(?:0?[1-9]|1[0-2]))"
_MULTIPLE_PERIODS = re.compile(
    rf"\b(?:{_MONTH}\s+{_DAY_RANGE}\s*(?:and|&|,)\s*(?:{_MONTH}\s+)?{_DAY_RANGE}"
    rf"|{_DAY_RANGE}{_TRAILING_MONTH}?\s*(?:and|và|&|,)\s*{_DAY_RANGE}{_TRAILING_MONTH})\b",
    re.I,
)


def is_retrospective(text: str) -> bool:
    return bool(
        re.search(r"\b(?:retrospectives?|looking back at)\b", text, re.I)
        or (_MULTIPLE_PERIODS.search(text) and occurrence_role(text) != "forecast")
    )


def historical_occurrence(text: str, source: SourceReference) -> bool:
    publication = _publication_reference(source)
    if is_retrospective(text) or _distinct_earlier_period(text) is not None:
        return True
    month = _month_period(text)
    dated_years = (
        int(match["year"])
        for pattern in (DAY_MONTH_DATE, MONTH_DAY_DATE)
        for match in pattern.finditer(text)
        if match["year"] and date_is_occurrence(text, match.start(), match.end())
    )
    return bool(
        re.search(
            r"\b(?:historical|anniversary|years? ago|last year|"
            r"previous event|similar to)\b",
            text,
            re.I,
        )
    ) or bool(
        publication
        and (
            any(int(y) < publication.year for y in occurrence_years(text))
            or any(year < publication.year for year in dated_years)
            or (month and month.start and month.start.year < publication.year)
        )
    )


def mention_time(text: str, source: SourceReference) -> MentionTime | None:
    # A combined account does not identify one period for the reported toll.
    if periods := _MULTIPLE_PERIODS.search(text):
        return MentionTime(periods[0])
    matches = list(DAY_MONTH_DATE.finditer(text)) + list(MONTH_DAY_DATE.finditer(text))
    matches = [m for m in matches if date_is_occurrence(text, m.start(), m.end())]
    if not matches:
        month_period = _month_period(text)
        if month_period is not None:
            return month_period
        weekdays = [
            m
            for m in WEEKDAY_WORDING.finditer(text)
            if date_is_occurrence(text, m.start(), m.end())
        ]
        if len(weekdays) == 1:
            weekday = weekdays[0]
            if re.search(r"\b(?:next|every|each)\s*$", text[: weekday.start()], re.I):
                return None
            publication = _publication_reference(source)
            if publication is None or historical_occurrence(text, source):
                return MentionTime(weekday[0])
            target = next(
                i
                for i, name in enumerate(WEEKDAYS)
                if name.casefold() == weekday[0].casefold()
            )
            days = (publication.weekday() - target) % 7
            if days == 0 and re.search(r"\blast\s*$", text[: weekday.start()], re.I):
                days = 7
            date = publication.date() - timedelta(days=days)
            if re.search(r"\blast week\b", text, re.I):
                monday = publication.date() - timedelta(days=publication.weekday())
                date = monday - timedelta(days=7) + timedelta(days=target)
            elif re.search(r"\bthis\s*$", text[: weekday.start()], re.I):
                monday = publication.date() - timedelta(days=publication.weekday())
                date = monday + timedelta(days=target)
                if date > publication.date():
                    return MentionTime(weekday[0])
            start = datetime(date.year, date.month, date.day, tzinfo=UTC)
            return MentionTime(
                weekday[0], start, start + timedelta(days=1), "day", True
            )
        approximate = re.search(
            rf"\b(?:early|mid|late)\s+(?:{MONTH_WORDING})(?:\s+20\d{{2}})?\b",
            text,
            re.I,
        )
        if approximate and date_is_occurrence(
            text, approximate.start(), approximate.end()
        ):
            return MentionTime(approximate[0])
        return None
    if len({m.group().casefold() for m in matches}) > 1:
        # Retain explicit ambiguity so later attachment cannot borrow a prior clock.
        return _unresolved_period(text, matches)
    match = matches[0]
    year = match["year"]
    publication = _publication_reference(source)
    if year is None and publication is None:
        return MentionTime(match.group())
    month = next(
        i + 1
        for i, name in enumerate(_MONTHS)
        if name[:3].casefold() == match["month"][:3].casefold()
    )
    try:
        start = datetime(
            int(year) if year else publication.year if publication else 0,
            month,
            int(match["day"]),
            tzinfo=UTC,
        )
        if year is None and publication and start > publication + timedelta(days=1):
            start = start.replace(year=start.year - 1)
        last = match["last"]
        final = start.replace(day=int(last)) if last else start
        if final < start:
            return MentionTime(match.group())
        end = final + timedelta(days=1)
        return MentionTime(
            match.group(), start, end, "range" if last else "day", year is None
        )
    except ValueError:
        return MentionTime(match.group())
