"""Text as it compares, without what cannot change its meaning."""

import unicodedata

_PUNCTUATION_VARIANTS = str.maketrans(
    {
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **dict.fromkeys("\u2018\u2019\u2032", "'"),
        **dict.fromkeys("\u201c\u201d\u2033", '"'),
    }
)


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_PUNCTUATION_VARIANTS).casefold()
