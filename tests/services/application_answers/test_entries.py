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
from applywell.schemas.career import DegreeLevel, Education, Job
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
            level="bachelor",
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
    ("level", "expected"),
    [
        ("high_school", "High School"),
        ("associate", "Associate's Degree"),
        ("bachelor", "Bachelor's Degree"),
        ("master", "Master's Degree"),
        ("mba", "Master of Business Administration"),
        ("phd", "Doctor of Philosophy"),
        ("other_doctorate", "Doctorate"),
    ],
)
def test_a_degree_has_the_names_of_the_level_the_person_gave_it(
    level: DegreeLevel, expected: str
) -> None:
    names = names_of_degree(Education(degree="Diplom", level=level))

    assert names[0] == "Diplom"
    assert expected in names


def test_no_level_is_claimed_that_the_person_did_not_give() -> None:
    assert names_of_degree(Education(degree="Bachelor of Science")) == ("Bachelor of Science",)


def test_a_degree_that_was_not_finished_is_not_chosen_from_a_list() -> None:
    assert names_of_degree(Education(degree="Bachelor's Degree", level="none_of_these")) == ()


def test_a_doctorate_in_medicine_or_law_is_not_taken_for_another_one() -> None:
    names = names_of_degree(Education(degree="Juris Doctor", level="other_doctorate"))

    assert not [name for name in names if "Ph" in name]


def test_an_optional_question_that_the_page_does_not_show_is_no_problem() -> None:
    questions = form(asked("Race", required=False, field="race"), asked("Name", field="name"))
    hidden = EntryProblem(question_id="race", obstacle="not_on_page")
    refused = EntryProblem(question_id="race", obstacle="not_offered")
    lost = EntryProblem(question_id="name", obstacle="not_on_page")
    new = EntryProblem(question_id="question_9", obstacle="unanswered", asked="Why us?")

    found = problems_that_matter(questions, (hidden, refused, lost, new))

    assert found == (refused, lost, new)


def test_a_doctorate_chosen_before_there_were_two_kinds_is_asked_about_again() -> None:
    stored = {"kind": "education", "degree": "Ph.D.", "level": "doctorate"}

    assert Education.model_validate(stored).level is None
