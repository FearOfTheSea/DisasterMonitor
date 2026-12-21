"""Metadata strength changes retrieval order, never publisher evidence admission."""

import re

from disaster_monitor.domain.discovery_claim_scope import has_competing_cause
from disaster_monitor.domain.hazards.news_classification import (
    disasters_in_text,
    reported_regional_flood,
    without_denied_impacts,
)
from disaster_monitor.domain.mention_occurrence import occurrence_role
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.domain.regional_accounts import regional_fatality_account
from disaster_monitor.domain.reported_impacts import (
    fatality_analysis_text,
    only_nonhuman_deaths,
)
from disaster_monitor.domain.source_sentences import source_sentences

_CONSEQUENCE_HINT = re.compile(
    r"\b(?:survivors?|memorials?|anniversar\w*|remembr\w*|bereaved|"
    r"resettl\w*|rehabilitat\w*|disaster declaration|state of emergency)\b",
    re.I,
)

_POST_DISASTER_FOLLOWUP = re.compile(
    r"\b(?:"
    r"(?:wildfires?|bushfires?|floods?|landslides?|earthquakes?)\s+victims?|"
    r"(?:homes?|housing)\b[^.!?;]{0,55}\brecovery|"
    r"(?:a\s+)?(?:\d+|un|una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)"
    r"\s+(?:d[ií]as?|semanas?|mes(?:es)?|años?)\s+(?:despu[eé]s\s+)?"
    r"(?:del|de la)\s+"
    r"(?:sismo|terremoto|deslave|deslizamiento|inundaci[oó]n|hurac[aá]n)|"
    r"(?:penanganan dampak|pemulihan pasca)\s+(?:gempa bumi|banjir|longsor|karhutla)"
    r")\b",
    re.I,
)
_FOLLOWUP_EXERCISE = re.compile(
    r"\b(?:drills?|simulat\w*|simulacros?|simulaci[oó]n|simulasi|latihan|skenario)\b",
    re.I,
)

# These are retrieval hints only. Literal supported hazard context is still needed.
_TURKISH_CONSEQUENCE_HINT = re.compile(
    r"\b(?:yıl\s*dönüm\w*|yakınlarını\s+kaybeden\w*|"
    r"sağ\s+kurtul(?:an|du)\w*|anıl(?:dı|ıyor|acak)(?:lar)?|"
    r"anma(?:sı(?:nda|na)?|ya)?|"
    r"(?:üzerinden|aradan)\s+\d+\s+yıl\s+geç\w*|"
    r"(?:\d+|bir|iki|üç|dört|beş|altı|yedi|sekiz|dokuz|on)\s+yıl\s+sonra|"
    r"yıllar\s+sonra|kalıcı\s+konut\w*|yeniden\s+(?:inşa|yerleş\w*))\b",
    re.I,
)
_TURKISH_HOUSING_RECOVERY = re.compile(
    r"\b(?:bölgesin\w*|sonras[ıi](?:nda)?|ardından)\b.{0,120}"
    r"\b(?:ev(?:in\w*|ler\w*)?|konut\w*|yuva\w*)\b"
    r"|\bev(?:in\w*|ler\w*)\s+kaybeden\w*\b",
    re.I,
)
_TURKISH_NONOCCURRENCE = re.compile(
    r"\b(?:tatbikat\w*|simülasyon\w*|senaryo\w*|varsayım\w*|"
    r"(?:olası|beklenen)\s+(?:deprem\w*|heyelan\w*|sel\w*|yangın\w*)|"
    r"risk(?:i|ine|li)\w*|"
    r"hayatını\s+kaybeden(?:ler)?\s+(?:olmadı|yok)|"
    r"can\s+kaybı\s+(?:olmadı|yaşanmadı|yok)|hayatını\s+kaybetmedi|ölmedi|"
    r"(?:adlı|isimli)\s+(?:oyun\w*|film\w*|roman\w*))\b",
    re.I,
)

_FATALITY_HINT = re.compile(
    r"\b(?:kill(?:ed|s)?|dead(?:ly)?|died|dies?|drowned|deaths?|fatalities|fatal)\b",
    re.I,
)
_NO_FATALITY_HINT = re.compile(
    r"\b(?:no|zero|without)(?:\s+(?:one|people|reported|confirmed|known))*\s+"
    r"(?:deaths?|fatalities|casualties|killed|dead(?:ly)?|drowned)\b"
    r"|\bnot\s+deadly\b",
    re.I,
)
_SPECIFIC_DEATH = re.compile(r"\b(?:kill(?:ed|s)?|died|dies|drowned)\b", re.I)
_SURVIVAL_ACCOUNT = re.compile(
    r"\b(?:none (?:of them )?survived|no survivors|"
    r"lost (?:his|her|their) li(?:fe|ves)|"
    r"claim(?:ed|s)? (?:\w+\s+){0,4}lives)\b",
    re.I,
)
_UNCERTAIN_ACCOUNT = re.compile(
    r"\b(?:if|may|might|could|would|will|risk|fear(?:s|ed)?|warn(?:s|ed)?|"
    r"expected|predicted|forecast)\b",
    re.I,
)


def _has_fatality_hint(text: str) -> bool:
    hint = without_denied_impacts(fatality_analysis_text(text))
    if _FATALITY_HINT.search(hint):
        return (
            not _NO_FATALITY_HINT.search(text)
            and not only_nonhuman_deaths(hint)
            and occurrence_role(hint) != "forecast"
        )
    regional = regional_fatality_account(hint)
    return regional is not None and (
        regional.value not in ("0", "Unknown")
        or "scope unresolved" in regional.qualifiers
    )


def _specific_disaster_account(text: str) -> bool:
    # Requiring hazard context in the same source sentence prevents a hazard
    # headline from lending context to an unrelated fatality in a sidebar.
    for sentence in source_sentences(text):
        hint = without_denied_impacts(fatality_analysis_text(sentence))
        if (
            not disasters_in_text(hint)
            or _NO_FATALITY_HINT.search(hint)
            or _UNCERTAIN_ACCOUNT.search(hint)
            or occurrence_role(hint) == "forecast"
            or only_nonhuman_deaths(hint)
            or has_competing_cause(hint)
        ):
            continue
        regional = regional_fatality_account(hint)
        if regional is not None and regional.value not in ("0", "Unknown"):
            return True
        if _SPECIFIC_DEATH.search(hint) or _SURVIVAL_ACCOUNT.search(hint):
            return True
    return False


def _consequence_headline(text: str) -> bool:
    if not disasters_in_text(text) or _NO_FATALITY_HINT.search(text):
        return False
    role = occurrence_role(text)
    if role == "forecast":
        return False
    if role == "reported" and reported_regional_flood(text):
        return True
    if _CONSEQUENCE_HINT.search(text) or (
        _POST_DISASTER_FOLLOWUP.search(text) and not _FOLLOWUP_EXERCISE.search(text)
    ):
        return True
    return bool(
        (
            _TURKISH_CONSEQUENCE_HINT.search(text)
            or _TURKISH_HOUSING_RECOVERY.search(text)
        )
        and not _TURKISH_NONOCCURRENCE.search(text)
    )


def _headline_priority(headlines: tuple[str, ...]) -> int:
    if any(_has_fatality_hint(t) for t in headlines if t):
        return 3
    # Recovery and retrospective reporting can carry fatality context only in
    # the body. This is an inspection hint, never a casualty or event claim.
    if any(_consequence_headline(t) for t in headlines if t):
        return 2
    return 0


def citation_resolution_priority(title: str) -> int:
    """Order index hints for inspection; retain every citation and its uncertainty."""
    if _specific_disaster_account(title):
        return 4
    return _headline_priority((title,))


def lead_retrieval_priority(lead: NewsFeedItem) -> int:
    """Inspect specific casualty and consequence context before weak themes."""
    headlines = tuple(dict.fromkeys((lead.title, lead.search_title or "")))
    if priority := _headline_priority(headlines):
        return priority
    if lead.referring_document_url is not None:
        return 2
    if not lead.discovery_hint:
        return 0
    if _specific_disaster_account(lead.discovery_hint):
        return 2
    return int(
        _has_fatality_hint(
            f"{lead.title} {lead.search_title or ''} {lead.discovery_hint}"
        )
    )


def preferred_retrieval_priority(requests_used: int) -> int | None:
    """Keep every metadata class inspectable within the shared request cap.

    Consequence reporting retains one in five opportunities. Weak hints and
    unclassified headlines each receive one in ten, so unfamiliar wording cannot
    be starved by an ongoing supply of stronger headlines. Other opportunities
    retain normal priority order. An unavailable preferred class never wastes a
    request: the journal falls back to ready work under the same access limits.
    """
    position = requests_used % 10
    if position in (4, 9):
        return 2
    if position == 7:
        return 1
    if position == 8:
        return 0
    return None
