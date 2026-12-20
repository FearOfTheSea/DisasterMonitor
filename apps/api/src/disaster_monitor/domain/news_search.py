"""Bound alternate searches without splitting letters from their combining marks."""

import re
import unicodedata

_UNSEGMENTED = re.compile(r"[\u0e01-\u0e5b\u3041-\u30ff\u3400-\u9fff]")


def search_words(text: str) -> list[str]:
    if text.strip().casefold() == "article title unavailable":
        return []
    cleaned = "".join(
        char
        if char.isalnum() or char in "_'-" or unicodedata.category(char).startswith("M")
        else " "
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
