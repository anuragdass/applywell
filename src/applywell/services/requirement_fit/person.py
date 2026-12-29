"""What is confirmed about a person, as the words it is compared by."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from applywell.schemas.career import Achievement, Certification, Education, Job, Language, Skill
from applywell.schemas.open_jobs import WordSet
from applywell.schemas.profile import ConfirmedFact, WorkEligibility
from applywell.schemas.requirement_fit import Standing
from applywell.services.requirement_fit.words import WordsOf
from applywell.services.skill_names import Skill as KnownSkill
from applywell.services.skill_names import Vocabulary


@dataclass(frozen=True, slots=True)
class Finding:
    standing: Standing
    fact_ids: tuple[UUID, ...] = ()
    years_short: float | None = None


NOT_FOUND = Finding("not_found")
UNCLEAR = Finding("unclear")


@dataclass(frozen=True, slots=True)
class HeldText:
    fact_id: UUID
    words: WordSet


@dataclass(frozen=True, slots=True)
class Person:
    facts: tuple[ConfirmedFact, ...]
    today: date
    skills: Mapping[KnownSkill, UUID]
    names: tuple[HeldText, ...]
    """Skills and certificates."""
    certificates: tuple[HeldText, ...]
    languages: tuple[HeldText, ...]
    titles: tuple[HeldText, ...]
    studies: tuple[HeldText, ...]
    points: tuple[HeldText, ...]
    """What the jobs are said to have consisted of, and the achievements outside them."""
    permissions: Mapping[str, tuple[UUID, WorkEligibility]]


def names_of_skills(facts: Iterable[ConfirmedFact]) -> Iterator[str]:
    for fact in facts:
        if isinstance(fact.value, Skill | Certification):
            yield fact.value.name


def texts_of(facts: Iterable[ConfirmedFact]) -> Iterator[str]:
    """Every text of the facts that something asked for is looked up in."""
    for fact in facts:
        match fact.value:
            case (
                Skill(name=name)
                | Certification(name=name)
                | Language(name=name)
                | Achievement(name=name)
            ):
                yield name
            case Job(title=title, highlights=highlights):
                yield from (title or "", *highlights)
            case Education() as study:
                yield _study(study)


def person_of(
    facts: Sequence[ConfirmedFact], words: WordsOf, vocabulary: Vocabulary, today: date
) -> Person:
    skills: dict[KnownSkill, UUID] = {}
    for fact in facts:
        if isinstance(fact.value, Skill | Certification):
            for meaning in vocabulary.meanings(fact.value.name):
                skills.setdefault(meaning.skill, fact.id)
    held: dict[type, list[HeldText]] = {
        kind: [] for kind in (Skill, Certification, Language, Job, Education)
    }
    points: list[HeldText] = []
    for fact in facts:
        match fact.value:
            case Skill(name=text) | Certification(name=text) | Language(name=text):
                held[type(fact.value)].append(HeldText(fact.id, words[text]))
            case Job(title=title, highlights=highlights):
                held[Job].append(HeldText(fact.id, words[title or ""]))
                points += (HeldText(fact.id, words[point]) for point in highlights)
            case Achievement(name=text):
                points.append(HeldText(fact.id, words[text]))
            case Education() as study:
                held[Education].append(HeldText(fact.id, words[_study(study)]))
    return Person(
        facts=tuple(facts),
        today=today,
        skills=skills,
        names=(*held[Skill], *held[Certification]),
        certificates=tuple(held[Certification]),
        languages=tuple(held[Language]),
        titles=tuple(held[Job]),
        studies=tuple(held[Education]),
        points=tuple(points),
        permissions={
            fact.value.kind: (fact.id, fact.value)
            for fact in facts
            if isinstance(fact.value, WorkEligibility)
        },
    )


def _study(study: Education) -> str:
    """Without the name of a degree that the person said they do not have."""
    degree = None if study.level == "none_of_these" else study.degree
    return " ".join(filter(None, (degree, study.field)))
