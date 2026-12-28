"""Which questions only the person may answer."""

import re
import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import Final

from applywell.schemas.application_answers import NotForTheModel, PersonOnlyTopics
from applywell.schemas.application_forms import Question, SectionKind
from applywell.services.application_answers.wording import names_company, plain_words

_SECTION_TOPICS: Final[Mapping[SectionKind, NotForTheModel]] = {
    "compliance": "identity",
    "demographic": "identity",
    "consent": "agreement",
}


def topic_for_the_person(question: Question, company: str | None) -> NotForTheModel | None:
    if topic := _SECTION_TOPICS.get(question.section):
        return topic
    if topic := _topic_of(question.label):
        return topic
    if _is_about_dealings(question.label, company):
        return "relationship"
    return _topic_of(question.description)


def is_for_one_employer(question: Question) -> bool:
    """Whether its answer tells of this employer, or is written to them."""
    asked = (question.label, question.description, *(choice.label for choice in question.choices))
    return _any_of(_listed().for_one_employer).search(plain_words(" ".join(asked))) is not None


def _is_about_dealings(label: str, company: str | None) -> bool:
    asked = plain_words(label)
    names = (company, "our company", "us")
    return any(names_company(asked, name) for name in names) and bool(
        _any_of(_listed().dealings_with_the_employer).search(asked)
    )


def _topic_of(text: str) -> NotForTheModel | None:
    asked = plain_words(text)
    return next((topic for topic, phrases in _topics().items() if phrases.search(asked)), None)


@cache
def _listed() -> PersonOnlyTopics:
    listed = files(__package__).joinpath("person_only_topics.toml")
    return PersonOnlyTopics.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))


@cache
def _topics() -> Mapping[NotForTheModel, re.Pattern[str]]:
    topics = _listed()
    return {
        "work_permission": _any_of(topics.work_permission),
        "pay": _any_of(topics.pay),
        "identity": _any_of(topics.identity),
        "record": _any_of(topics.record),
        "agreement": _any_of(topics.agreement),
        "relationship": _any_of(topics.relationship),
        "document": _any_of(topics.document),
        "plans": _any_of(topics.plans),
    }


@cache
def _any_of(phrases: tuple[str, ...]) -> re.Pattern[str]:
    written = (re.escape(phrase).replace(r"\*", r"\w*") for phrase in phrases)
    return re.compile(rf"\b(?:{'|'.join(written)})\b")
