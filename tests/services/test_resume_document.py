import pytest

from applywell.schemas.career import (
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import FactValue, FullName, Phone, Residence
from applywell.schemas.resume_document import EntrySection, ResumeDocument
from applywell.schemas.resume_facts import PartialDate
from applywell.services.resume_document import NoNameError, resume_document
from applywell.services.resume_pdf import (
    ResumeNotWritableError,
    prove_resume_pdf,
    write_resume_pdf,
)
from applywell.services.resume_text import read_resume
from tests.services.application_answers.asking import fact

EMAIL = "robin@example.com"
NAME = FullName(name="Robin Sample")
HOME = Residence(city="Pune", region="Maharashtra", country="IN")
PRESENT_JOB = Job(
    title="Head Gardener",
    employer="Green & Sons <Pune>",
    location="Pune",
    start=PartialDate(year=2021, month=3),
    current=True,
    highlights=("Cut water use by 30% - €4,000 a year", "Led a team of 6 in “Garden No. 5”"),
)
FIRST_JOB = Job(
    title="Gardener",
    employer="City Parks",
    start=PartialDate(year=2016, month=None),
    end=PartialDate(year=2020, month=12),
)


def document(*values: FactValue) -> ResumeDocument:
    return resume_document(EMAIL, [fact(value) for value in (NAME, *values)])


async def pages(*values: FactValue) -> tuple[str, int | None]:
    written = document(*values)
    await prove_resume_pdf(written)
    read = await read_resume(await write_resume_pdf(written))
    return read.text, read.page_count


async def test_a_whole_profile_becomes_a_resume_in_the_persons_own_words() -> None:
    text, page_count = await pages(
        HOME,
        Phone(number="+912025536789"),
        Link(link_kind="github", url="https://github.com/robin-sample/"),
        FIRST_JOB,
        PRESENT_JOB,
        Skill(name="C++"),
        Skill(name="Pruning, grafting"),
        Education(
            degree="Diploma",
            field="Horticulture",
            institution="Fergusson College",
            result="8.1 CGPA",
            end=PartialDate(year=2016, month=None),
        ),
        Certification(name="Pesticide Licence"),
        Achievement(name="Best Garden 2022"),
        Language(name="Marathi"),
    )

    assert page_count == 1
    assert text.splitlines() == [
        "Robin Sample",
        "robin@example.com | +91 20 2553 6789 | Pune, Maharashtra, India | github.com/robin-sample",
        "Experience",
        "Head Gardener",
        "Green & Sons <Pune> | Pune | Mar 2021 - Present",
        "• Cut water use by 30% - €4,000 a year",
        "• Led a team of 6 in “Garden No. 5”",
        "Gardener",
        "City Parks | 2016 - Dec 2020",
        "Skills",
        "C++, Pruning, grafting",
        "Education",
        "Diploma, Horticulture",
        "Fergusson College | 8.1 CGPA | 2016",
        "Certifications",
        "• Pesticide Licence",
        "Achievements",
        "• Best Garden 2022",
        "Languages",
        "Marathi",
    ]


async def test_a_long_profile_runs_over_pages_without_losing_a_word() -> None:
    long_point = "Planned and planted a garden of many beds for the people of the town. " * 6
    jobs = [
        PRESENT_JOB.model_copy(
            update={"employer": f"Employer {number}", "highlights": (long_point.strip(),) * 5}
        )
        for number in range(6)
    ]

    text, page_count = await pages(*jobs, *(Skill(name=f"Skill {n}") for n in range(80)))

    assert page_count is not None
    assert 3 <= page_count <= 5
    assert text.count("Employer ") == 6
    assert "Skill 78, Skill 79" in " ".join(text.split())


@pytest.mark.parametrize(
    ("home", "paper"),
    [
        (Residence(city="Austin", region="Texas", country="US"), "letter"),
        (HOME, "a4"),
        (None, "a4"),
    ],
)
def test_the_paper_is_the_one_of_the_persons_country(home: Residence | None, paper: str) -> None:
    assert document(*filter(None, [home])).paper == paper


@pytest.mark.parametrize(
    ("start", "end", "current", "period"),
    [
        (2019, 2021, False, "2019 - 2021"),
        (2019, None, True, "2019 - Present"),
        (2019, None, False, "From 2019"),
        (None, 2021, False, "2021"),
        (None, None, True, "Present"),
        (None, None, False, None),
    ],
)
def test_a_period_says_no_more_than_the_dates(
    start: int | None, end: int | None, current: bool, period: str | None
) -> None:
    job = Job(
        title="Gardener",
        start=PartialDate(year=start, month=None) if start else None,
        end=PartialDate(year=end, month=None) if end else None,
        current=current,
    )

    [section] = document(job).sections

    assert section.kind == "entries"
    assert section.entries[0].period == period


@pytest.mark.parametrize(
    "name", ["Zoë Łukasiewicz-O'Brien", "Ольга Петрова", "Ngọc Ánh", "अनिल पाटील"]
)
async def test_names_of_many_alphabets_can_be_written(name: str) -> None:
    text, _ = await pages(Skill(name=name))

    assert name in text


@pytest.mark.parametrize("name", ["山田太郎", "محمد"])
async def test_a_script_without_a_font_is_refused_and_never_left_out(name: str) -> None:
    with pytest.raises(ResumeNotWritableError):
        await prove_resume_pdf(document(Skill(name=name)))


@pytest.mark.parametrize(
    ("study", "titles"),
    [
        (Education(degree="BSc", field="Biology", institution="Riverside"), ["BSc, Biology"]),
        (
            Education(
                degree="BSc", level="none_of_these", field="Biology", institution="Riverside"
            ),
            ["Biology"],
        ),
        (Education(degree="BSc", level="none_of_these", institution="Riverside"), ["Riverside"]),
        (Education(degree="BSc", level="none_of_these"), []),
    ],
)
def test_no_degree_is_stated_that_the_person_does_not_have(
    study: Education, titles: list[str]
) -> None:
    sections = document(study).sections

    entries = [
        one.title for part in sections if isinstance(part, EntrySection) for one in part.entries
    ]
    assert entries == titles


def test_a_resume_needs_a_name() -> None:
    with pytest.raises(NoNameError):
        resume_document(EMAIL, [fact(PRESENT_JOB)])
