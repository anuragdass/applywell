from datetime import date

from applywell.schemas.career import (
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import (
    FactValue,
    FullName,
    JobPreferences,
    Phone,
    Residence,
    WorkEligibility,
)
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers.known_facts import FOUND_HERE, known_facts
from tests.services.application_answers.asking import fact

TODAY = date(2026, 3, 15)
PRESENT_JOB = Job(
    employer="Example Farm",
    title="Head gardener",
    location="Austin",
    start=PartialDate(year=2022, month=3),
    current=True,
    highlights=("Planted 400 trees",),
)
FIRST_JOB = Job(
    title="Gardener",
    start=PartialDate(year=2019, month=1),
    end=PartialDate(year=2020, month=1),
    highlights=("Kept the greenhouse",),
)


def texts(*values: FactValue, max_bytes: int = 10_000) -> list[str]:
    known = known_facts([fact(value) for value in values], today=TODAY, max_bytes=max_bytes)
    return [one.text for one in known]


def test_a_course_without_a_degree_is_not_told_as_one() -> None:
    [_, course] = texts(Education(degree="BSc", field="Botany", level="none_of_these"))

    assert course == (
        "Studied BSc in Botany. This was not finished, or is no school or university degree."
    )


def test_each_fact_becomes_a_line_with_the_present_job_first() -> None:
    assert texts(
        Skill(name="Pruning"),
        FIRST_JOB,
        PRESENT_JOB,
        Education(institution="Hillside College", degree="BSc", field="Botany", result="First"),
        Certification(name="Arborist"),
        Achievement(name="Won the county prize of 2021."),
        Language(name="Spanish"),
        Residence(city="Austin", country="US"),
        JobPreferences(
            roles=("Gardener",),
            workplaces=frozenset({"onsite", "hybrid"}),
            open_to_relocation=False,
        ),
    ) == [
        FOUND_HERE,
        "Lives in Austin, United States.",
        "Looks for work as: Gardener.",
        "Accepts jobs that are: partly in an office, fully on site.",
        "Is not willing to move to another city for a job.",
        "Has worked for about 5 years in all jobs together.",
        "Worked as Head gardener at Example Farm in Austin from March 2022 until today, the "
        "present job.",
        "Worked as Gardener from January 2019 until January 2020.",
        "Skill: Pruning.",
        "Studied BSc in Botany at Hillside College, result First.",
        "Certification: Arborist.",
        "Achievement: Won the county prize of 2021.",
        "Speaks: Spanish.",
        "There: Planted 400 trees",
        "There: Kept the greenhouse",
    ]


def test_what_identifies_the_person_is_never_told() -> None:
    assert texts(
        FullName(name="Robin Sample"),
        Phone(number="+12025550123"),
        Link(link_kind="github", url="https://github.com/robin-sample"),
        WorkEligibility.for_market("us", authorized=True, needs_sponsorship=True),
    ) == [FOUND_HERE]


def test_a_detail_can_be_read_with_the_job_it_belongs_to() -> None:
    known = known_facts([fact(FIRST_JOB)], today=TODAY, max_bytes=10_000)

    assert known[-1].whole_text == (
        "Worked as Gardener from January 2019 until January 2020. There: Kept the greenhouse"
    )
    assert known[-1].fact_ids == known[-2].fact_ids


def test_years_that_the_dates_leave_open_are_not_stated() -> None:
    by_year = Job(title="Gardener", start=PartialDate(year=2019, month=None), current=True)
    undated = Job(title="Gardener")

    for jobs in ((by_year,), (PRESENT_JOB, undated)):
        assert not any("in all jobs" in text for text in texts(*jobs))


def test_what_does_not_fit_is_left_out_from_the_end() -> None:
    everything = texts(PRESENT_JOB, FIRST_JOB)
    size = sum(len(text.encode()) + 1 for text in everything)

    assert texts(PRESENT_JOB, FIRST_JOB, max_bytes=size) == everything
    assert texts(PRESENT_JOB, FIRST_JOB, max_bytes=size - 1) == everything[:-1]
