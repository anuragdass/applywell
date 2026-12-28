"""Answers of the person that count again where another form asks the very same."""

import hashlib
import re
from collections.abc import Sequence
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
    TextAnswer,
)
from applywell.schemas.application_forms import ApplicationForm, Question, SectionKind
from applywell.services.application_answers.about_the_person import asks_about_the_person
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
# Forms ask these of everyone in the words of a law.
_ABOUT_EVERY_APPLICANT: Final[frozenset[SectionKind]] = frozenset(("compliance", "demographic"))
_DIFFERS_BY_COUNTRY: Final[frozenset[NotForTheModel]] = frozenset(("work_permission", "pay"))
_POINTS_AT_THE_JOB: Final = re.compile(
    r"\b(?:us|we|our|ours|this|these|that|here|job|jobs|role|roles|position|positions|opening"
    r"|vacancy|office|offices|location|locations|company|organi[sz]ation|team|above|below"
    r"|previous|relevant|onboarding|attendance|in person|on ?site|hybrid|relocat\w*|commut\w*"
    r"|if (?:yes|no|so|not|other|applicable|you answered|you selected))\b"
)

_APPLYING: Final = re.compile(r"\bappl(?:y|ied|ying|ication)\b")


def question_key(question: Question, job: JobAsked) -> str | None:
    """The same for the same question on every form. None when its answer is for one job only."""
    if question.kind not in (*_WRITTEN_KINDS, *_CHOOSING_KINDS):
        return None
    topic = topic_for_the_person(question, job.company)
    asked = plain_words(f"{question.label} {question.description}")
    if is_for_one_employer(question):
        return None
    if not (
        asks_about_the_person(asked)
        or asks_about_permission(asked)
        or question.section in _ABOUT_EVERY_APPLICANT
    ):
        return None
    if _points_at_the_job(asked, job.company):
        return None
    by_country = topic in _DIFFERS_BY_COUNTRY
    if job.market is None if by_country else _APPLYING.search(asked):
        return None
    market = job.market if by_country else None
    way = "written" if question.kind in _WRITTEN_KINDS else "chosen"
    return hashlib.sha256("\n".join((way, market or "", asked)).encode()).hexdigest()


def answer_to_keep(question: Question, answer: PersonAnswer, job: JobAsked) -> GivenAnswer | None:
    key = question_key(question, job)
    value = _value_to_keep(question, answer)
    if key is None or value is None or _names_the_employer(value, job.company):
        return None
    return GivenAnswer(question_key=key, label=question.label, value=value)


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


def _points_at_the_job(asked: str, company: str | None) -> bool:
    return names_company(asked, company) or _POINTS_AT_THE_JOB.search(asked) is not None
