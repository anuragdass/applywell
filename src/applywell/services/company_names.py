"""The name of a company as people write it, without its legal form."""

import re
from typing import Final

from applywell.services.quoting.word_proof import words_of

_LEGAL_FORM: Final = (
    r"(?:ag|bv|co|company|corp|corporation|gmbh|inc|incorporated|limited|ltd|plc|private|pte|pty|pvt"
    r"|(?:l\.?l\.?c|l\.?l\.?p|l\.?p|p\.?l\.?l\.?c|p\.?c|o\.?p\.?c|s\.?a)"
    r"|p(?=[.)\s]+(?:ltd|limited)\b))"
)
_LEGAL_FORMS_AT_THE_END: Final = re.compile(
    rf"(?:[\s,(]+(?:and|&))?(?:[\s,.()]+{_LEGAL_FORM}\b)+[\s.)]*$", re.IGNORECASE
)


def without_legal_form(name: str) -> str:
    """Such as "Example Orchard" for "Example Orchard Pvt. Ltd."."""
    return _LEGAL_FORMS_AT_THE_END.sub("", name.strip())


def company_words(name: str) -> tuple[str, ...]:
    """A name as it compares."""
    return words_of(without_legal_form(name))
