"""Answers of the person that count again where another form asks the very same."""

import hashlib
import re
import unicodedata
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Final

from applywell.schemas.application_answers import (
    Answered,
    AnswerValue,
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
from applywell.schemas.profile import ConfirmedFact, work_eligibility_kind
from applywell.services.application_answers.about_the_person import rests_on
from applywell.services.application_answers.kept_with_facts import (
    Basis,
    counts_until,
    facts_key,
)
from applywell.services.application_answers.passing_days import (
    Holds,
    how_long_it_holds,
    names_a_time,
)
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
# For answers of which it is not known what they go with, or that a day overtakes.
_FOR_WHAT_WAS_WRITTEN: Final = timedelta(days=90)
_WITHOUT_A_DAY: Final = timedelta(days=30)
_WITH_A_DAY: Final = timedelta(days=14)
_TIME_ZONE: Final = re.compile(r"\btime ?zone\b")


def question_key(question: Question, job: JobAsked) -> str | None:
    """The same for the same question on every form. None when its answer is for one job only."""
    if question.kind not in (*_WRITTEN_KINDS, *_CHOOSING_KINDS):
        return None
    asked = plain_words(f"{question.label} {question.description}")
    basis = basis_of(question, job)
    if basis is None or is_for_one_employer(question) or names_company(asked, job.company):
        return None
    # Cities on a list share their names with others, which the next list may mean.
    is_a_place = basis.part == "home" and _TIME_ZONE.search(asked) is None
    if is_a_place and question.kind in _CHOOSING_KINDS:
        return None
    topic = topic_for_the_person(question, job.company)
    by_country = basis.part == "permission" or topic in _DIFFERS_BY_COUNTRY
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
    key, basis = question_key(question, job), basis_of(question, job)
    value = _value_to_keep(question, answer)
    if key is None or basis is None or value is None or _names_the_employer(value, job.company):
        return None
    words = _words_of(value)
    if _holds(words, basis, facts) is Holds.UNTIL_IT_PASSES:
        return None
    return GivenAnswer(
        question_key=key,
        label=question.label,
        value=value,
        rests_on=basis.part,
        about=basis.about,
        facts_key=facts_key(basis, facts),
        counts_until=_last_day(words, basis, facts, today),
    )


def still_counts(given: GivenAnswer, facts: Sequence[ConfirmedFact], *, today: date) -> bool:
    """One that was to count for longer than it would now was kept by rules that have changed."""
    basis, words = Basis(given.rests_on, given.about), _words_of(given.value)
    return (
        today <= given.counts_until <= _last_day(words, basis, facts, today)
        and _holds(words, basis, facts) is not Holds.UNTIL_IT_PASSES
        and given.facts_key == facts_key(basis, facts)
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


def last_day_in_its_application(
    question: Question,
    answer: AnswerValue,
    job: JobAsked,
    facts: Sequence[ConfirmedFact],
    today: date,
) -> date:
    """An application can wait for long, and its answers then say what was true once."""
    basis, words = basis_of(question, job), _words_in(question, answer)
    if question.kind == "long_text":
        return today + _FOR_WHAT_WAS_WRITTEN
    if basis is not None:
        return _last_day(words, basis, facts, today)
    return today + (_WITH_A_DAY if any(map(names_a_time, words)) else _WITHOUT_A_DAY)


def basis_of(question: Question, job: JobAsked) -> Basis | None:
    """None when it is not known what in the profile the answer goes with, if anything."""
    if _SIGN_IN_A_NAME.search(unicodedata.normalize("NFKC", question.label)):
        return None
    explained = question.section in _EXPLAINED_BY_LAW
    itself = plain_words(
        question.label if explained else f"{question.label} {question.description}"
    )
    part = "permission" if asks_about_permission(itself) else rests_on(itself)
    match part:
        case None:
            return None
        case "permission":
            return Basis(part, work_eligibility_kind(job.market) if job.market else None)
        case "skill" | "language" | "certificate" | "link":
            return Basis(part, itself)
        case _:
            return Basis(part)


def _last_day(
    words: Sequence[str], basis: Basis, facts: Sequence[ConfirmedFact], today: date
) -> date:
    latest = counts_until(basis, facts, today=today)
    match _holds(words, basis, facts):
        case Holds.UNTIL_IT_PASSES:
            return min(latest, today + _WITH_A_DAY)
        case Holds.FOR_AN_UNKNOWN_TIME:
            return min(latest, today + _WITHOUT_A_DAY)
        case Holds.AS_LONG_AS_THE_PROFILE:
            return latest


def _holds(words: Sequence[str], basis: Basis, facts: Sequence[ConfirmedFact]) -> Holds:
    return min(
        (how_long_it_holds(one, basis, facts) for one in words),
        default=Holds.AS_LONG_AS_THE_PROFILE,
    )


def _words_in(question: Question, answer: AnswerValue) -> tuple[str, ...]:
    match answer:
        case TextAnswer(text=text):
            return (text,)
        case ChoiceAnswer(choice_ids=chosen, free_text=beside):
            labels = (one.label for one in question.choices if one.id in chosen)
            return (*labels, *((beside,) if beside else ()))
        case _:
            return ()


def _words_of(value: GivenValue) -> tuple[str, ...]:
    return (value.text,) if isinstance(value, GivenText) else value.labels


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


def _value_to_keep(question: Question, answer: AnswerValue) -> GivenValue | None:
    match answer:
        case TextAnswer(text=text):
            return GivenText(text=text)
        case ChoiceAnswer(choice_ids=chosen, free_text=None):
            labels = {choice.id: choice.label for choice in question.choices}
            return GivenChoices(labels=tuple(labels[one] for one in chosen))
        case _:
            return None


def _names_the_employer(value: GivenValue, company: str | None) -> bool:
    return may_name_company("\n".join(_words_of(value)), company)
