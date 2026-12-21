"""Bounded literal source wording; these aliases do not translate event facts."""

import re

from disaster_monitor.domain.disaster_types import Disaster

TURKISH_EARTHQUAKE_ENDING = r"(?:i(?:n(?:de|den|in)?)?|de|den|e|le)?"
TURKISH_LANDSLIDE_ENDING = r"(?:ı(?:n(?:da|dan|ın)?)?|da|dan|a|la)?"
TURKISH_MULTIPLE_SLIDES = (
    rf"(?:heyelanlar{TURKISH_LANDSLIDE_ENDING}|"
    r"toprak\s+kaymaları(?:n(?:da|dan|ın)?)?|"
    r"kaya\s+düşmeleri(?:n(?:de|den|in)?)?)"
)
TURKISH_SOIL_SLIDE = (
    rf"(?:heyelan{TURKISH_LANDSLIDE_ENDING}|"
    r"toprak\s+kayması(?:n(?:da|dan|ın)?)?|"
    rf"kaya\s+düşmesi(?:n(?:de|den|in)?)?|{TURKISH_MULTIPLE_SLIDES})"
)
FRENCH_MASS_OBJECT = (
    r"(?:de\s+(?:(?:la|le|les|un|une)\s+)?|des\s+|d['’](?:(?:un|une)\s+)?)"
    r"(?:terre|terrains?|rochers?|roches?|pierres?|d[eé]chets?|d[eé]charges?|"
    r"falaises?|collines?|versants?)"
)
FRENCH_SOIL_SLIDE = (
    r"[eé]boulements?(?:\s+(?:meurtriers?|mortels?|tragiques?))?\s+"
    rf"{FRENCH_MASS_OBJECT}"
)
FRENCH_MINE_SLIDE = (
    r"[eé]boulements?(?=[^.!?;\n]{0,100}\bdans\s+(?:(?:la|une)\s+)?"
    r"(?:mines?|carri[eè]res?)\b)"
)
PORTUGUESE_VEGETATION_FIRE = (
    r"(?:inc[eê]ndios?\s+floresta(?:l|is)|"
    r"(?:inc[eê]ndios?|fogo)\s+"
    r"(?:(?:em|n[oa]s?)\s+(?:(?:uma?|[oa])\s+)?|atingiu\s+(?:uma?\s+)?)"
    r"(?:[aá]reas?\s+de\s+)?(?:pastos?|pastage(?:m|ns)|vegeta[çc][aã]o|mata))"
)
GERMAN_SOIL_SLIDE = (
    r"(?:Erdrutsch(?:es|en|e)?|(?:Kohle)?schlammlawinen?|"
    r"Felsst(?:urz(?:es)?|ürze[n]?))"
)
GERMAN_FLOOD = (
    r"(?:Ahrtal-?flut|Sturzflut(?:en)?|Flutkatastrophen?|"
    r"(?:Ü|Ue)berschwemmung(?:en)?|Hochwasser(?:s)?)"
)
GERMAN_CALENDAR_MONTH = (
    r"(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|"
    r"Oktober|November|Dezember)"
)
SPANISH_RIVER_RISE = (
    r"(?:crecientes?(?:\s+(?:s[uú]bitas?|repentinas?))?\s+"
    r"(?:del|de\s+(?:la|un|una))\s+(?:r[ií]o|quebrada|arroyo|cauce)|"
    r"(?:en medio de|durante|por|tras)\s+(?:la|una)\s+"
    r"creciente(?=[ \t]*(?:\.(?!\.)|[!?;]|$)))"
)

# Keep a watercourse or road next to the reported effect. An overflowing
# venue or a generic instruction to stay indoors is not flood evidence.
_OVERFLOW = r"(?:es desborda|s['’]ha desbordat)"
_VN_NAME = r"[\w'-]+(?:\s+[\w'-]+){0,3}?"
VIETNAMESE_LOCALITY = (
    rf"(?:ở|tại)\s+(?:(?:xã|huyện|phường)\s+)?{_VN_NAME},\s+"
    rf"(?:tỉnh\s+)?{_VN_NAME}"
)
VIETNAMESE_ROAD_EFFECT = r"(?:ngập (?:sâu|nặng)|bị ngập|chìm trong biển nước)"
REGIONAL_FLOOD_IMPACT = (
    r"(?:riu|barranc|rambla)(?:\s+[\w’'-]+){0,5}\s+"
    rf"{_OVERFLOW}|{_OVERFLOW} (?:el (?:riu|barranc)|la rambla)|"
    r"(?:carreteres|vies) inundades|carrers inundats|"
    r"inund(?:a|en|at) (?:les |diverses )?(?:carreteres|vies|carrers)|"
    r"sông(?:\s+[\w'-]+){0,4}\s+(?:đã )?tràn bờ|"
    r"gây ngập (?:nhiều |các |hàng loạt )?tuyến đường|"
    rf"đường(?:(?:\s+[\w'-]+){{0,5}}|\s+{VIETNAMESE_LOCALITY})\s+"
    rf"{VIETNAMESE_ROAD_EFFECT}"
)

REGIONAL_HAZARDS = {
    Disaster.EARTHQUAKE: re.compile(
        r"\b(?:terremotos?|sismos?|s[eé]ismes?|động đất|gempa(?: bumi)?|"
        rf"deprem(?:ler)?{TURKISH_EARTHQUAKE_ENDING})\b",
        re.I,
    ),
    Disaster.FLOOD: re.compile(
        r"\b(?:inundaci[oó]n(?:es)?|riadas?|inondations?|banjir|"
        r"lũ quét|lũ lụt|ngập lụt|mưa lũ|"
        rf"{REGIONAL_FLOOD_IMPACT}|{SPANISH_RIVER_RISE}|{GERMAN_FLOOD}|"
        r"enchentes?|enxurradas?|inundaç(?:ão|ões)|alagamentos?|"
        r"transbordamento\s+(?:de|do|da)\s+(?:(?:um|uma)\s+)?"
        r"(?:c[oó]rrego|rio|ribeir[aã]o)|"
        r"(?:caminos?|carreteras?|calles?|viviendas?|casas?|barrios?|pueblos?|zonas?)"
        r"\s+inundad[oa]s?)\b",
        re.I,
    ),
    Disaster.WILDFIRE: re.compile(
        r"\b(?:cháy rừng|incendios? forestal(?:es)?|"
        r"incendies? (?:de (?:la )?for[eê]t|forestiers?)|"
        r"kebakaran (?:hutan(?: dan lahan)?|lahan)|karhutla|"
        rf"{PORTUGUESE_VEGETATION_FIRE})\b",
        re.I,
    ),
    Disaster.LANDSLIDE: re.compile(
        r"\b(?:deslizamientos? de (?:tierra|ladera)|deslaves?|"
        r"colapsos? de (?:una?|la|el) (?:montañas?|laderas?|taludes?)|"
        r"sạt lở đất|glissements? de terrain|coul[eé]es? de boue|"
        r"(?:tanah )?longsor|deslizamentos?(?: de (?:terra|solo))?|"
        rf"desmoronamentos? de (?:terra|solo)|{GERMAN_SOIL_SLIDE}|{FRENCH_SOIL_SLIDE}|"
        rf"{FRENCH_MINE_SLIDE}|{TURKISH_SOIL_SLIDE})\b",
        re.I,
    ),
    Disaster.DROUGHT: re.compile(
        r"\b(?:sequ[ií]as?|s[eé]cheresses?|"
        r"kekeringan(?!\s+(?:kulit|mata|mulut)\b))\b",
        re.I,
    ),
    Disaster.TROPICAL_CYCLONE: re.compile(
        r"\b(?:hurac[aá]n(?:es)?|tif[oó]n(?:es)?|cicl[oó]n(?:es)?|"
        r"tormentas? tropicales?|ouragans?|typhons?|temp[eê]tes? tropicales?|"
        r"siklon tropis|badai tropis|topan)\b",
        re.I,
    ),
    Disaster.VOLCANIC_ERUPTION: re.compile(
        r"\b(?:erupci[oó]n(?:es)? volc[aá]nic[ao]s?|[eé]ruptions? volcaniques?|"
        r"(?:erupsi|letusan) gunung(?:\s*api)?|"
        r"gunung(?:\s+[^\W\d_][\w-]*){1,4}\s+(?:erupsi|meletus))\b",
        re.I,
    ),
}

# These scripts do not separate words with spaces. Latin word boundaries would
# silently miss a literal hazard embedded in an ordinary native sentence.
UNSEGMENTED_HAZARDS = {
    Disaster.FLOOD: re.compile(r"氾濫|洪水"),
    Disaster.TROPICAL_CYCLONE: re.compile(r"台風"),
    Disaster.LANDSLIDE: re.compile(r"山体崩塌|山體崩塌|落石|泥石流|ดิน(?:โคลน)?ถล่ม"),
}
