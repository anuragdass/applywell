"""Answers that are copied from the account and the profile as they are."""

from collections.abc import Callable, Mapping
from typing import Final
from uuid import UUID

from applywell.schemas.application_answers import (
    Answered,
    AnswerOrigin,
    AnswerValue,
    HistoryAnswer,
    ResumeAnswer,
    TextAnswer,
)
from applywell.schemas.application_forms import Question
from applywell.schemas.career import Education, Job, Link
from applywell.schemas.profile import ConfirmedFact, FullName, Phone, Residence
from applywell.schemas.resume_facts import LinkKind
from applywell.services.application_answers.applicant import Applicant
from applywell.services.application_answers.wording import plain_words
from applywell.services.countries import country_names
from applywell.services.places import place_words

_NAMES_OF_LINKS: Final[Mapping[LinkKind, tuple[str, ...]]] = {
    "linkedin": ("linkedin",),
    "github": ("github",),
    "portfolio": ("portfolio", "website", "personal website", "portfolio website"),
}
_LINK_LABELS: Final[Mapping[str, LinkKind]] = {
    f"{name}{ending}": kind
    for kind, names in _NAMES_OF_LINKS.items()
    for name in names
    for ending in ("", " profile", " url", " link", " profile url", " profile link")
}
_LINKS_OF_LEVER: Final = "urls["
_RESUME: Final = ("resume", "_systemfield_resume")
_PHONE_LABELS: Final = ("phone", "phone number", "mobile number")
_FIRST_AND_LAST: Final = 2


def copy_answer(question: Question, applicant: Applicant) -> Answered | None:
    match question.kind:
        case "file":
            return _resume(question, applicant)
        case "education_history":
            return _history(question, applicant, Education)
        case "employment_history":
            return _history(question, applicant, Job)
        case "short_text" | "location":
            return _written(question, applicant)
        case _:
            return None


def asks_for_the_resume(question: Question) -> bool:
    return question.kind == "file" and question.id in _RESUME


def takes_text_instead(question: Question) -> bool:
    return any(field.kind == "long_text" for field in question.alternatives)


def is_only_copied(question: Question) -> bool:
    """Whether the question asks for something the profile either states or does not."""
    return (
        question.id in _STANDARD_FIELDS
        or question.id.startswith(_LINKS_OF_LEVER)
        or plain_words(question.label) in (*_LINK_LABELS, *_PHONE_LABELS)
    )


def _written(question: Question, applicant: Applicant) -> Answered | None:
    asks_for_phone = plain_words(question.label) in _PHONE_LABELS
    copy = _STANDARD_FIELDS.get(question.id, _phone if asks_for_phone else _link)
    return copy(question, applicant)


def _email(question: Question, applicant: Applicant) -> Answered | None:
    return _answered(question, TextAnswer(text=applicant.email), "account")


def _whole_name(question: Question, applicant: Applicant) -> Answered | None:
    fact = applicant.single("full_name")
    if fact is None or not isinstance(fact.value, FullName):
        return None
    return _from_fact(question, fact, fact.value.name)


def _part_of_name(question: Question, applicant: Applicant, part: int) -> Answered | None:
    fact = applicant.single("full_name")
    if fact is None or not isinstance(fact.value, FullName):
        return None
    # Which words of a longer name are the last name is for the person to say.
    words = fact.value.name.split()
    if len(words) != _FIRST_AND_LAST:
        return None
    return _from_fact(question, fact, words[part])


def _first_name(question: Question, applicant: Applicant) -> Answered | None:
    return _part_of_name(question, applicant, 0)


def _last_name(question: Question, applicant: Applicant) -> Answered | None:
    return _part_of_name(question, applicant, 1)


def _phone(question: Question, applicant: Applicant) -> Answered | None:
    fact = applicant.single("phone")
    if fact is None or not isinstance(fact.value, Phone):
        return None
    return _from_fact(question, fact, fact.value.number)


def _residence(question: Question, applicant: Applicant) -> Answered | None:
    fact = applicant.single("residence")
    if fact is None or not isinstance(fact.value, Residence):
        return None
    home = fact.value
    written = country_names()[home.country] if question.only_country else place_words(home)
    return _from_fact(question, fact, written)


def _present_employer(question: Question, applicant: Applicant) -> Answered | None:
    present = [
        (fact, fact.value.employer)
        for fact in applicant.facts
        if isinstance(fact.value, Job) and fact.value.current and fact.value.employer
    ]
    if len(present) != 1:
        return None
    [(fact, employer)] = present
    return _from_fact(question, fact, employer)


def _link(question: Question, applicant: Applicant) -> Answered | None:
    kind = _LINK_LABELS.get(plain_words(question.label))
    links = [
        (fact, fact.value)
        for fact in applicant.facts
        if isinstance(fact.value, Link) and fact.value.link_kind == kind
    ]
    if len(links) != 1:
        return None
    [(fact, link)] = links
    return _from_fact(question, fact, link.url)


def _resume(question: Question, applicant: Applicant) -> Answered | None:
    if not asks_for_the_resume(question) or applicant.resume_format is None:
        return None
    accepted = {name.casefold().lstrip(".") for name in question.accepted_file_types}
    if accepted and applicant.resume_format not in accepted:
        return None
    return _answered(question, ResumeAnswer(), "resume")


def _history(
    question: Question, applicant: Applicant, entry: type[Education | Job]
) -> Answered | None:
    fact_ids = tuple(fact.id for fact in applicant.facts if isinstance(fact.value, entry))
    if not fact_ids:
        return None
    return _answered(question, HistoryAnswer(fact_ids=fact_ids), "profile", fact_ids)


def _from_fact(question: Question, fact: ConfirmedFact, text: str) -> Answered:
    return _answered(question, TextAnswer(text=text), "profile", (fact.id,))


def _answered(
    question: Question, value: AnswerValue, origin: AnswerOrigin, fact_ids: tuple[UUID, ...] = ()
) -> Answered:
    return Answered(question_id=question.id, value=value, origin=origin, fact_ids=fact_ids)


def _not_in_the_profile(_question: Question, _applicant: Applicant) -> None:
    return None


_STANDARD_FIELDS: Final[Mapping[str, Callable[[Question, Applicant], Answered | None]]] = {
    "name": _whole_name,
    "first_name": _first_name,
    "last_name": _last_name,
    "preferred_name": _not_in_the_profile,
    "email": _email,
    "phone": _phone,
    "location": _residence,
    "org": _present_employer,
    "comments": _not_in_the_profile,
    "_systemfield_name": _whole_name,
    "_systemfield_email": _email,
    "_systemfield_location": _residence,
}
