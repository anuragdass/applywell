"""Which questions only the person may answer."""

import re
import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import Final

from applywell.schemas.application_answers import NotForTheModel, PersonOnlyTopics
from applywell.schemas.application_forms import Question, SectionKind
from applywell.services.application_answers.wording import plain_words

_SECTION_TOPICS: Final[Mapping[SectionKind, NotForTheModel]] = {
    "compliance": "identity",
    "demographic": "identity",
    "consent": "agreement",
}


def topic_for_the_person(question: Question) -> NotForTheModel | None:
    if topic := _SECTION_TOPICS.get(question.section):
        return topic
    return _topic_of(question.label) or _topic_of(question.description)


def _topic_of(text: str) -> NotForTheModel | None:
    asked = plain_words(text)
    return next((topic for topic, phrases in _topics().items() if phrases.search(asked)), None)


@cache
def _topics() -> Mapping[NotForTheModel, re.Pattern[str]]:
    listed = files(__package__).joinpath("person_only_topics.toml")
    topics = PersonOnlyTopics.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
    return {
        "work_permission": _any_of(topics.work_permission),
        "pay": _any_of(topics.pay),
        "identity": _any_of(topics.identity),
        "record": _any_of(topics.record),
        "agreement": _any_of(topics.agreement),
        "relationship": _any_of(topics.relationship),
        "document": _any_of(topics.document),
    }


def _any_of(phrases: tuple[str, ...]) -> re.Pattern[str]:
    written = (re.escape(phrase).replace(r"\*", r"\w*") for phrase in phrases)
    return re.compile(rf"\b(?:{'|'.join(written)})\b")
