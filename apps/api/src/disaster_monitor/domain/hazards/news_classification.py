"""Conservative hazard classification for major-news headlines."""

import re
import unicodedata

from disaster_monitor.domain.disaster_types import Disaster, EventTimePrecision
from disaster_monitor.domain.hazards.nonliteral_hazards import (
    mask_nonliteral_hazard_context,
)
from disaster_monitor.domain.hazards.regional_vocabulary import (
    REGIONAL_FLOOD_IMPACT,
    REGIONAL_HAZARDS,
    TURKISH_LANDSLIDE_ENDING,
    UNSEGMENTED_HAZARDS,
    VIETNAMESE_LOCALITY,
    VIETNAMESE_ROAD_EFFECT,
)
from disaster_monitor.domain.regional_accounts import regional_fatality_account
from disaster_monitor.domain.reported_number_wording import REPORTED_NUMBER

_NAMED_MOUNTAIN = r"(?-i:(?:Mount|Mt\.?)\s+[A-Z][\w’'-]*(?:\s+[A-Z][\w’'-]*){0,2})"
_VOLCANIC_CONTEXT = r"(?:volcano(?:es|s)?|volcanic|lava|pyroclastic)"
_FIGURATIVE_SUBJECT = (
    r"(?:tributes?|messages?|condolences|congratulations|complaints|applications|"
    r"memories|emails?|calls?)"
)
_NONLITERAL_HAZARDS = re.compile(
    r"\b(?:hurricanes?|typhoons?|cyclones?|tropical storms?)"
    r"[\s\u2010-\u2015-]+(?:force|strength|like)\b|"
    rf"\b{_FIGURATIVE_SUBJECT}\s+flood(?:s|ed|ing)?\s+in\b|"
    rf"\bfloods?\s+of\s+{_FIGURATIVE_SUBJECT}\b|"
    rf"\bflood(?:s|ed|ing)?\s+with\s+{_FIGURATIVE_SUBJECT}\b|"
    r"\briadas?\s+de\s+(?:mensajes|homenajes|cr[ií]ticas|solicitudes|"
    r"condolencias|quejas)\b|"
    rf"\bsiyasi\s+heyelan(?:lar)?{TURKISH_LANDSLIDE_ENDING}\b|"
    r"洪水のような(?:メール|メッセージ)",
    re.I,
)

_HAZARD_PATTERNS = (
    (Disaster.EARTHQUAKE, re.compile(r"\b(?:earthquakes?|quakes?|seismic)\b", re.I)),
    (
        Disaster.FLOOD,
        re.compile(r"\b(?:floods?|flooding|floodwaters?|inundations?)\b", re.I),
    ),
    (
        Disaster.WILDFIRE,
        re.compile(
            r"\b(?:wildfires?|bushfires?|forest fires?|grass fires?|veld fires?)\b",
            re.I,
        ),
    ),
    (
        Disaster.LANDSLIDE,
        re.compile(r"\b(?:landslides?|mudslides?|rockfalls?)\b", re.I),
    ),
    (Disaster.DROUGHT, re.compile(r"\bdroughts?\b", re.I)),
    (
        Disaster.TROPICAL_CYCLONE,
        re.compile(r"\b(?:hurricanes?|typhoons?|cyclones?|tropical storms?)\b", re.I),
    ),
    (
        Disaster.VOLCANIC_ERUPTION,
        re.compile(
            r"\b(?:volcanic eruptions?|"
            rf"{_VOLCANIC_CONTEXT}[^.!?;\n]{{0,100}}\beruptions?|"
            rf"eruptions?[^.!?;\n]{{0,100}}\b{_VOLCANIC_CONTEXT}|"
            rf"eruptions?\s+of\s+(?:the\s+)?{_NAMED_MOUNTAIN}|"
            rf"(?:volcano|{_NAMED_MOUNTAIN})\s+"
            r"(?:(?:last|has|had|is|was|began|started)\s+){0,2}"
            r"erupt(?:s|ed|ing)?)\b",
            re.I,
        ),
    ),
)
HEADLINE_HAZARD = (
    r"(?:floods?|flooding|wildfires?|forest fires?|earthquakes?|quakes?|"
    r"landslides?|mudslides?|hurricanes?|typhoons?|cyclones?|tropical storms?|"
    r"eruptions?|droughts?)"
)
HEADLINE_PEOPLE = (
    r"(?:people|persons?|children|child|women|woman|men|man|firefighters?|"
    r"residents?|workers?|rescuers?)"
)
_BUILDINGS = r"(?:homes|houses|buildings)"
_PASSIVE = r"(?:(?:were|was|are|is|have been|has been) )?"
_POSITIVE = rf"(?!zero\b|0+\b){REPORTED_NUMBER}(?:(?<=s) of)?"
_QUANTITY = rf"(?:(?:at least|more than|over|nearly|about) )?{_POSITIVE}"

_FORCED_DISPLACEMENT = (
    rf"(?:forces?|forced|drives?|drove|driven) {_QUANTITY} "
    r"(?:people|families|residents) (?:from their homes|"
    r"to (?:flee|evacuate|leave their homes))"
)

# Remove only the denied outcome so independent observed effects can still
# qualify. The retained headline and publisher attribution stay unchanged.
_DENIED_FIRST_CLAUSE = re.compile(
    rf"\b(?:did not|didn['’]t) (?:displace|kill|injure) {_QUANTITY} "
    rf"(?:{HEADLINE_PEOPLE}|families),? but (?:did )?"
    r"(?=(?:damaged?|destroy(?:ed)?|burn(?:ed)?) )",
    re.I,
)
_DENIED_IMPACT = re.compile(
    r"\b(?:(?:no(?: one)?|not one|nobody|none|zero|(?<!\d[.,])0+(?:[.,]0+)*|without)"
    rf"(?: reports? of)?(?: (?P<hazard>{HEADLINE_HAZARD}))?"
    rf"(?: (?:{HEADLINE_PEOPLE}|families|{_BUILDINGS}|were|was|are|is|have|has|been|"
    r"reported|confirmed|known|forced|emergency|mass)){0,4} "
    r"(?:deaths?|dead|die[ds]?|drown(?:s|ed)?|killed|missing|"
    r"evacuat(?:ed|ions?)|displaced|injured|damaged|destroyed)|"
    rf"no reports? of {_QUANTITY} (?:(?:{HEADLINE_PEOPLE}|families|{_BUILDINGS}) )?"
    rf"{_PASSIVE}(?:killed|injured|displaced|dead|missing|destroyed|damaged)|"
    r"(?:never|not|didn['’]t|doesn['’]t|hasn['’]t|haven['’]t) (?:been )?"
    rf"(?:{_FORCED_DISPLACEMENT}|"
    r"(?:kill(?:ed)?|displace[ds]?|injure[ds]?|destroy(?:ed)?|damage[ds]?)"
    rf"(?: {_QUANTITY})?)|"
    rf"kill(?:s|ed)? (?:no (?:one|{HEADLINE_PEOPLE})|nobody|zero|0+))\b",
    re.I,
)
_MAJOR_IMPACT = re.compile(
    r"\b(?:major|catastrophic|deadly|powerful|widespread|emergency|"
    r"evacuat(?:e|es|ed|ion|ions)|kill(?:s|ed)?|dead|deaths?|missing|"
    r"thousands?|hundreds?)\b",
    re.I,
)


# Require an explicit outcome for these additional signals. An evacuation is
# evidence for a provisional lead, not a physical onset or a fatality count.
_COUNT = r"[1-9]\d*(?:,\d{3})*"
# Keep the counted subject, effect and causal hazard together. The whole
# phrase can then be excluded from place extraction ("in floods").
COUNTED_IMPACT = re.compile(
    rf"\b{_POSITIVE} (?:"
    rf"(?:{HEADLINE_PEOPLE} )?(?:(?:have|has) )?"
    r"(?:die[ds]?|drown(?:s|ed)?) (?:in|during|after|as|when|battling)|"
    rf"(?:(?:{HEADLINE_PEOPLE}|families) )?{_PASSIVE}"
    r"(?:displaced|injured|killed|dead) (?:by|in|after|during|following)|"
    rf"{_BUILDINGS} {_PASSIVE}(?:destroyed|damaged|burned) (?:by|in|during)"
    rf") (?:(?:a|an|the) )?(?:flash )?{HEADLINE_HAZARD}\b",
    re.I,
)
# Allow a short named place between the hazard and its effect. Exclude
# modal and negative verbs even when a publisher uses title case.
_PLACE_WORD = (
    r"(?!(?:may|might|could|should|would|will|never|not|no|can|to|has|have|"
    r"expected|likely|possible|forecast|warning|risk|and|or)\b)"
    r"(?-i:[A-ZÀ-ÖØ-ÞĐ])[\w’'-]*"
)
ACTIVE_COUNTED_IMPACT = re.compile(
    rf"\b{HEADLINE_HAZARD} "
    rf"(?:(?:in|across|near) (?P<place>{_PLACE_WORD}(?: {_PLACE_WORD}){{0,3}}"
    rf"(?:, {_PLACE_WORD}(?: {_PLACE_WORD}){{1,3}})?) )?"
    r"(?:(?:have|has) )?(?:"
    r"(?:burns?|destroys?|damages?|destroyed|damaged|burned) "
    rf"{_QUANTITY} {_BUILDINGS}|"
    rf"{_FORCED_DISPLACEMENT}|"
    rf"(?:displaces?|displaced) {_QUANTITY} (?:people|families|residents)|"
    rf"(?:leaves?|left) {_QUANTITY} (?:people )?(?:homeless|injured|displaced|dead)|"
    rf"(?:kills?|killed) {_QUANTITY}(?: {HEADLINE_PEOPLE}|"
    r"(?=$|[,;:.!?]| (?:in|near|across)\b)))\b",
    re.I,
)
_REPORTED_IMPACT = re.compile(
    r"\b(?:"
    rf"(?:thousands|hundreds) flee (?:a |the )?{HEADLINE_HAZARD}|"
    rf"{_COUNT} người (?:mất tích|được sơ tán)|"
    rf"oblig(?:an?|aron|ó) a evacuar a {_COUNT} personas|"
    rf"{_COUNT} personnes (?:ont été )?évacuées|"
    rf"{_COUNT} (?:warga|orang) (?:telah )?dievakuasi)\b",
    re.I,
)


_FLOOD_EFFECT = re.compile(rf"\b(?:{REGIONAL_FLOOD_IMPACT})\b", re.I)
_UNCONFIRMED_FLOOD = re.compile(
    r"\b(?:no (?:hi ha|s['’]ha|es|inunda)|sense (?:carreteres|vies|carrers)|"
    r"cap carretera|si (?:el (?:riu|barranc)|la rambla|es desborda)|cada any|"
    r"(?:không|chưa) (?:(?:còn|từng) )?"
    r"(?:(?:có|ghi nhận) (?:tuyến )?đường|(?:bị )?ngập|tràn)|"
    r"(?:dễ|thường|từng) (?:bị )?ngập|mỗi năm|hằng năm|hàng năm|hết ngập)\b",
    re.I,
)


def without_denied_impacts(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    # Keep the shared subject in "floods did not displace ... but damaged ...".
    text = _DENIED_FIRST_CLAUSE.sub("", text)
    return _DENIED_IMPACT.sub(r" \g<hazard> ", text)


_LOCATION_PATTERNS = (
    re.compile(r"\b(?:near|in|across)\s+([^:;]+?)(?:\s+(?:as|after|amid)\b|$)", re.I),
    re.compile(
        r"\b(?:hits?|strikes?|forces evacuations near)\s+([^:;]+?)"
        r"(?:\s+(?:as|after|amid)\b|$)",
        re.I,
    ),
)
_FLOOD_PLACE = re.compile(
    rf"\b(?:đường\s+({VIETNAMESE_LOCALITY})\s+{VIETNAMESE_ROAD_EFFECT}\b|"
    rf"(?:tràn bờ|{VIETNAMESE_ROAD_EFFECT})\s+({VIETNAMESE_LOCALITY})[.!]?\s*$)",
    re.I,
)


def uses_occurrence_window(disaster: Disaster, precision: EventTimePrecision) -> bool:
    """Flood reports can corroborate a measured period across publication days."""
    return disaster is Disaster.FLOOD and precision is EventTimePrecision.RANGE


def headline_location(title: str) -> str:
    # "In floods" describes the cause. Only look for a place outside that
    # phrase, keeping the full headline as the fallback when none is named.
    title = unicodedata.normalize("NFC", title)
    active = ACTIVE_COUNTED_IMPACT.search(title)
    if active and active["place"]:
        return active["place"]
    context = COUNTED_IMPACT.sub(" ", title)
    for pattern in _LOCATION_PATTERNS:
        match = pattern.search(context)
        if match:
            value = match.group(1).strip(" .,-")
            if value:
                return value
    return title.strip()


def regional_flood_place(title: str) -> str | None:
    """Compare a qualified locality only when directly tied to the impact."""
    title = unicodedata.normalize("NFC", title)
    places = _FLOOD_PLACE.findall(title)
    if len(places) != 1 or not reported_regional_flood(title):
        return None
    before, after = places[0]
    place = re.sub(
        r"^(?:ở|tại)\s+(?:(?:xã|huyện|phường)\s+)?", "", before or after, flags=re.I
    )
    return re.sub(r",\s+tỉnh\s+", ", ", place, flags=re.I)


def reported_regional_flood(text: str) -> bool:
    text = unicodedata.normalize("NFC", text)
    return bool(_FLOOD_EFFECT.search(text) and not _UNCONFIRMED_FLOOD.search(text))


def has_counted_impact(text: str) -> bool:
    return bool(COUNTED_IMPACT.search(text) or ACTIVE_COUNTED_IMPACT.search(text))


def counted_impact_years(text: str) -> tuple[int, ...]:
    """Only years directly adjoining a counted impact, excluding comparison dates."""
    return tuple(
        int(year[1])
        for pattern in (COUNTED_IMPACT, ACTIVE_COUNTED_IMPACT)
        for match in pattern.finditer(text)
        if (
            year := re.match(
                r" (?:in|during|of) ((?:19|20)\d{2})\b", text[match.end() :], re.I
            )
        )
    )


def reported_headline_impact(title: str) -> bool:
    return bool(
        has_counted_impact(title)
        or _REPORTED_IMPACT.search(title)
        or reported_regional_flood(title)
    )


def classify_major_disaster_headline(title: str) -> Disaster | None:
    """Return one unambiguous supported hazard with major-impact language."""
    if _UNCONFIRMED_FLOOD.search(title) and _FLOOD_EFFECT.search(title):
        return None
    regional = regional_fatality_account(title)
    if (
        not _MAJOR_IMPACT.search(title)
        and not reported_headline_impact(title)
        and (regional is None or regional.value in ("0", "Unknown"))
    ):
        return None
    return classify_disaster_text(title)


def classify_disaster_text(title: str) -> Disaster | None:
    """Classify a hazard independently of severity and casualty claims."""
    matches = disasters_in_text(title)
    return matches[0] if len(matches) == 1 else None


def disasters_in_text(text: str) -> tuple[Disaster, ...]:
    """Expose the same hazard vocabulary for conservative source-account scoping."""
    text = unicodedata.normalize("NFC", text)
    text = _NONLITERAL_HAZARDS.sub(lambda match: " " * len(match[0]), text)
    text = mask_nonliteral_hazard_context(text)
    return tuple(
        disaster
        for disaster, pattern in _HAZARD_PATTERNS
        if pattern.search(text)
        or REGIONAL_HAZARDS[disaster].search(text)
        or (
            disaster in UNSEGMENTED_HAZARDS
            and UNSEGMENTED_HAZARDS[disaster].search(text)
        )
    )
