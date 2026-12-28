"""Writes the questions a person can expect, each tied to the job post and to their own facts.

Code refuses a question that names or counts what the job post does not, so that nothing about the
employer is made up. The person's own facts are shown in their own words.
"""

import secrets
from collections.abc import Iterable, Iterator, Sequence
from datetime import date
from typing import Final

from applywell.chains.interview import interview_questions_chain
from applywell.config import Settings
from applywell.schemas.interview_draft import InterviewDraft
from applywell.schemas.interviews import InterviewBasis, InterviewQuestion
from applywell.schemas.profile import ConfirmedFact, JobPreferences, Residence
from applywell.schemas.requirements import Requirement
from applywell.services.application_answers.known_facts import KnownFact, known_facts
from applywell.services.quoting.instructions import POSTING_ORDERS, find_orders
from applywell.services.quoting.word_proof import adds_a_number_or_name
from applywell.services.written_requirement import written_requirement

_LONGEST_QUESTION: Final = 300
_MOST_FACTS: Final = 3
_NOT_WORK: Final = (JobPreferences, Residence)


async def write_interview_questions(
    basis: InterviewBasis, *, today: date, settings: Settings
) -> tuple[InterviewQuestion, ...]:
    """Empty when the job post names nothing that could be asked about."""
    wanted = [
        one
        for one in (basis.asked.requirements if basis.asked else ())
        if not find_orders(f"{written_requirement(one)}\n{one.evidence}", POSTING_ORDERS)
    ]
    if not wanted or find_orders(basis.title, POSTING_ORDERS):
        return ()
    known = _what_the_person_did(basis.facts, today, settings)
    draft = await interview_questions_chain(settings).ainvoke(
        {
            "job": "\n".join(
                (f"Job title: {basis.title}", *_numbered(map(written_requirement, wanted)))
            ),
            "facts": "\n".join(_numbered(fact.text for fact in known)) or "(nothing)",
            "nonce": secrets.token_hex(8),
        }
    )
    return tuple(_sound(draft, basis.title, wanted, known))


def _what_the_person_did(
    facts: Sequence[ConfirmedFact], today: date, settings: Settings
) -> tuple[KnownFact, ...]:
    work = [fact for fact in facts if not isinstance(fact.value, _NOT_WORK)]
    known = known_facts(work, today=today, max_bytes=settings.application_facts_max_bytes)
    return tuple(fact for fact in known if fact.fact_ids)


def _numbered(texts: Iterable[str]) -> Iterator[str]:
    return (f"{number}| {text}" for number, text in enumerate(texts, 1))


def _sound(
    draft: InterviewDraft, title: str, wanted: Sequence[Requirement], known: Sequence[KnownFact]
) -> Iterator[InterviewQuestion]:
    asked: set[int] = set()
    for one in draft.questions:
        text = " ".join(one.question.split())
        if one.asked_for in asked or not 1 <= one.asked_for <= len(wanted):
            continue
        requirement = wanted[one.asked_for - 1]
        said = f"{title}\n{written_requirement(requirement)}\n{requirement.evidence}"
        if not _is_a_question(text) or adds_a_number_or_name(text, said):
            continue
        asked.add(one.asked_for)
        useful = [known[number - 1] for number in one.facts if 1 <= number <= len(known)]
        lines = dict.fromkeys(fact.whole_text for fact in useful)
        yield InterviewQuestion(
            text=text,
            asked_for=requirement.evidence,
            from_the_profile=tuple(lines)[:_MOST_FACTS],
        )


def _is_a_question(text: str) -> bool:
    return 0 < len(text) <= _LONGEST_QUESTION and not find_orders(text, POSTING_ORDERS)
