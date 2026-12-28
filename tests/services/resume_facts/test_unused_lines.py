import pytest

from applywell.schemas.resume_facts import CheckedResume, UnusedLines
from applywell.services.resume_facts.private import without_personal_details
from tests.services.resume_facts.claims import check, entry, listed, names, stated
from tests.services.resume_facts.samples import SAMPLES, Sample

RESUME = """Mira Holt
mira.holt@example.com

EXPERIENCE
Harbour Bakery, Leeds
Head Baker
2019 - 2023
A family bakery with four shops.
• Ran the morning shift.
• Trained six bakers.

EDUCATION
Leeds College
Diploma in Baking, 2016 - 2018

SKILLS
Pastry, Sourdough"""
JOB = entry(
    5,
    10,
    5,
    employer="Harbour Bakery",
    title="Head Baker",
    location="Leeds",
    highlights=[[9], [10]],
)
COURSE = entry(13, 14, institution="Leeds College", degree="Diploma in Baking")
WHOLE: dict[str, object] = {
    "full_name": stated("Mira Holt", 1),
    "email": stated("mira.holt@example.com", 2),
    "experience": [{**JOB, "dates": "2019 - 2023"}],
    "education": [{**COURSE, "dates": "2016 - 2018"}],
    "skills": [names(17, "Pastry", "Sourdough")],
}


def unused(result: CheckedResume) -> dict[int | None, tuple[int, ...]]:
    return {part.heading: part.numbers for part in result.unused_lines}


def lines_left(text: str, **answer: object) -> list[str]:
    lines = text.split("\n")
    result = check(text, **answer)
    return [lines[number - 1] for part in result.unused_lines for number in part.numbers]


def test_only_what_no_fact_uses_is_reported_under_its_heading() -> None:
    assert check(RESUME, **WHOLE).unused_lines == (UnusedLines(heading=4, numbers=(8,)),)


@pytest.mark.parametrize(
    ("missed", "expected"),
    [
        ({"experience": []}, {4: (5, 6, 7, 8, 9, 10)}),
        ({"education": []}, {4: (8,), 12: (13, 14)}),
        ({"experience": [JOB]}, {4: (7, 8)}),
        ({"education": [COURSE]}, {4: (8,), 12: (14,)}),
        ({"full_name": None}, {None: (1,), 4: (8,)}),
    ],
    ids=["job", "education", "years of a job", "years of a course", "name"],
)
def test_what_a_reading_missed_is_reported(
    missed: dict[str, object], expected: dict[int | None, tuple[int, ...]]
) -> None:
    assert unused(check(RESUME, **{**WHOLE, **missed})) == expected


def test_a_job_inside_the_lines_of_another_is_reported_with_its_years() -> None:
    text = "Cook, Blue Door, 2020 - 2022\nWaiter, Red Door, 2018 - 2020"
    cook = entry(1, 2, 1, employer="Blue Door", title="Cook", dates="2020 - 2022")

    assert lines_left(text, experience=[cook]) == ["Waiter, Red Door, 2018 - 2020"]


def test_a_list_that_repeats_only_kept_names_is_used() -> None:
    text = "Skills\nPastry, Sourdough\n\nMira Holt\nSourdough | Pastry\nSourdough, Glazing"

    left = lines_left(
        text, full_name=stated("Mira Holt", 4), skills=[names(2, "Pastry", "Sourdough")]
    )

    assert left == ["Sourdough, Glazing"]


def test_a_list_that_the_second_answer_did_not_read_is_reported() -> None:
    result = check(RESUME, listed("Rye"), **WHOLE)

    assert unused(result) == {4: (8,), 16: (17,)}


@pytest.mark.parametrize(
    "line",
    [
        "",
        "  \t ",
        "-----",
        "3",
        "Page 2 of 3",
        "2 / 3",
        "INTERESTS",
        "Outside work:",
        "Academic Details",
        "TEACHING EXPERIENCE",
    ],
)
def test_lines_that_state_nothing_are_not_reported(line: str) -> None:
    assert lines_left(f"Mira Holt\n{line}", full_name=stated("Mira Holt", 1)) == []


def test_private_details_are_not_reported() -> None:
    text = without_personal_details("Mira Holt\nDate of Birth: 04/07/1996\nVisa status: H1B")

    assert lines_left(text, full_name=stated("Mira Holt", 1)) == []


def test_a_fact_over_several_lines_uses_them_all() -> None:
    text = "Mira Holt\nHead of Bread and\nPastry Making, Harbour Bakery"
    job = entry(2, 3, 3, employer="Harbour Bakery", title="Head of Bread and Pastry Making")

    assert lines_left(text, full_name=stated("Mira Holt", 1), experience=[job]) == []


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda sample: sample.name)
def test_a_faithful_reading_leaves_only_what_it_has_no_place_for(sample: Sample) -> None:
    text = without_personal_details(sample.text)
    lines = text.split("\n")
    result = check(text, sample.items, **sample.answer)

    left = [lines[number - 1] for part in result.unused_lines for number in part.numbers]

    assert left == {
        "career_changer": ["Coursework"],
        "student": ["Internship", "Line-following robot using Arduino."],
        "embedded_instructions": lines[-3:],
    }.get(sample.name, [])
