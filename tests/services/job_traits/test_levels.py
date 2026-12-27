import pytest

from applywell.schemas.profile import Level
from applywell.services.job_traits.levels import read_levels


@pytest.mark.parametrize(
    ("title", "levels"),
    [
        ("Software Engineering Intern (Summer 2027)", ("intern",)),
        ("Carpentry Apprentice", ("intern",)),
        ("Accountant - Entry-Level", ("entry",)),
        ("Jr. Repair Technician", ("entry",)),
        ("Data Scientist, New Grad", ("entry",)),
        ("Mid-Level Gardener", ("mid",)),
        ("Software Engineer II", ("mid",)),
        ("Sr. Nurse", ("senior",)),
        ("SENIOR GARDENER", ("senior",)),
        ("Technician III", ("senior",)),
        ("Lead Electrician", ("lead",)),
        ("Principal Engineer, Payments", ("lead",)),
        ("Staff Software Engineer", ("lead",)),
        ("Engineer, Staff", ("lead",)),
        ("Director of Nursing", ("director",)),
        ("Head of Finance", ("director",)),
        ("VP, Sales", ("executive",)),
        ("Vice President of Operations", ("executive",)),
        ("Chief Financial Officer", ("executive",)),
    ],
)
def test_a_title_states_its_level(title: str, levels: tuple[Level, ...]) -> None:
    assert read_levels(title) == levels


@pytest.mark.parametrize(
    ("title", "levels"),
    [
        ("Senior/Staff Software Engineer", ("senior", "lead")),
        ("Entry/Mid Level Buyer", ("entry", "mid")),
        ("Mid to Senior Level Architect", ("mid", "senior")),
        ("Senior Product Manager", ("senior", "manager")),
        ("Director / VP, People", ("director", "executive")),
    ],
)
def test_a_title_may_state_several_levels(title: str, levels: tuple[Level, ...]) -> None:
    assert read_levels(title) == levels


@pytest.mark.parametrize(
    ("title", "levels"),
    [
        ("Senior Director, Quality", ("director",)),
        ("Sr. Staff Machine Learning Engineer", ("lead",)),
        ("Senior Vice President", ("executive",)),
    ],
)
def test_senior_only_strengthens_a_higher_level(title: str, levels: tuple[Level, ...]) -> None:
    assert read_levels(title) == levels


@pytest.mark.parametrize(
    "title",
    [
        "",
        "Gardener",
        "Product Manager",
        "Account Executive",
        "Staff Nurse",
        "Staff Accountant",
        "Member of Technical Staff",
        "Member of Technical Staff, Software Engineer",
        "Chief of Staff to the COO",
        "Executive Assistant to the CEO",
        "Assistant Manager",
        "Physician Assistant, Senior Clinics",
        "Analyst, Office of the President",
        "Developer, CEO's Office",
        "Developer, CEO\u2019s Office",
        "Senior Care Nurse",
        "Lead Generation Specialist",
        "Data Entry Clerk",
        "Mid-Market Account Executive",
        "Internship Coordinator",
        "Early Career Recruiter",
        "Phase II Trial Nurse",
        "Internal Auditor",
    ],
)
def test_a_word_that_means_something_else_states_no_level(title: str) -> None:
    assert read_levels(title) == ()
