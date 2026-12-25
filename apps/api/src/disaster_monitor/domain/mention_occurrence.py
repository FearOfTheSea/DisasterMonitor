"""Literal occurrence roles and bounded English date attachment, without I/O."""

import re
import unicodedata
from typing import Literal

from disaster_monitor.domain.disaster_types import Disaster
from disaster_monitor.domain.hazards.news_classification import (
    HEADLINE_HAZARD,
    counted_impact_years,
    disasters_in_text,
    has_counted_impact,
    reported_regional_flood,
    without_denied_impacts,
)
from disaster_monitor.domain.regional_accounts import (
    regional_fatality_account,
    regional_forecast,
    regional_occurrence_start,
)
from disaster_monitor.domain.source_sentences import source_clauses

MentionRole = Literal["reported", "ongoing", "historical", "forecast", "uncertain"]

# Include Latin extended capitals and combining marks without normalizing
# the passage itself. Mention offsets and quotations refer to source text.
_LATIN_CAPITALS = "".join(
    chr(code)
    for block in (range(0xC0, 0x250), range(0x1E00, 0x1F00))
    for code in block
    if chr(code).isupper()
)
PLACE_WORD = rf"[A-Z{_LATIN_CAPITALS}][\w\u0300-\u036f’'-]*"

_ADVISORY = re.compile(
    rf"\b{HEADLINE_HAZARD} (?:warnings?|alerts?|watch(?:es)?|advisory|advisories)\b",
    re.I,
)
_DENIED_OCCURRENCE = re.compile(
    rf"\b(?:no (?:reports? of )?(?:flash )?{HEADLINE_HAZARD}|"
    rf"{HEADLINE_HAZARD} (?:was|were|has|have|is|are) not (?:been )?"
    r"(?:observed|reported|recorded|confirmed))\b",
    re.I,
)
_PREPARATION = re.compile(
    r"\b(?:risk of|risks? near|forecast|could|may occur|"
    r"expected\s+(?:to|in|across|near|over|on)|"
    r"preparedness|preparing|preparations|simulation|drill|warning of|"
    rf"what if (?:flash )?{HEADLINE_HAZARD}|"
    r"ahead of|projected path|should needs arise|on standby|"
    r"(?:may|might|will)\s+(?:\w+\s+){0,2}"
    r"(?:hit|strike|occur|cause|trigger|leave|displace|force|drive|destroy|kill))\b",
    re.I,
)
_OCCURRENCE = re.compile(
    r"\b(?:struck|hit|occurred|erupted|killed|died|drowned|injured|damaged|destroyed|"
    r"affected|impacted|tore through|displaced|swept|flooded|triggered|caused|"
    r"devastated|strengthened|intensifies|"
    r"has moved|brought|bringing|began|started|onset|reported|recorded|"
    r"ignited|spread|burned|burnt|observed|"
    r"(?:left|leaves)\s+(?:\w+\s+){0,5}dead|"
    r"survived|survivors)\b",
    re.I,
)
_ONGOING = re.compile(
    r"\b(?:(?:flood(?:s|ing)?|drought|wildfires?|eruption|earthquake activity)\s+"
    r"(?:continues?|persists?)|ongoing\s+(?:flood|drought|wildfire|eruption)|"
    r"remain flooded)\b",
    re.I,
)
_ACTIVITY = re.compile(
    r"\b(?:treated|treating|clinic|patients|medical care|assessment|"
    r"response|publication|published|updated|mission|declared|arrived|"
    r"distributed|dispatched|as of|until)\b",
    re.I,
)
_RESPONSE_CONTEXT = re.compile(
    r"\b(?:patients?|clinic|medical|physician|deployment|relief|"
    r"response|responding|recovery|aid|treatment)\b",
    re.I,
)
_HAZARD_NOUN = (
    r"(?:floods?|flooding|earthquakes?|wildfires?|fires?|landslides?|"
    r"tsunamis?|drought|eruption|hurricane|typhoon|cyclone)"
)
_PHYSICAL_OCCURRENCE = re.compile(
    rf"\b{_HAZARD_NOUN}\s+"
    r"(?:\w+\s+){0,2}(?:struck|hit|occurred|erupted|killed|drowned|damaged|"
    r"destroyed|swept|flooded|triggered|devastated|cut off|tore through)\b|"
    rf"\b{_HAZARD_NOUN}\s+"
    rf"(?:(?:in|at|near)\s+(?-i:{PLACE_WORD}(?:[ ,]+{PLACE_WORD}){{0,5}})[, ]+)?"
    r"(?:(?:had|has|have)\s+)?unleashed\s+"
    r"(?:chaos|destruction|devastation)\b",
    re.I,
)
_PRESENT_PHYSICAL_OCCURRENCE = re.compile(
    rf"\b{_HAZARD_NOUN}\s+(?:strikes|hits)\b", re.I
)
_PRESENT_HYPOTHETICAL = re.compile(
    r"\b(?:if|whenever|when|every|each|usually|often|annually|"
    r"hypothetical|simulat(?:ed|ion)|suppose|imagine|would|could|may|might|will)\b",
    re.I,
)
_WAVE_OCCURRENCE = re.compile(
    r"\bwave\s+of\s+(?:mud|water|debris)"
    r"(?:\s+and\s+(?:mud|water|debris))?\s+"
    r"(?:overwhelmed|swept|struck|hit)\b",
    re.I,
)
_FELT_EXTENT = re.compile(r"\b(?:was|were)\s+(?:also\s+)?felt\b", re.I)
_DIRECT_IMPACT = re.compile(
    r"\b(?:killed|died|drowned|injured|damaged|destroyed|collapsed|displaced)\b", re.I
)
_HAZARD_CLOSURE = re.compile(
    r"\b(?:landslides?|mudslides?|rockfalls?|floods?|flooding)\b"
    r"[^.;!?]{0,180}\b(?:kept|left)\b[^.;!?]{0,180}"
    r"\b(?:closed|blocked|impassable)\b",
    re.I,
)
_PRECAUTIONARY_CLOSURE = re.compile(
    r"\b(?:warnings?|risks?|threats?|danger|possibility|possible|potential|"
    r"did not|not occurred)\b",
    re.I,
)
_STATEMENT = re.compile(
    r"\b(?:said|says?|told|announced|confirmed|reported|explained|added|"
    r"warned|disclosed|stated)\b",
    re.I,
)


def _victim_firefighting_start(text: str) -> int | None:
    if (
        not re.search(
            r"\b(?:victims|casualties)\s+(?:were|had been)\s+"
            r"(?:among|battling|fighting|trying|attempting)\b",
            text,
            re.I,
        )
        or _PREPARATION.search(text)
        or _ACTIVITY.search(text)
        or re.search(r"\b(?:will|would|may|might|could|not|never)\b", text, re.I)
        or disasters_in_text(text) != (Disaster.WILDFIRE,)
    ):
        return None
    for action in re.finditer(
        r"\b(?:battling|fighting|(?:trying|attempting)\s+to\s+contain)\s+",
        text,
        re.I,
    ):
        object_text = re.match(
            r"(?:(?:a|an|the)\s+)?[\w'-]+(?:\s+[\w'-]+)?",
            text[action.end() :],
            re.I,
        )
        if object_text and disasters_in_text(object_text[0]) == (Disaster.WILDFIRE,):
            return action.start()
    return None


def is_victim_firefighting_activity(text: str) -> bool:
    """A past, hazard-specific activity of the source's victims, not ignition."""
    return _victim_firefighting_start(text) is not None


def victim_activity_date_requires_reference(text: str) -> bool:
    return not _PHYSICAL_OCCURRENCE.search(text) and is_victim_firefighting_activity(
        text
    )


def _present_physical_start(text: str) -> int | None:
    # News and historical chronologies can narrate an actual occurrence in the
    # present tense. Require a hazard as subject, not a bare English/German "die".
    if _PREPARATION.search(text) or _PRESENT_HYPOTHETICAL.search(text):
        return None
    for match in _PRESENT_PHYSICAL_OCCURRENCE.finditer(text):
        prefix = text[: match.start()]
        if re.search(
            r"\b(?:no|not|never)\b[^.!?;]{0,50}$|"
            r"\b(?:political|electoral|financial|economic)\s+$",
            prefix,
            re.I,
        ):
            continue
        return match.start()
    return None


def _occurrence_start(text: str) -> int | None:
    direct = _OCCURRENCE.search(text)
    starts = [direct.start()] if direct else []
    physical = _PHYSICAL_OCCURRENCE.search(text)
    if physical is not None:
        starts.append(physical.start())
    present = _present_physical_start(text)
    if present is not None:
        starts.append(present)
    wave = _WAVE_OCCURRENCE.search(text)
    if wave is not None:
        starts.append(wave.start())
    regional = regional_occurrence_start(text)
    if regional is not None:
        starts.append(regional)
    victim_activity = _victim_firefighting_start(text)
    if victim_activity is not None:
        starts.append(victim_activity)
    return min(starts, default=None)


def is_felt_extent(text: str) -> bool:
    """Felt/reported shaking describes reach, without allocating human impacts."""
    return bool(_FELT_EXTENT.search(text)) and not _DIRECT_IMPACT.search(text)


def has_individual_aftershock(text: str) -> bool:
    return bool(
        re.search(r"\b(?:a|an|another|new)\s+(?:\w+\s+){0,2}aftershock\b", text, re.I)
    )


def occurrence_detail(text: str) -> str | None:
    magnitude = re.search(r"(?:magnitude[-\s]+\d\.\d|\d\.\d[- ]magnitude)", text, re.I)
    if magnitude:
        return magnitude[0]
    return "aftershock" if has_individual_aftershock(text) else None


def reported_magnitude(detail: str | None) -> str | None:
    match = re.search(r"\d\.\d", detail or "")
    return match[0] if match else None


def same_occurrence_detail(first: str, other: str) -> bool:
    if first.casefold() == other.casefold():
        return True
    magnitude = reported_magnitude(first)
    return magnitude is not None and magnitude == reported_magnitude(other)


def local_impact_context(text: str) -> str:
    """Keep direct impact clauses separate from a preceding felt-area account."""
    if not _FELT_EXTENT.search(text):
        return text
    clauses = re.split(r"\b(?:and|but|while|whereas)\b", text, flags=re.I)
    impacts = [clause for clause in clauses if _DIRECT_IMPACT.search(clause)]
    return impacts[0] if len(impacts) == 1 else text


def is_response_context(text: str) -> bool:
    return bool(_RESPONSE_CONTEXT.search(text))


def occurrence_years(text: str) -> tuple[int, ...]:
    """Bare years require a local physical occurrence, not a recordkeeping baseline."""
    years = list(counted_impact_years(text))
    for match in re.finditer(r"\b(?:in|during) ((?:19|20)\d{2})\b", text, re.I):
        before = re.split(r"[,;.!?]", text[: match.start()])[-1]
        after = re.split(r"[,;.!?]", text[match.end() :].lstrip(" ,"))[0]
        if (
            _PHYSICAL_OCCURRENCE.search(before)
            or _PHYSICAL_OCCURRENCE.search(after)
            or is_victim_firefighting_activity(text)
        ):
            years.append(int(match[1]))
    for match in re.finditer(
        r"\b((?:19|20)\d{2})\s+(?:earthquakes?|floods?|wildfires?|landslides?|"
        r"drought|eruption|hurricane|typhoon|cyclone)\b",
        text,
        re.I,
    ):
        if date_is_occurrence(text, match.start(1), match.end(1)):
            years.append(int(match[1]))
    return tuple(years)


def has_distinct_occurrence(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:another|separate|different|new|last|previous)\s+(?:[\w.-]+\s+){0,2}"
            r"(?:flood|earthquake|wildfire|fire|landslide|tsunami|drought|"
            r"eruption|hurricane|typhoon|cyclone)\b",
            text,
            re.I,
        )
    )


def has_later_physical_occurrence(text: str) -> bool:
    """Require another occurrence or physical action, not later recovery deaths."""
    return (
        bool(_WAVE_OCCURRENCE.search(text))
        or _present_physical_start(text) is not None
        or has_distinct_occurrence(text)
        or any(
            re.search(r"\b(?:struck|hit|occurred|erupted|unleashed)\b", match[0], re.I)
            for match in _PHYSICAL_OCCURRENCE.finditer(text)
        )
    )


def occurrence_role(text: str, *, historical: bool = False) -> MentionRole:
    text = unicodedata.normalize("NFC", text)
    if historical or re.search(
        r"\b(?:năm ngoái|nhìn lại|l[’']any passat)\b", text, re.I
    ):
        return "historical"
    if _ADVISORY.search(text) and not disasters_in_text(_ADVISORY.sub(" ", text)):
        return "forecast"
    if _PREPARATION.search(text) or regional_forecast(text):
        return "forecast"
    if _DENIED_OCCURRENCE.search(text) and not disasters_in_text(
        _DENIED_OCCURRENCE.sub(" ", text)
    ):
        return "uncertain"
    if _ONGOING.search(text):
        return "ongoing"
    # A reported impact establishes occurrence, without dating physical onset.
    text = without_denied_impacts(text)
    if has_counted_impact(text):
        if re.search(rf"\b(?:what if|if (?:flash )?{HEADLINE_HAZARD})\b", text, re.I):
            return "forecast"
        if counted_impact_years(text) or re.search(
            r"\b(?:(?:every|each) year|annually)\b",
            text,
            re.I,
        ):
            return "uncertain"
        if not _PRESENT_HYPOTHETICAL.search(text):
            return "reported"
    if reported_regional_flood(text):
        return "reported"
    closure = _HAZARD_CLOSURE.search(text)
    if closure:
        prefix = source_clauses(text[: closure.start()])[-1]
        if _PRECAUTIONARY_CLOSURE.search(prefix + closure[0]) or re.search(
            r"\bno\s*$", prefix, re.I
        ):
            return "uncertain"
        # Closure is an observed effect, not an occurrence clock. Keep it out of
        # _occurrence_start so a reopening/closure date cannot become onset.
        return "reported"
    if (
        is_response_context(text)
        and not _PHYSICAL_OCCURRENCE.search(text)
        and not re.search(
            r"\b(?:killed|died|drowned|injured|destroyed|collapsed)\b", text, re.I
        )
    ):
        return "uncertain"
    if _occurrence_start(text) is not None:
        return "reported"
    absence = regional_fatality_account(text)
    if absence and absence.value == "0":
        # A source can report no fatalities without establishing hazard onset.
        # Keep this out of _occurrence_start, which also governs date attachment.
        return "reported"
    return "uncertain"


def _dates_physical_hazard(left: str, right: str) -> bool:
    """Require a direct dated hazard noun or its last physical action."""
    following = re.match(
        rf"\s*[,–-]?\s*(?:(?:a|an|the)\s+)?{_HAZARD_NOUN}\b", right, re.I
    )
    if following:
        remainder = right[following.end() :].lstrip()
        if not (
            _ACTIVITY.match(remainder)
            or _RESPONSE_CONTEXT.match(remainder)
            or re.match(
                r"(?:warnings?|victims?|survivors?|rescuers?|reports?|drills?)\b",
                remainder,
                re.I,
            )
        ):
            return True
    if re.search(rf"\b{_HAZARD_NOUN}\s+(?:of|in|on|during)\s*$", left, re.I):
        return True
    if not re.search(r"\b(?:on|from|since|between)\s*$", left, re.I):
        return False
    actions = list(_PHYSICAL_OCCURRENCE.finditer(left))
    activities = list(_ACTIVITY.finditer(left))
    return bool(actions) and (
        not activities or actions[-1].start() > activities[-1].start()
    )


def date_is_occurrence(text: str, start: int, end: int) -> bool:
    """Require local occurrence language; exclude datelines and activity clocks."""
    before = text[:start]
    after = text[end:]
    # Scope at sentence/semicolon boundaries, allowing a leading dateline dash.
    left = source_clauses(before)[-1]
    right = source_clauses(after)[0]
    context = left + " " + right
    if re.search(
        r"\b(?:records?|recordkeeping)\s+(?:began|started|date[sd]?|"
        r"were kept|have been kept)\s+(?:in|since|from)\s*$",
        left,
        re.I,
    ):
        return False
    possessive = bool(re.match(r"[’']s\b", right))
    statements = list(_STATEMENT.finditer(left))
    if statements and not possessive:
        statement_tail = left[statements[-1].end() :]
        direct_quote = re.search(
            r"[\s,:][\"'“‘]\s*(?:(?:On|From|Since|Between)\s+)?$",
            statement_tail,
            re.I,
        )
        if not direct_quote and _occurrence_start(statement_tail) is None:
            return False  # Dates the statement, without a subsequent physical action.
    if not possessive and (
        not left.strip() or re.fullmatch(r"\s*(?:On|From|Since|Between)\s*", left, re.I)
    ):
        statement = _STATEMENT.search(right)
        occurrence = _occurrence_start(right)
        if statement and (occurrence is None or statement.start() <= occurrence):
            return False
    if re.search(
        r"\b(?:photo|photograph|photographed|pictured|caption)\b", context, re.I
    ):
        return False
    if re.search(
        r"\b(?:strengthened|intensified|weakened|downgraded)\b", context, re.I
    ):
        return False  # A storm phase update does not establish impact onset.
    if _PREPARATION.search(context) or regional_forecast(context):
        return False
    if re.search(r"\b(?:as of|by|until|through|reported on|issued on)\s*$", left, re.I):
        return False
    # An explicit 'on DATE' adjacent to a hazard occurrence wins over a different
    # activity date elsewhere in the sentence. Otherwise activity clocks fail closed.
    dated_hazard = _dates_physical_hazard(left, right)
    if _ACTIVITY.search(left[-100:]) and not dated_hazard:
        return False
    if not left.strip() or re.fullmatch(r"\s*(?:On|From|Since|Between)\s*", left, re.I):
        return _occurrence_start(right) is not None and (
            dated_hazard or not _ACTIVITY.search(right)
        )
    return _occurrence_start(context) is not None and (
        dated_hazard or not _ACTIVITY.search(context)
    )
