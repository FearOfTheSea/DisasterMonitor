"""Bound alternate searches without splitting letters from their combining marks."""

import re
import unicodedata

_UNSEGMENTED = re.compile(r"[\u0e01-\u0e5b\u3041-\u30ff\u3400-\u9fff]")
MAX_QUERY_CHARS = 300
MAX_QUERY_WORDS = 32


def search_character(char: str) -> bool:
    return char.isalnum() or char in "_'-" or unicodedata.category(char).startswith("M")


def bounded_query(query: str) -> str:
    """Shorten alternate search text without leaving a partial quoted phrase."""
    if len(query) <= MAX_QUERY_CHARS and len(query.split()) <= MAX_QUERY_WORDS:
        return query
    text = " ".join(query.replace('"', "").split()[:MAX_QUERY_WORDS])
    if len(text) <= MAX_QUERY_CHARS:
        return text
    # Prefer a word boundary, except for long unsegmented headlines.
    boundary = text.rfind(" ", 0, MAX_QUERY_CHARS + 1)
    return text[: boundary if boundary > 0 else MAX_QUERY_CHARS]


def search_words(text: str) -> list[str]:
    if text.strip().casefold() == "article title unavailable":
        return []
    cleaned = "".join(
        char if search_character(char) else " "
        for char in unicodedata.normalize("NFC", text)
    )
    return cleaned.split() if any(c.isalnum() for c in cleaned) else []


def specific_caption(words: list[str]) -> bool:
    # Long Thai, Chinese and Japanese headlines can be a single token.
    return (
        sum(any(c.isalnum() for c in word) for word in words) >= 4
        or sum(
            c.isalpha() and bool(_UNSEGMENTED.fullmatch(c))
            for word in words
            for c in word
        )
        >= 10
    )
