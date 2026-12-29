"""Writes the email to a recruiter.

Code writes who the person is and what they applied for. The model adds a few sentences about what
they have done, each tied to confirmed facts. Code refuses a sentence with a number, a name or a
requirement that its facts do not hold, a second call has to find it proven, and the person reads
the email before it goes. One that nobody reads first has no sentence of the model in it: there
the model only picks which points of the profile are quoted.
"""

import re
import secrets
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

from applywell.chains.recruiter_letter import review_letter_chain, write_letter_chain
from applywell.config import Settings
from applywell.schemas.letter_draft import DraftedSentence, LetterDraft
from applywell.schemas.profile import ConfirmedFact, FullName, Phone
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import BODY_MAX_LENGTH, EmailText, LetterBasis
from applywell.schemas.requirements import Requirement
from applywell.services.application_answers.known_facts import KnownFact, facts_about_work
from applywell.services.quoting.instructions import POSTING_ORDERS, find_orders
from applywell.services.quoting.word_proof import adds_a_number_or_name, words_of
from applywell.services.resume_document import NoNameError
from applywell.services.written_requirement import written_requirement

_MOST_SENTENCES: Final = 3
_LONGEST_SENTENCE: Final = 300
_LONGEST_TITLE: Final = 120
_COMMENT: Final = re.compile(r",\s+(?:(?:and|thus|thereby|while)\s+)?([a-z]+ing)\b.*$")
_FIRST_PERSON: Final = frozenset(("i", "ve", "m"))


@dataclass(frozen=True, slots=True)
class _Told:
    text: str
    facts: tuple[KnownFact, ...]


async def write_letter(
    basis: LetterBasis,
    contact: RecruiterContact,
    *,
    is_read_first: bool,
    today: date,
    settings: Settings,
) -> EmailText:
    names = [fact.value.name for fact in basis.facts if isinstance(fact.value, FullName)]
    if not names:
        raise NoNameError
    title = _title(basis.title)
    company = f" at {basis.company}" if basis.company else ""
    before = (
        f"Hello{f' {contact.first_name}' if contact.first_name else ''},",
        f"I have applied for the job {title}{company}.",
    )
    after = (
        "My resume is attached, and I am glad to answer any questions.",
        "\n".join(("Kind regards,", names[0], *_phone(basis.facts))),
    )
    room = BODY_MAX_LENGTH - len("\n\n".join((*before, "", *after)))
    told = await _what_the_person_did(
        basis, today, settings, quotes_within=None if is_read_first else room
    )
    return EmailText(
        subject=f"Application for {title}: {names[0]}",
        body="\n\n".join(filter(None, (*before, told, *after))),
    )


def _title(title: str) -> str:
    """On one line, since it stands in the subject."""
    line = " ".join("".join(one if one.isprintable() else " " for one in title).split())
    if len(line) <= _LONGEST_TITLE:
        return line
    cut = line[: _LONGEST_TITLE - 1]
    return f"{cut.rpartition(' ')[0] or cut}\u2026"


def _phone(facts: Sequence[ConfirmedFact]) -> Iterator[str]:
    return (fact.value.number for fact in facts if isinstance(fact.value, Phone))


async def _what_the_person_did(
    basis: LetterBasis, today: date, settings: Settings, *, quotes_within: int | None
) -> str:
    wanted = [
        one
        for one in (basis.asked.requirements if basis.asked else ())
        if not find_orders(written_requirement(one), POSTING_ORDERS)
    ]
    known = facts_about_work(
        basis.facts, today=today, max_bytes=settings.application_facts_max_bytes
    )
    if not known or find_orders(basis.title, POSTING_ORDERS):
        return ""
    draft = await write_letter_chain(settings).ainvoke(
        {
            "job": "\n".join((f"Job title: {basis.title}", *map(written_requirement, wanted))),
            "facts": "\n".join(f"{number}| {one.text}" for number, one in enumerate(known, 1)),
            "nonce": secrets.token_hex(8),
        }
    )
    if quotes_within is not None:
        return _quoted(draft, known, quotes_within)
    possible = tuple(_possible(draft, wanted, known))[:_MOST_SENTENCES]
    return " ".join(one.text for one in await _true_ones(possible, settings))


def _quoted(draft: LetterDraft, known: Sequence[KnownFact], room: int) -> str:
    cited = (
        known[number - 1]
        for one in draft.sentences
        for number in one.facts
        if 1 <= number <= len(known)
    )
    points = tuple(dict.fromkeys(fact.own_words for fact in cited if fact.own_words))
    quoted = ""
    for point in points[:_MOST_SENTENCES]:
        longer = f"{quoted or 'From my work so far:'}\n- {point}"
        quoted = longer if len(longer) <= room else quoted
    return quoted


def _possible(
    draft: LetterDraft, wanted: Sequence[Requirement], known: Sequence[KnownFact]
) -> Iterator[_Told]:
    for one in draft.sentences:
        numbers = tuple(dict.fromkeys(one.facts))
        if not numbers or not all(1 <= number <= len(known) for number in numbers):
            continue
        facts = tuple(known[number - 1] for number in numbers)
        told = " ".join(fact.whole_text for fact in facts)
        text = _without_comment(_sentence(one), told)
        if text and _keeps_to(text, told, wanted):
            yield _Told(text, facts)


def _sentence(one: DraftedSentence) -> str:
    text = " ".join(one.text.split())
    if not text or len(text) > _LONGEST_SENTENCE or find_orders(text, POSTING_ORDERS):
        return ""
    return text if text.endswith(".") else f"{text}."


def _without_comment(text: str, facts: str) -> str:
    """Models like to end on what something led to, such as ", improving the process"."""
    comment = _COMMENT.search(text)
    if comment is None or _says(facts, comment[1]):
        return text
    return f"{text[: comment.start()]}."


def _keeps_to(text: str, facts: str, wanted: Sequence[Requirement]) -> bool:
    if adds_a_number_or_name(text, facts, allowed=_FIRST_PERSON):
        return False
    asked = (one.name for requirement in wanted for one in requirement.any_of if one.name)
    return not any(_says(text, name) and not _says(facts, name) for name in asked)


def _says(text: str, name: str) -> bool:
    return f" {' '.join(words_of(name))} " in f" {' '.join(words_of(text))} "


async def _true_ones(told: tuple[_Told, ...], settings: Settings) -> tuple[_Told, ...]:
    if not told:
        return ()
    review = await review_letter_chain(settings).ainvoke(
        {
            "sentences": "\n\n".join(
                f"Sentence {number}: {one.text}\nFacts:\n"
                + "\n".join(f"  - {fact.whole_text}" for fact in one.facts)
                for number, one in enumerate(told, 1)
            )
        }
    )
    said = {
        number: [one.proven for one in review.verdicts if one.sentence == number]
        for number in range(1, len(told) + 1)
    }
    return tuple(one for number, one in enumerate(told, 1) if said[number] == [True])
