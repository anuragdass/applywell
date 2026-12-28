"""How large a part in something a sentence claims for the person."""

import re
from typing import Final

_HELPED: Final = re.compile(
    r"\b(?:help|assist|support|contribut|participat|shadow)\w*|\bpart\s+(?:of|in)\b", re.IGNORECASE
)
_WITH_OTHERS: Final = re.compile(
    r"\b(?:teams?|colleagues?|together|jointly|group|co-?\w+ed|alongside|we|our)\b", re.IGNORECASE
)
_LED: Final = re.compile(
    r"\b(?:led|leads?|leading|leader\w*|manag\w+|direct(?:ed|ing|or)|head(?:ed|ing)|own(?:ed|ing|er)"
    r"|oversaw|oversee\w*|supervis\w+|spearhead\w*|architect\w*|drove|driv(?:e|ing)|found(?:ed|er)"
    r"|pioneer\w*|solely|single-?handed\w*|expert\w*|master\w*|successful\w*)\b",
    re.IGNORECASE,
)


def claims_a_larger_role(text: str, source: str) -> bool:
    """Whether a helper turns into the one who did it, a team into one person, or anyone into a
    leader or an expert."""
    led = _LED.search(source) is not None
    if _LED.search(text) and not led:
        return True
    if _HELPED.search(source):
        return not _HELPED.search(text)
    return (
        not led
        and bool(_WITH_OTHERS.search(source))
        and not (_WITH_OTHERS.search(text) or _HELPED.search(text))
    )
