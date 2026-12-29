"""Answers of the person that count again where another form asks the very same."""

import hashlib
import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from typing import Final

from applywell.schemas.application_answers import (
    Answered,
    ChoiceAnswer,
    ForTheModel,
    ForThePerson,
    GivenAnswer,
    GivenChoices,
    GivenText,
    GivenValue,
    NotForTheModel,
    PersonAnswer,
    QuestionOutcome,
    RestsOn,
    TextAnswer,
)
from applywell.schemas.application_forms import ApplicationForm, Question, SectionKind
from applywell.schemas.profile import ConfirmedFact
from applywell.services.application_answers.about_the_person import rests_on
from applywell.services.application_answers.kept_with_facts import facts_key
from applywell.services.application_answers.topics import (
    is_for_one_employer,
    topic_for_the_person,
)
from applywell.services.application_answers.wording import (
    is_a_number,
    may_name_company,
    names_company,
    plain_words,
)
from applywell.services.application_answers.work_permission import (
    JobAsked,
    asks_about_permission,
)

# A long text is written for the employer who asks.
_WRITTEN_KINDS: Final = ("short_text", "number", "location")
_CHOOSING_KINDS: Final = ("single_choice", "multiple_choice", "yes_no")
# Below such a question a form explains the law, which changes nothing about the answer.
_EXPLAINED_BY_LAW: Final[frozenset[SectionKind]] = frozenset(("compliance", "demographic"))
_DIFFERS_BY_COUNTRY: Final[frozenset[NotForTheModel]] = frozenset(("work_permission", "pay"))
# In plain words C, C++ and C# are one, and so are Security+ and security. "5+ years" is not meant.
_SIGN_IN_A_NAME: Final = re.compile(r"(?<!\d)[+#\u266f]")


def question_key(question: Question, job: JobAsked) -> str | None:
    """The same for the same question on every form. None when its answer is for one job only."""
    if question.kind not in (*_WRITTEN_KINDS, *_CHOOSING_KINDS):
        return None
    asked = plain_words(f"{question.label} {question.description}")
    part = _part_of_the_profile(question)
    if part is None or is_for_one_employer(question) or names_company(asked, job.company):
        return None
    # Cities on a list share their names with others, which the next list may mean.
    if part == "home" and question.kind in _CHOOSING_KINDS:
        return None
    topic = topic_for_the_person(question, job.company)
    by_country = part == "permission" or topic in _DIFFERS_BY_COUNTRY
    if by_country and job.market is None:
        return None
    market = job.market if by_country else None
    way = "written" if question.kind in _WRITTEN_KINDS else "chosen"
    return hashlib.sha256("\n".join((way, market or "", asked)).encode()).hexdigest()


def answer_to_keep(
    question: Question,
    answer: PersonAnswer,
    job: JobAsked,
    facts: Sequence[ConfirmedFact],
    *,
    today: date,
) -> GivenAnswer | None:
    key, part = question_key(question, job), _part_of_the_profile(question)
    value = _value_to_keep(question, answer)
    if key is None or part is None or value is None or _names_the_employer(value, job.company):
        return None
    return GivenAnswer(
        question_key=key,
        label=question.label,
        value=value,
        rests_on=part,
        facts_key=facts_key(part, facts, today=today),
    )


def recall_given(
    form: ApplicationForm,
    outcomes: Sequence[QuestionOutcome],
    given: Sequence[GivenAnswer],
    job: JobAsked,
) -> tuple[QuestionOutcome, ...]:
    """Only for what is still open, so that nothing the profile says now is overruled."""
    questions = {question.id: question for question in form.questions}
    kept = {answer.question_key: answer.value for answer in given}
    return tuple(
        _recalled(questions[outcome.question_id], kept.get(key), outcome)
        if isinstance(outcome, ForTheModel | ForThePerson)
        and (key := question_key(questions[outcome.question_id], job))
        else outcome
        for outcome in outcomes
    )


def _part_of_the_profile(question: Question) -> RestsOn | None:
    if _SIGN_IN_A_NAME.search(unicodedata.normalize("NFKC", question.label)):
        return None
    explained = question.section in _EXPLAINED_BY_LAW
    itself = plain_words(
        question.label if explained else f"{question.label} {question.description}"
    )
    return "permission" if asks_about_permission(itself) else rests_on(itself)


def _recalled(
    question: Question, value: GivenValue | None, outcome: QuestionOutcome
) -> QuestionOutcome:
    fitting = None if value is None else _fitting(question, value)
    if fitting is None:
        return outcome
    return Answered(question_id=question.id, value=fitting, origin="given_before")


def _fitting(question: Question, value: GivenValue) -> PersonAnswer | None:
    match value:
        case GivenText(text=text):
            fits = question.kind != "number" or is_a_number(text)
            return TextAnswer(text=text) if question.kind in _WRITTEN_KINDS and fits else None
        case GivenChoices(labels=labels):
            return _same_choices(question, labels)


def _same_choices(question: Question, labels: Sequence[str]) -> ChoiceAnswer | None:
    """All that was chosen has to be on offer again, each once, or the question is another one."""
    if len(labels) > 1 and question.kind != "multiple_choice":
        return None
    offered = [(plain_words(choice.label), choice) for choice in question.choices]
    found = [[one for words, one in offered if words == plain_words(label)] for label in labels]
    if any(len(same) != 1 or same[0].takes_free_text for same in found):
        return None
    return ChoiceAnswer(choice_ids=tuple(same[0].id for same in found))


def _value_to_keep(question: Question, answer: PersonAnswer) -> GivenValue | None:
    match answer:
        case TextAnswer(text=text):
            return GivenText(text=text)
        case ChoiceAnswer(choice_ids=chosen, free_text=None):
            labels = {choice.id: choice.label for choice in question.choices}
            return GivenChoices(labels=tuple(labels[one] for one in chosen))
        case _:
            return None


def _names_the_employer(value: GivenValue, company: str | None) -> bool:
    written = value.text if isinstance(value, GivenText) else "\n".join(value.labels)
    return may_name_company(written, company)
