"""Chooses whom to write to from the addresses that a lookup service lists for an employer."""

import re
from collections.abc import Sequence
from typing import Final

from pydantic import ValidationError

from applywell.schemas.hunter import HunterCompany, HunterEmail, HunterSource
from applywell.schemas.recruiter_contact import SHOWN_WORDS_MAX_LENGTH, RecruiterContact
from applywell.services.quoting.word_proof import words_of

_LEAST_CONFIDENCE: Final = 70
_LEGAL_ENDINGS: Final = frozenset(
    (
        "co",
        "company",
        "corp",
        "corporation",
        "gmbh",
        "inc",
        "incorporated",
        "limited",
        "llc",
        "llp",
        "ltd",
        "plc",
        "private",
        "pvt",
    )
)
_HIRES: Final = re.compile(r"\b(?:recruit\w*|talent|hiring|staffing|sourcer)\b", re.IGNORECASE)
_OF_HIRING: Final = re.compile(
    r"(?:careers?|jobs?|hiring|recruit\w*|talent|hr|people|apply|join)(?:[._+-].*)?", re.IGNORECASE
)


def company_words(name: str) -> tuple[str, ...]:
    """A name as it compares, without the form of the company at its end."""
    words = list(words_of(name))
    while len(words) > 1 and words[-1] in _LEGAL_ENDINGS:
        words.pop()
    return tuple(words)


def choose_listed_contact(company: str, listed: HunterCompany) -> RecruiterContact | None:
    """None unless the service speaks of this very employer and names someone who hires."""
    is_the_employer = company_words(company) == company_words(listed.organization or "")
    if not is_the_employer or listed.webmail or listed.disposable:
        return None
    for one in sorted(listed.emails, key=_preference):
        page = _page(one.sources)
        if page is None or not _is_of_hiring(one) or not _is_likely_right(one):
            continue
        try:
            return RecruiterContact(
                address=one.value,
                source="lookup",
                first_name=one.first_name if one.type == "personal" else None,
                shown=(one.position or "")[:SHOWN_WORDS_MAX_LENGTH],
                page=page,
            )
        except ValidationError:
            continue
    return None


def _is_of_hiring(one: HunterEmail) -> bool:
    if one.type == "personal":
        return _HIRES.search(one.position or "") is not None
    return _OF_HIRING.fullmatch(one.value.partition("@")[0]) is not None


def _is_likely_right(one: HunterEmail) -> bool:
    status = one.verification.status if one.verification else None
    return (
        one.provenance == "found"
        and status != "invalid"
        and (one.confidence or 0) >= _LEAST_CONFIDENCE
    )


def _preference(one: HunterEmail) -> tuple[bool, int]:
    """An address of the team before one person, then the surest."""
    return one.type == "personal", -(one.confidence or 0)


def _page(sources: Sequence[HunterSource]) -> str | None:
    """Where anyone can still see it."""
    return next(
        (one.uri for one in sources if one.still_on_page and one.uri.startswith("http")), None
    )
