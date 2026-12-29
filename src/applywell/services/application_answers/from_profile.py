"""Answers a question from the profile alone, where the profile leaves no doubt."""

from collections.abc import Iterator, Sequence
from datetime import date
from typing import Final
from uuid import UUID

from applywell.schemas.application_answers import Answered, AnswerValue, ChoiceAnswer, TextAnswer
from applywell.schemas.application_forms import Question
from applywell.schemas.career import Certification, Education, Job, Language, Skill
from applywell.schemas.profile import ConfirmedFact, JobPreferences, Residence
from applywell.services.application_answers.degree_names import names_of_degree
from applywell.services.application_answers.settled_questions import (
    AcceptsWorkplaces,
    FoundOnOwnPage,
    HasJob,
    HasWorked,
    HoldsDegree,
    LivesIn,
    Settles,
    WouldMove,
    has_skill,
    is_certified,
    speaks,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.application_answers.work_permission import JobAsked
from applywell.services.job_places import read_only_country
from applywell.services.places import place_spellings, place_words
from applywell.services.time_worked import full_years_if_certain, time_worked

# C, C++ and C# are one in plain words.
_TOLD_APART_BY_SIGNS: Final = frozenset("+#")

type _Settled = tuple[Settles, tuple[UUID, ...]]


def answer_from_profile(
    question: Question, facts: Sequence[ConfirmedFact], job: JobAsked, *, today: date
) -> Answered | None:
    # A description can turn the question into a narrower one.
    if plain_words(question.description) or _TOLD_APART_BY_SIGNS & set(question.label):
        return None
    asked = plain_words(question.label)
    for settles, fact_ids in _what_is_settled(facts, job, today):
        if value := _value(question, asked, settles):
            return Answered(
                question_id=question.id, value=value, origin="profile", fact_ids=fact_ids
            )
    return None


def _value(question: Question, asked: str, settles: Settles) -> AnswerValue | None:
    verdict = settles.verdict(asked)
    if verdict == "unknown":
        return None
    match question.kind:
        case "short_text":
            said = verdict.capitalize() if verdict else settles.says(asked)
            return TextAnswer(text=said) if said else None
        case "yes_no" | "single_choice":
            fitting = [
                choice
                for choice in question.choices
                if not choice.takes_free_text
                and (
                    plain_words(choice.label) == verdict
                    if verdict
                    else settles.is_named(asked, choice.label)
                )
            ]
            return ChoiceAnswer(choice_ids=(fitting[0].id,)) if len(fitting) == 1 else None
        case _:
            return None


def _what_is_settled(
    facts: Sequence[ConfirmedFact], job: JobAsked, today: date
) -> Iterator[_Settled]:
    yield FoundOnOwnPage(job.company), ()
    studies = [fact for fact in facts if isinstance(fact.value, Education)]
    present = [fact for fact in facts if isinstance(fact.value, Job) and fact.value.current]
    worked = time_worked(facts, today)
    if years := full_years_if_certain(worked):
        yield HasWorked(years), tuple(fact.id for fact in facts if fact.id in worked.counted)
    yield from _where(facts, job)
    for fact in facts:
        match fact.value:
            case Job(title=title, employer=employer) if present == [fact]:
                yield HasJob(title, employer), (fact.id,)
            case Education() as study if _is_finished(study, today):
                if len(names := names_of_degree(study)) > 1:
                    yield HoldsDegree(names, study.field, is_only=len(studies) == 1), (fact.id,)
            case Skill(name=name) if not _TOLD_APART_BY_SIGNS & set(name):
                yield has_skill(name), (fact.id,)
            case Language(name=name):
                yield speaks(name), (fact.id,)
            case Certification(name=name):
                yield is_certified(name), (fact.id,)
            case _:
                pass


def _where(facts: Sequence[ConfirmedFact], job: JobAsked) -> Iterator[_Settled]:
    home: tuple[LivesIn, UUID] | None = None
    for fact in facts:
        if isinstance(fact.value, Residence):
            written = place_words(fact.value)
            lives_in = LivesIn(written, place_spellings(written), fact.value.country)
            home = lives_in, fact.id
            yield lives_in, (fact.id,)
    for fact in facts:
        if isinstance(fact.value, JobPreferences):
            yield from _what_is_accepted(fact.value, fact.id, home, job)


def _what_is_accepted(
    wanted: JobPreferences, fact_id: UUID, home: tuple[LivesIn, UUID] | None, job: JobAsked
) -> Iterator[_Settled]:
    if home is None:
        yield AcceptsWorkplaces(wanted.workplaces, job_is_in_reach=False), (fact_id,)
        return
    lives_in, home_id = home
    country = read_only_country(job.locations)
    is_near = bool(job.locations) and all(map(lives_in.is_certainly_at, job.locations))
    in_reach = is_near or (wanted.open_to_relocation and country == lives_in.country)
    yield AcceptsWorkplaces(wanted.workplaces, in_reach), (fact_id, home_id)
    yield WouldMove(wanted.open_to_relocation, lives_in, country), (fact_id, home_id)


def _is_finished(study: Education, today: date) -> bool:
    return study.end is not None and study.end.year < today.year
