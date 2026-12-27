from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from applywell.db.connection import Database
from applywell.schemas.career import Certification, Education, Job, Language, Skill
from applywell.schemas.profile import ConfirmedFact, FactValue, WorkEligibility
from applywell.schemas.requirement_fit import AnsweredRequirement, Standing
from applywell.schemas.requirements import (
    Alternative,
    PostingRequirements,
    Requirement,
    RequirementKind,
    Strength,
)
from applywell.schemas.resume_facts import PartialDate
from applywell.services.requirement_fit import compare_requirements, rules_out

TODAY = date(2026, 6, 15)
CONFIRMED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def confirmed(value: FactValue) -> ConfirmedFact:
    return ConfirmedFact(
        id=uuid4(),
        value=value,
        source="user",
        evidence=None,
        doubts=(),
        confirmed_at=CONFIRMED_AT,
        created_at=CONFIRMED_AT,
        updated_at=CONFIRMED_AT,
    )


def job(title: str, first: int, last: int | None, *points: str) -> Job:
    """From the January of one year to the December of another, or until today."""
    return Job(
        title=title,
        start=PartialDate(year=first, month=1),
        end=None if last is None else PartialDate(year=last, month=12),
        current=last is None,
        highlights=points,
    )


@dataclass(frozen=True)
class Asks:
    """One requirement; a name of None is experience in general."""

    kind: RequirementKind
    names: tuple[str | None, ...]
    years: float | None = None
    others: bool = False
    strength: Strength = "must"
    says: str = field(default="As the posting says it.")

    def requirement(self) -> Requirement:
        return Requirement(
            kind=self.kind,
            strength=self.strength,
            any_of=tuple(Alternative(name=name, years=self.years) for name in self.names),
            others_accepted=self.others,
            evidence=self.says,
        )


async def compare(
    database: Database, facts: Sequence[ConfirmedFact], *asked: Requirement
) -> tuple[AnsweredRequirement, ...]:
    reading = PostingRequirements(
        requirements=asked, dropped=(), instructions_found=False, partly_read=False
    )
    async with database.unit_of_work() as session:
        [answers] = await compare_requirements(session, [reading], facts, TODAY)
    assert [answer.requirement for answer in answers] == list(asked)
    return answers


async def standing(database: Database, values: Sequence[FactValue], asks: Asks) -> Standing:
    [answer] = await compare(database, [confirmed(value) for value in values], asks.requirement())
    return answer.standing


NURSE = job("Staff Nurse", 2018, 2023, "Gave wound care on a surgical ward")
DEVELOPER = job("Software Engineer", 2021, None, "Moved the ledger from Oracle to PostgreSQL")

SKILLS = [
    ("the same word", [Skill(name="Python")], "Python", "met"),
    ("another spelling", [Skill(name="PostgreSQL")], "Postgres", "met"),
    ("a general word after it", [Skill(name="Python")], "Python programming", "met"),
    ("a detail in brackets", [Skill(name="AWS (EC2, S3)")], "AWS", "met"),
    ("an ordinary word", [Skill(name="Welding")], "welding", "met"),
    ("a certificate", [Certification(name="Forklift")], "forklift", "met"),
    ("a longer name", [Skill(name="React Native")], "React", "unclear"),
    ("a shorter name", [Skill(name="Java")], "Java Spring Boot", "unclear"),
    ("a part of ordinary words", [Skill(name="Project management")], "management", "unclear"),
    ("a point about a job", [NURSE], "wound care", "unclear"),
    ("another trade", [NURSE], "Python", "not_found"),
    ("an ordinary word in a point", [NURSE], "ward", "not_found"),
    ("nothing confirmed", [], "Python", "not_found"),
]


@pytest.mark.parametrize(
    ("values", "asked", "expected"), [case[1:] for case in SKILLS], ids=[case[0] for case in SKILLS]
)
async def test_a_skill_is_met_only_by_its_own_name(
    database: Database, values: list[FactValue], asked: str, expected: Standing
) -> None:
    assert await standing(database, values, Asks("skill", (asked,))) == expected


CERTIFICATES = [
    ("Registered Nurse (RN)", "RN licence", "met"),
    ("AWS Certified Solutions Architect", "AWS certification", "met"),
    ("CSCS card", "valid CSCS card", "met"),
    ("First aid", "forklift licence", "not_found"),
    ("First aid", "certification", "not_found"),
]


@pytest.mark.parametrize(("held", "asked", "expected"), CERTIFICATES)
async def test_a_certificate_is_known_by_what_it_certifies(
    database: Database, held: str, asked: str, expected: Standing
) -> None:
    values = [Certification(name=held)]

    assert await standing(database, values, Asks("certificate", (asked,))) == expected


LANGUAGES = [
    ("Spanish (native)", "fluent Spanish", "met"),
    ("Hindi", "Hindi speaking", "met"),
    ("German - basic", "fluent German", "unclear"),
    ("Hindi, fluent", "fluent German", "not_found"),
]


@pytest.mark.parametrize(("held", "asked", "expected"), LANGUAGES)
async def test_a_language_is_known_by_its_name(
    database: Database, held: str, asked: str, expected: Standing
) -> None:
    assert await standing(database, [Language(name=held)], Asks("language", (asked,))) == expected


def studied(degree: str | None, subject: str | None = None) -> Education:
    return Education(institution="Hillside College", degree=degree, field=subject)


BACHELOR = studied("B.Tech", "Computer Science")
DEGREES = [
    ("the level", [BACHELOR], "Bachelor's degree", "met"),
    ("a higher level", [studied("MBA")], "Bachelor's degree", "met"),
    ("short for it", [studied("BS", "Biology")], "BA/BS", "met"),
    ("the field", [BACHELOR], "Bachelor's degree in Computer Science", "met"),
    (
        "the field in other words",
        [studied("BCom", "Accounting")],
        "degree in accountancy",
        "unclear",
    ),
    ("of science", [studied("BSN", "Nursing")], "Bachelor of Science in Nursing", "met"),
    ("another field", [studied("BA", "History")], "Bachelor's in Nursing", "unclear"),
    (
        "a field with a common word",
        [studied("BSc", "Data Engineering")],
        "BSc Data Science",
        "unclear",
    ),
    ("either level", [BACHELOR], "BS/MS", "met"),
    ("school", [BACHELOR], "High school diploma or GED", "met"),
    ("a level above", [BACHELOR], "Master's degree", "short"),
    ("a doctorate", [BACHELOR, studied("M.Sc.")], "Ph.D.", "short"),
    ("a doctorate without dots", [BACHELOR], "PhD", "short"),
    ("any graduate", [BACHELOR], "Any graduate", "met"),
    ("a graduate degree", [BACHELOR], "graduate degree", "short"),
    ("a course of no level", [BACHELOR, studied("Summer course")], "PhD", "unclear"),
    ("a degree of no level", [studied("Diploma")], "degree in horticulture", "short"),
    ("no words for a degree", [BACHELOR], "strong academic record", "unclear"),
    ("no education", [NURSE], "Bachelor's degree", "not_found"),
]


@pytest.mark.parametrize(
    ("values", "asked", "expected"),
    [case[1:] for case in DEGREES],
    ids=[case[0] for case in DEGREES],
)
async def test_a_degree_is_set_against_the_highest_one_and_its_field(
    database: Database, values: list[FactValue], asked: str, expected: Standing
) -> None:
    assert await standing(database, values, Asks("education", (asked,))) == expected


UNDATED = Job(title="Staff Nurse", current=True)
YEARS = [
    ("in all", [NURSE], None, 6, "met"),
    ("too few in all", [NURSE], None, 7, "short"),
    ("a job without dates", [NURSE, UNDATED], None, 7, "unclear"),
    ("no jobs", [Skill(name="Python")], None, 1, "not_found"),
    ("words for no field", [NURSE], "relevant professional experience", 6, "met"),
    ("words for no field, no time", [NURSE], "relevant experience", None, "unclear"),
    ("in the trade", [NURSE], "nursing", 5, "met"),
    ("in the trade, no time", [NURSE], "nursing", None, "met"),
    ("part of the time", [NURSE, DEVELOPER], "nursing", 8, "unclear"),
    ("longer than all work", [NURSE], "nursing", 7, "short"),
    ("longer than all work, other field", [NURSE], "welding", 7, "short"),
    ("a field never named", [NURSE], "welding", 2, "not_found"),
    ("a skill of no known time", [DEVELOPER, Skill(name="Python")], "Python", 3, "unclear"),
    ("a trade in the title", [DEVELOPER], "software engineering", 5, "met"),
    (
        "a field a title does not show",
        [job("Product Manager", 2015, None)],
        "management",
        5,
        "not_found",
    ),
]


@pytest.mark.parametrize(
    ("values", "asked", "years", "expected"),
    [case[1:] for case in YEARS],
    ids=[case[0] for case in YEARS],
)
async def test_years_are_set_against_the_dates_of_the_jobs(
    database: Database,
    values: list[FactValue],
    asked: str | None,
    years: float | None,
    expected: Standing,
) -> None:
    if asked is None and years is None:
        raise AssertionError("no posting asks this")
    assert await standing(database, values, Asks("experience", (asked,), years)) == expected


async def test_a_degree_with_years_needs_both(database: Database) -> None:
    facts: list[FactValue] = [BACHELOR, DEVELOPER]

    assert await standing(database, facts, Asks("education", ("Bachelor's",), 5)) == "met"
    assert await standing(database, facts, Asks("education", ("Bachelor's",), 9)) == "short"


def may_work(*, authorized: bool = True, sponsorship: bool = False) -> list[FactValue]:
    return [WorkEligibility.for_market("us", authorized=authorized, needs_sponsorship=sponsorship)]


TO_WORK = "authorized to work in the United States"
PERMISSIONS = [
    ("allowed", may_work(), TO_WORK, "Must be authorized to work there.", "met"),
    ("not allowed", may_work(authorized=False), TO_WORK, "Must be.", "short"),
    ("allowed for now", may_work(sponsorship=True), TO_WORK, "Must be.", "met"),
    ("no sponsoring", may_work(sponsorship=True), TO_WORK, "We cannot sponsor visas.", "short"),
    ("sponsoring", may_work(sponsorship=True), TO_WORK, "We sponsor visas.", "unclear"),
    ("no need of it", may_work(), TO_WORK, "Without visa sponsorship.", "met"),
    ("never answered", [], TO_WORK, "Must be.", "not_found"),
    ("another country", may_work(), "right to work in India", "Must be.", "not_found"),
    ("a country in the sentence", may_work(), "work authorization", "For the U.S. only.", "met"),
    ("no country", may_work(), "right to work with us", "You need it.", "unclear"),
    ("citizens", may_work(), TO_WORK, "U.S. citizens only.", "unclear"),
    ("a place", may_work(), "based in Austin", "Must be based in Austin.", "unclear"),
]


@pytest.mark.parametrize(
    ("values", "asked", "says", "expected"),
    [case[1:] for case in PERMISSIONS],
    ids=[case[0] for case in PERMISSIONS],
)
async def test_the_right_to_work_is_only_what_the_person_answered(
    database: Database, values: list[FactValue], asked: str, says: str, expected: Standing
) -> None:
    assert await standing(database, values, Asks("eligibility", (asked,), says=says)) == expected


async def test_a_condition_no_profile_names_is_left_open(database: Database) -> None:
    assert await standing(database, [NURSE], Asks("other", ("weekend shifts",))) == "unclear"


CHOICES = [
    ("one of them", Asks("skill", ("Java", "Python")), "met"),
    ("none of them", Asks("skill", ("Java", "Kotlin")), "not_found"),
    ("one that is near", Asks("skill", ("Kotlin", "Python Flask")), "unclear"),
    ("a higher degree", Asks("education", ("Master's", "PhD")), "short"),
    ("a higher degree or the like", Asks("education", ("Master's",), others=True), "unclear"),
    ("a degree or experience", Asks("education", ("Master's", "equivalent experience")), "unclear"),
    ("nothing, or the like", Asks("skill", ("Kotlin",), others=True), "not_found"),
]


@pytest.mark.parametrize(
    ("asks", "expected"), [case[1:] for case in CHOICES], ids=[case[0] for case in CHOICES]
)
async def test_any_one_of_a_choice_is_enough(
    database: Database, asks: Asks, expected: Standing
) -> None:
    values: list[FactValue] = [Skill(name="Python"), BACHELOR]

    assert await standing(database, values, asks) == expected


async def test_an_answer_names_the_facts_that_show_it(database: Database) -> None:
    python, nurse, bachelor = confirmed(Skill(name="Python")), confirmed(NURSE), confirmed(BACHELOR)
    asked = [
        Asks("skill", ("Python",)),
        Asks("skill", ("wound care",)),
        Asks("education", ("Master's",)),
        Asks("experience", (None,), 7.5),
        Asks("skill", ("Kotlin",)),
    ]

    answers = await compare(
        database, [python, nurse, bachelor], *(one.requirement() for one in asked)
    )

    shown: list[tuple[UUID, ...]] = [(python.id,), (nurse.id,), (bachelor.id,), (nurse.id,), ()]
    assert [answer.fact_ids for answer in answers] == shown
    assert [answer.years_short for answer in answers] == [None, None, None, 1.5, None]


async def test_postings_are_answered_together_and_kept_apart(database: Database) -> None:
    def reading(*asked: Asks) -> PostingRequirements:
        return PostingRequirements(
            requirements=tuple(one.requirement() for one in asked),
            dropped=(),
            instructions_found=False,
            partly_read=False,
        )

    readings = [
        reading(Asks("skill", ("Python",)), Asks("skill", ("Kotlin",))),
        reading(),
        reading(Asks("skill", ("Kotlin",))),
    ]
    async with database.unit_of_work() as session:
        answers = await compare_requirements(
            session, readings, [confirmed(Skill(name="Python"))], TODAY
        )

    assert [[one.standing for one in posting] for posting in answers] == [
        ["met", "not_found"],
        [],
        ["not_found"],
    ]


RULED_OUT = [
    (Asks("education", ("Master's",)), True),
    (Asks("education", ("Master's",), strength="nice"), False),
    (Asks("education", ("Master's",), strength="unclear"), False),
    (Asks("experience", (None,), 7), False),
    (Asks("experience", (None,), 7.5), True),
    (Asks("education", ("Master's", "Bachelor's"), 7), False),
    (Asks("skill", ("Kotlin",)), False),
    (Asks("experience", (None,), 6), False),
]


@pytest.mark.parametrize(("asks", "expected"), RULED_OUT)
async def test_only_a_demand_the_facts_are_clearly_below_rules_a_job_out(
    database: Database, asks: Asks, expected: bool
) -> None:
    [answer] = await compare(database, [confirmed(NURSE), confirmed(BACHELOR)], asks.requirement())

    assert rules_out(answer) is expected
