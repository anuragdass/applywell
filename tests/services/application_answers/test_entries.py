from uuid import uuid4

import pytest

from applywell.schemas.application_answers import (
    AgreedAnswer,
    Answered,
    AnswerValue,
    ChoiceAnswer,
    HistoryAnswer,
    LeftEmpty,
    QuestionOutcome,
    ResumeAnswer,
    TextAnswer,
)
from applywell.schemas.application_forms import AnswerKind, Choice, Question
from applywell.schemas.career import Education, Job
from applywell.schemas.form_entries import (
    ChoiceEntry,
    EntryProblem,
    FileEntry,
    FormEntry,
    JobsEntry,
    PhoneEntry,
    PlaceEntry,
    StudiesEntry,
    TextEntry,
    TextForFileEntry,
    TickEntry,
)
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.resume_facts import PartialDate
from applywell.schemas.stored_resumes import ResumeFile
from applywell.services.application_answers.degree_names import names_of_degree
from applywell.services.application_answers.entries import (
    ResumeMissingError,
    entries_for,
    problems_that_matter,
)
from applywell.services.places import place_spellings
from tests.services.application_answers.asking import asked, fact, form

RESUME = ResumeFile(file_name="robin.docx", format="docx", content=b"PK invented")


def entered(
    question: Question,
    value: AnswerValue,
    *facts: ConfirmedFact,
    resume: ResumeFile | None = RESUME,
) -> FormEntry:
    answer = Answered(question_id=question.id, value=value, origin="person")
    [entry] = entries_for(form(question), [answer], facts, resume)
    return entry


@pytest.mark.parametrize(
    ("kind", "field", "text", "expected"),
    [
        ("short_text", "question_1", "Asha", TextEntry(question_id="question_1", text="Asha")),
        (
            "location",
            "location",
            "Pune, India",
            PlaceEntry(question_id="location", parts=place_spellings("Pune, India")),
        ),
        (
            "file",
            "cover_letter",
            "Dear team",
            TextForFileEntry(question_id="cover_letter", text="Dear team"),
        ),
        (
            "short_text",
            "phone",
            "+44 (20) 7946-0958",
            PhoneEntry(question_id="phone", number="+442079460958"),
        ),
        ("short_text", "phone", "020 7946", TextEntry(question_id="phone", text="020 7946")),
        ("short_text", "question_1", "+44 20", TextEntry(question_id="question_1", text="+44 20")),
    ],
)
def test_text_goes_where_the_question_wants_it(
    kind: AnswerKind, field: str, text: str, expected: FormEntry
) -> None:
    assert entered(asked("Something", kind, field=field), TextAnswer(text=text)) == expected


def test_choices_and_agreements_are_entered_as_they_were_given() -> None:
    choice = Choice(id="0", label="No")

    assert entered(
        asked("Really?", "yes_no"), ChoiceAnswer(choice_ids=("0",), free_text="as said")
    ) == ChoiceEntry(question_id="question_1", choices=(choice,), free_text="as said")
    assert entered(asked("Agree", "consent"), AgreedAnswer()) == TickEntry(question_id="question_1")


def test_the_resume_is_attached_as_it_was_uploaded() -> None:
    question = asked("Resume", "file", field="resume")

    assert entered(question, ResumeAnswer()) == FileEntry(
        question_id="resume",
        name="robin.docx",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        content=RESUME.content,
    )
    with pytest.raises(ResumeMissingError):
        entered(question, ResumeAnswer(), resume=None)


def test_only_what_is_answered_is_entered_and_in_the_order_of_the_form() -> None:
    questions = [asked("One", field="a"), asked("Two", field="b"), asked("Three", field="c")]
    outcomes: list[QuestionOutcome] = [
        Answered(question_id="c", value=TextAnswer(text="3"), origin="person"),
        LeftEmpty(question_id="b"),
        Answered(question_id="a", value=TextAnswer(text="1"), origin="person"),
    ]

    entries = entries_for(form(*questions), outcomes, (), None)

    assert [entry.question_id for entry in entries] == ["a", "c"]


def test_the_present_job_comes_first_and_then_the_latest() -> None:
    old = fact(Job(employer="Old", end=PartialDate(year=2015, month=1)))
    recent = fact(Job(employer="Recent", end=PartialDate(year=2020, month=None)))
    undated = fact(Job(employer="Undated"))
    present = fact(Job(employer="Now", start=PartialDate(year=2010, month=1), current=True))
    facts = (old, undated, recent, present)

    entry = entered(
        asked("Employment", "employment_history"),
        HistoryAnswer(fact_ids=(*(one.id for one in facts), uuid4())),
        *facts,
    )

    assert isinstance(entry, JobsEntry)
    assert [row.employer for row in entry.rows] == ["Now", "Recent", "Old", "Undated"]
    assert entry.rows[0].current


def test_a_study_brings_the_names_a_list_may_have_for_it() -> None:
    full = fact(
        Education(
            institution="Example College",
            degree="B.Tech in Computer Science",
            field="Computer Science",
            end=PartialDate(year=2019, month=5),
        )
    )
    bare = fact(Education(institution="Night School", end=PartialDate(year=2021, month=5)))

    entry = entered(
        asked("Education", "education_history"),
        HistoryAnswer(fact_ids=(full.id, bare.id)),
        full,
        bare,
    )

    assert isinstance(entry, StudiesEntry)
    night, study = entry.rows
    assert (night.schools, night.degrees, night.disciplines) == (("Night School", "Other"), (), ())
    assert study.schools == ("Example College", "Other")
    assert study.degrees[:2] == ("B.Tech in Computer Science", "Bachelor's Degree")
    assert study.disciplines == ("Computer Science", "Other")


@pytest.mark.parametrize(
    ("degree", "level"),
    [
        ("Bachelor of Technology", "Bachelor's Degree"),
        ("B.E. (Hons)", "Bachelor's Degree"),
        ("BSc Physics", "Bachelor's Degree"),
        ("BSc (Hons) in Computer Science", "Bachelor's Degree"),
        ("B.Sc. Physics, Hons", "Bachelor's Degree"),
        ("Bachelor of Nursing", "Bachelor's Degree"),
        ("Master of Science", "Master's Degree"),
        ("M.C.A.", "Master's Degree"),
        ("MBA, Finance", "Master of Business Administration"),
        ("Ph.D. in History", "Doctor of Philosophy"),
        ("Associate of Arts", "Associate's Degree"),
        ("Higher Secondary Certificate", "High School"),
        ("Bachelor of Science in Nursing (BSN)", "Bachelor's Degree"),
        ("Bachelor of Technology (B.Tech)", "Bachelor's Degree"),
        ("Bachelors of Science", "Bachelor's Degree"),
        ("Bachelor of Science, cum laude", "Bachelor's Degree"),
        ("B.E. Computer Science and Engineering", "Bachelor's Degree"),
        ("BA in Linguistics", "Bachelor's Degree"),
        ("Bachelor of Medicine", "Bachelor's Degree"),
        ("M.Tech (CSE)", "Master's Degree"),
        ("MBA, Finance and Marketing", "Master of Business Administration"),
        ("Master of Business Administration (MBA)", "Master of Business Administration"),
        ("Doctor of Philosophy (PhD)", "Doctor of Philosophy"),
        ("AAS", "Associate's Degree"),
    ],
)
def test_the_level_of_a_whole_degree_is_known(degree: str, level: str) -> None:
    names = names_of_degree(Education(degree=degree))

    assert names[0] == degree
    assert level in names


@pytest.mark.parametrize(
    "degree",
    [
        "Master Electrician",
        "MS Office Specialist",
        "Beauty therapy",
        "Diploma in Nursing",
        "Bachelor of Arts (incomplete)",
        "B.Tech, dropped after two years",
        "Bachelor of Science (did not graduate)",
        "Bachelor of Science (withdrew)",
        "BSc (left after 2 years)",
        "BSc (in progress)",
        "BSc - pursuing",
        "BSc candidate",
        "PhD (ABD)",
        "BSc, 2 years",
        "BSc coursework",
        "BSc (exchange semester)",
        "BSc in progress",
        "MBA Essentials certificate",
        "Master in Baking short course",
        "Associate Certified Coach",
    ],
)
def test_no_level_is_claimed_for_what_is_no_degree_or_was_not_finished(degree: str) -> None:
    assert names_of_degree(Education(degree=degree)) == (degree,)


@pytest.mark.parametrize(
    "beside",
    [
        {"field": "Nursing", "result": "First class"},
        {"field": "Computer Science & Engineering", "result": "7.8 CGPA"},
        {"result": "GPA: 3.8/4.0"},
        {"result": "First Class with Distinction, 82%"},
        {"result": "2:1"},
        {"institution": "Indian Institute of Technology (IIT), Bombay"},
        {"institution": "Example Graduate School of Business"},
        {"institution": "University of Wisconsin-Madison"},
        {"institution": "St. John's College, Agra"},
        {"institution": "Universidad de Sevilla"},
    ],
)
def test_a_subject_a_grade_and_a_school_leave_the_degree_as_it_is(beside: dict[str, str]) -> None:
    study = Education.model_validate({"degree": "BSc", **beside})

    assert "Bachelor's Degree" in names_of_degree(study)


@pytest.mark.parametrize(
    "beside",
    [
        {"field": "Nursing (minor)"},
        {"field": "Nursing, transferred"},
        {"field": "Nursing studies started"},
        {"field": "3 modules"},
        {"field": "Thesis outstanding"},
        {"result": "Withdrew"},
        {"result": "Attended two terms"},
        {"result": "Some classes"},
        {"result": "Study abroad"},
        {"result": "60 of 120 ECTS"},
        {"result": "60"},
        {"result": "3/4"},
        {"result": "3.8 GPA, transferred"},
        {"institution": "Example University (did not graduate)"},
        {"institution": "Example University, no degree"},
        {"institution": "Example University (ABD)"},
        {"institution": "Example University (non-degree)"},
        {"institution": "Example University - 2 years"},
        {"institution": "Example University \u2013 dropped out"},
        {"institution": "Example University first year only"},
        {"institution": "Example University (3 of 8 terms)"},
        {"institution": "Example University Summer School"},
        {"institution": "Example University MOOC"},
        {"institution": "Example University, gave up"},
    ],
)
def test_no_level_is_claimed_when_anything_else_is_said_of_the_course(
    beside: dict[str, str],
) -> None:
    study = Education.model_validate({"degree": "BSc", **beside})

    assert names_of_degree(study) == ("BSc",)


def test_an_optional_question_that_the_page_does_not_show_is_no_problem() -> None:
    questions = form(asked("Race", required=False, field="race"), asked("Name", field="name"))
    hidden = EntryProblem(question_id="race", obstacle="not_on_page")
    refused = EntryProblem(question_id="race", obstacle="not_offered")
    lost = EntryProblem(question_id="name", obstacle="not_on_page")
    new = EntryProblem(question_id="question_9", obstacle="unanswered", asked="Why us?")

    found = problems_that_matter(questions, (hidden, refused, lost, new))

    assert found == (refused, lost, new)
