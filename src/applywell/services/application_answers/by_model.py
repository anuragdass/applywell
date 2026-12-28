"""The second pass over a form: the model answers from confirmed facts, and is checked twice.

Code first refuses what names no fact, takes a choice that is not offered or is not proven by the
facts it names. A second call then sees each answer with its facts alone and
has to find it proven. What fails either check is left to the person.
"""

import secrets
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final

from applywell.chains.application_answers import answer_form_chain, review_answers_chain
from applywell.config import Settings
from applywell.schemas.application_answers import Answered
from applywell.schemas.application_forms import Question
from applywell.schemas.profile import ConfirmedFact
from applywell.services.application_answers.answer_proof import ProposedAnswer
from applywell.services.application_answers.draft_check import check_draft
from applywell.services.application_answers.form_text import batches, written_question
from applywell.services.application_answers.known_facts import KnownFact, known_facts
from applywell.services.quoting.instructions import POSTING_ORDERS, find_orders

_QUESTIONS_AT_ONCE: Final = 15


async def answer_by_model(
    questions: Sequence[Question],
    facts: Sequence[ConfirmedFact],
    *,
    today: date,
    settings: Settings,
) -> Mapping[str, Answered]:
    """The proven answers by question. A question that is missing has none."""
    known = known_facts(facts, today=today, max_bytes=settings.application_facts_max_bytes)
    max_bytes = settings.application_questions_max_bytes
    askable = [question for question in questions if _can_be_asked(question, max_bytes)]
    answered: dict[str, Answered] = {}
    for batch in batches(askable, max_bytes=max_bytes, max_questions=_QUESTIONS_AT_ONCE):
        proposed = await _propose(batch, known, today, settings)
        for answer in await _proven(proposed, today, settings):
            answered[answer.question.id] = Answered(
                question_id=answer.question.id,
                value=answer.value,
                origin="model",
                fact_ids=tuple(
                    dict.fromkeys(fact_id for fact in answer.facts for fact_id in fact.fact_ids)
                ),
            )
    return answered


def _can_be_asked(question: Question, max_bytes: int) -> bool:
    written = written_question(1, question)
    return len(written.encode()) <= max_bytes and not find_orders(written, POSTING_ORDERS)


async def _propose(
    batch: Sequence[Question], known: Sequence[KnownFact], today: date, settings: Settings
) -> tuple[ProposedAnswer, ...]:
    draft = await answer_form_chain(settings).ainvoke(
        {
            "today": today.isoformat(),
            "facts": "\n".join(f"{number}| {fact.text}" for number, fact in enumerate(known, 1)),
            "questions": "\n".join(
                written_question(number, question) for number, question in enumerate(batch, 1)
            ),
            "nonce": secrets.token_hex(8),
        }
    )
    # A question answered twice was not understood.
    given = [answer.question for answer in draft.answers]
    checked = (
        check_draft(batch[answer.question - 1], answer, known)
        for answer in draft.answers
        if 1 <= answer.question <= len(batch) and given.count(answer.question) == 1
    )
    return tuple(answer for answer in checked if answer is not None)


async def _proven(
    proposed: Sequence[ProposedAnswer], today: date, settings: Settings
) -> tuple[ProposedAnswer, ...]:
    if not proposed:
        return ()
    review = await review_answers_chain(settings).ainvoke(
        {
            "today": today.isoformat(),
            "answers": "\n\n".join(
                _with_its_facts(number, answer) for number, answer in enumerate(proposed, 1)
            ),
            "nonce": secrets.token_hex(8),
        }
    )
    said = {
        number: [one.proven for one in review.verdicts if one.question == number]
        for number in range(1, len(proposed) + 1)
    }
    return tuple(answer for number, answer in enumerate(proposed, 1) if said[number] == [True])


def _with_its_facts(number: int, answer: ProposedAnswer) -> str:
    facts = "\n".join(f"  - {fact.whole_text}" for fact in answer.facts)
    return f"{written_question(number, answer.question)}\nAnswer: {answer.words}\nFacts:\n{facts}"
