from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from itertools import chain
from math import inf
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.schemas.open_jobs import WordSet
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.requirement_fit import AnsweredRequirement
from applywell.schemas.requirements import Alternative, PostingRequirements, Requirement
from applywell.services.job_fit import YEARS_SHORT_AT_MOST
from applywell.services.requirement_fit.education import find_education
from applywell.services.requirement_fit.eligibility import find_permission
from applywell.services.requirement_fit.experience import (
    find_years,
    find_years_in,
    names_no_field,
)
from applywell.services.requirement_fit.names import (
    find_certificate,
    find_language,
    find_skill,
    titles_naming,
)
from applywell.services.requirement_fit.person import (
    NOT_FOUND,
    UNCLEAR,
    Finding,
    Person,
    names_of_skills,
    person_of,
    texts_of,
)
from applywell.services.requirement_fit.words import Table, WordsOf, read_words
from applywell.services.skill_names import Vocabulary
from applywell.services.skill_search import read_vocabulary

_NAMED_LIKE_SKILLS: Final = frozenset({"skill", "certificate", "experience", "other"})
_SHORT_WITHOUT_YEARS: Final = frozenset({"education", "eligibility"})


@dataclass(frozen=True, slots=True)
class _Comparison:
    person: Person
    words: WordsOf
    vocabulary: Vocabulary
    table: Table

    def answer(self, requirement: Requirement) -> AnsweredRequirement:
        found = self._best(requirement)
        return AnsweredRequirement(
            requirement=requirement,
            standing=found.standing,
            fact_ids=found.fact_ids,
            years_short=found.years_short,
        )

    def _best(self, requirement: Requirement) -> Finding:
        """Any one alternative is enough, so only all of them together can fall short."""
        findings = [self._find(requirement, one) for one in requirement.any_of]
        standings = {one.standing for one in findings}
        if "met" in standings:
            return next(one for one in findings if one.standing == "met")
        near = tuple(dict.fromkeys(chain.from_iterable(one.fact_ids for one in findings)))
        if standings == {"short"} and not requirement.others_accepted:
            return min(findings, key=_gap)
        return NOT_FOUND if standings == {"not_found"} else Finding("unclear", near)

    def _find(self, requirement: Requirement, asked: Alternative) -> Finding:
        if asked.name is None:
            return UNCLEAR if asked.years is None else find_years(asked.years, self.person)
        words = self.words[asked.name]
        if requirement.kind == "experience" and names_no_field(words, self.table):
            return UNCLEAR if asked.years is None else find_years(asked.years, self.person)
        named = self._find_named(requirement, asked.name)
        if asked.years is None:
            return named
        if requirement.kind == "education":
            in_all = find_years(asked.years, self.person)
            return named if in_all.standing == "met" else in_all
        jobs = self._jobs_in(words)
        timed = find_years_in(asked.years, jobs, self.person)
        # The profile names it, but nothing says for how long.
        return replace(named, standing="unclear") if timed == NOT_FOUND != named else timed

    def _jobs_in(self, words: WordSet) -> tuple[UUID, ...]:
        if words in self.table.broad_fields:
            return ()
        return tuple(one.fact_id for one in titles_naming(words, self.person))

    def _find_named(self, requirement: Requirement, name: str) -> Finding:
        words = self.words[name]
        match requirement.kind:
            case "education":
                return find_education(words, self.person, self.table)
            case "language":
                return find_language(words, self.person, self.table)
            case "eligibility":
                evidence = self.words[requirement.evidence]
                return find_permission(words, evidence, self.person, self.table)
            case "certificate":
                held = find_certificate(name, words, self.person, self.table)
                if held.standing == "met":
                    return held
            case "experience":
                if jobs := self._jobs_in(words):
                    return Finding("met", jobs)
        found = find_skill(name, words, self.person, self.vocabulary)
        # A condition such as "weekend shifts" is none that a profile would name.
        return UNCLEAR if requirement.kind == "other" and found == NOT_FOUND else found


def _gap(short: Finding) -> float:
    # A missing degree is no matter of a little more time.
    return inf if short.years_short is None else short.years_short


async def compare_requirements(
    session: AsyncSession,
    readings: Sequence[PostingRequirements],
    confirmed: Sequence[ConfirmedFact],
    today: date,
) -> tuple[tuple[AnsweredRequirement, ...], ...]:
    """The requirements of each reading in their order, each with how it stands."""
    asked = [requirement for reading in readings for requirement in reading.requirements]
    if not asked:
        return tuple(() for _ in readings)
    words, table = await read_words(session, asked, texts_of(confirmed))
    named = (
        one.name
        for requirement in asked
        if requirement.kind in _NAMED_LIKE_SKILLS
        for one in requirement.any_of
        if one.name
    )
    vocabulary = await read_vocabulary(
        session, tuple(dict.fromkeys(chain(names_of_skills(confirmed), named)))
    )
    comparison = _Comparison(
        person=person_of(confirmed, words, vocabulary, today),
        words=words,
        vocabulary=vocabulary,
        table=table,
    )
    return tuple(tuple(map(comparison.answer, reading.requirements)) for reading in readings)


async def find_ruled_out(
    session: AsyncSession,
    readings: Sequence[PostingRequirements],
    confirmed: Sequence[ConfirmedFact],
    today: date,
) -> tuple[bool, ...]:
    """For each reading, whether it demands what the confirmed facts are clearly below."""
    decisive = [
        reading.model_copy(
            update={"requirements": tuple(filter(_can_rule_out, reading.requirements))}
        )
        for reading in readings
    ]
    answers = await compare_requirements(session, decisive, confirmed, today)
    return tuple(any(map(rules_out, answered)) for answered in answers)


def _can_rule_out(requirement: Requirement) -> bool:
    return requirement.strength == "must" and (
        requirement.kind in _SHORT_WITHOUT_YEARS
        or any(one.years is not None for one in requirement.any_of)
    )


def rules_out(answered: AnsweredRequirement) -> bool:
    """Whether the posting demands what the confirmed facts are clearly below. A small gap in
    years is left for the person to judge."""
    if answered.requirement.strength != "must" or answered.standing != "short":
        return False
    return answered.years_short is None or answered.years_short > YEARS_SHORT_AT_MOST
