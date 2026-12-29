"""Answers of the person that count again where another form asks the very same."""

import calendar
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
from applywell.schemas.profile import ConfirmedFact, work_eligibility_kind
from applywell.services.application_answers.about_the_person import rests_on
from applywell.services.application_answers.kept_with_facts import (
    Basis,
    counts_until,
    facts_key,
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
_MONTHS: Final = (*calendar.month_name, *calendar.month_abbr)
_SIGN_IN_A_NAME: Final = re.compile(r"(?<!\d)[+#\u266f]")


_TIME_ZONE: Final = re.compile(r"\btime ?zone\b")
_PASSES_WITH_ITS_DAY: Final[frozenset[RestsOn]] = frozenset(
    ("job", "skill", "certificate", "permission", "situation")
)
_NAMES_A_DAY: Final = re.compile(
    rf"\b(?:19|20)\d\d\b|\d/\d|\b(?:next|tomorrow|{'|'.join(filter(None, _MONTHS))})\b",
    re.IGNORECASE,
)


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
    if not _stays_true(value, basis):
        return None
    return GivenAnswer(
        question_key=key,
        label=question.label,
        value=value,
        rests_on=basis.part,
        about=basis.about,
        facts_key=facts_key(basis, facts),
        counts_until=counts_until(basis, facts, today=today),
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


def _stays_true(value: GivenValue, basis: Basis) -> bool:
    """Everybody comes of age, and a day that was named passes."""
    said = [value.text] if isinstance(value, GivenText) else list(value.labels)
    if basis.part == "age":
        return all(plain_words(one).startswith("yes") for one in said)
    return basis.part not in _PASSES_WITH_ITS_DAY or not any(map(_NAMES_A_DAY.search, said))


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
