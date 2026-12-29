import pytest

from applywell.schemas.application_answers import Answered, ChoiceAnswer, TextAnswer
from applywell.schemas.application_forms import Choice, Question
from applywell.schemas.career import Certification, Education, Job, Language, Skill
from applywell.schemas.profile import ConfirmedFact, JobPreferences, Residence
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers.from_profile import answer_from_profile
from applywell.services.application_answers.work_permission import JobAsked
from tests.services.application_answers.asking import NOW, asked, fact

HOME = fact(Residence(city="Austin", region="Texas", country="US"))
WISHES = fact(
    JobPreferences(roles=("Nurse",), workplaces=frozenset({"hybrid"}), open_to_relocation=True)
)
PRESENT = fact(
    Job(title="Nurse", employer="Riverside", start=PartialDate(year=2016, month=1), current=True)
)
PAST = fact(
    Job(
        title="Porter",
        employer="Hillside",
        start=PartialDate(year=2014, month=1),
        end=PartialDate(year=2015, month=12),
        highlights=("Used Epic for 3 years",),
    )
)
STUDY = fact(
    Education(institution="Hillside College", degree="BSc", end=PartialDate(year=2013, month=None))
)
EXCEL, SPANISH = fact(Skill(name="Excel")), fact(Language(name="Spanish"))
PMP = fact(Certification(name="PMP"))
FACTS = (HOME, WISHES, PRESENT, PAST, STUDY, EXCEL, SPANISH, PMP)


JOB = JobAsked.at("Example Orchard", ("Dallas, TX",))


def answer(
    question: Question, facts: tuple[ConfirmedFact, ...] = FACTS, job: JobAsked = JOB
) -> Answered | None:
    return answer_from_profile(question, facts, job, today=NOW.date())


def offering(label: str, *choices: str) -> Question:
    offered = tuple(Choice(id=one, label=one) for one in choices)
    return asked(label).model_copy(update={"kind": "single_choice", "choices": offered})


@pytest.mark.parametrize(
    ("label", "said", "proof"),
    [
        ("What is your current job title?", "Nurse", (PRESENT,)),
        ("Current employer", "Riverside", (PRESENT,)),
        ("City", "Austin", (HOME,)),
        ("How many years of experience do you have?", "12", (PRESENT, PAST)),
        ("Highest level of education", "BSc", (STUDY,)),
        ("Are you willing to relocate?", "Yes", (WISHES, HOME)),
        ("Do you know Excel?", "Yes", (EXCEL,)),
        ("Do you speak Spanish?", "Yes", (SPANISH,)),
        ("Do you have a PMP certification?", "Yes", (PMP,)),
        ("How did you hear about this job?", "Your careers page", ()),
    ],
)
def test_the_profile_answers_what_it_settles(
    label: str, said: str, proof: tuple[ConfirmedFact, ...]
) -> None:
    assert answer(asked(label)) == Answered(
        question_id="question_1",
        value=TextAnswer(text=said),
        origin="profile",
        fact_ids=tuple(one.id for one in proof),
    )


@pytest.mark.parametrize(
    ("question", "taken"),
    [
        (asked("Do you live in Leeds?", "yes_no"), "0"),
        (asked("Do you live in Austin?", "yes_no"), "1"),
        (offering("Are you open to relocation?", "Yes", "No", "Maybe"), "Yes"),
        (offering("Country", "Canada", "USA"), "USA"),
        (offering("Years of experience", "0-5 years", "6-10 years", "10+ years"), "10+ years"),
        (offering("Highest level of education", "Master's", "Bachelor's"), "Bachelor's"),
        (offering("Preferred work arrangement", "Remote", "Hybrid"), "Hybrid"),
        (offering("How did you hear about us?", "LinkedIn", "Your website"), "Your website"),
    ],
)
def test_the_choice_that_says_the_same_is_taken(question: Question, taken: str) -> None:
    found = answer(question)

    assert found is not None
    assert found.value == ChoiceAnswer(choice_ids=(taken,))


@pytest.mark.parametrize(
    "question",
    [
        asked("How many years have you worked as a nurse?"),
        asked("How long did you work at Riverside?"),
        asked("Have you worked as a data scientist?", "yes_no"),
        asked("Do you know Word?", "yes_no"),
        asked("Do you live in Dallas?", "yes_no"),
        asked("Tell us about your experience", "long_text"),
        asked("Do you know Excel?", "yes_no").model_copy(update={"description": "Expert level"}),
        offering("Are you willing to relocate?", "Yes, at my own expense", "No"),
        offering("Years of experience", "5+ years", "10+ years"),
        offering("Country", "Canada", "Mexico"),
    ],
)
def test_what_is_not_certain_is_not_answered(question: Question) -> None:
    assert answer(question) is None


def test_a_job_that_ended_is_not_the_present_one() -> None:
    assert answer(asked("Current employer"), (PAST,)) is None
    assert answer(asked("Are you currently employed?"), (PAST,)) is None


def test_of_two_present_jobs_none_is_named() -> None:
    other = fact(Job(title="Tutor", employer="Hillside", current=True))

    assert answer(asked("Current employer"), (PRESENT, other)) is None


@pytest.mark.parametrize(
    "end", [None, PartialDate(year=2026, month=None), PartialDate(year=2028, month=None)]
)
def test_a_degree_that_is_not_finished_is_not_held(end: PartialDate | None) -> None:
    unfinished = fact(Education(degree="BSc", end=end))

    assert answer(asked("Do you have a BSc?"), (unfinished,)) is None
    assert answer(asked("Highest level of education"), (unfinished,)) is None


def test_of_two_degrees_none_is_called_the_highest() -> None:
    master = fact(Education(degree="MSc", end=PartialDate(year=2015, month=None)))

    assert answer(asked("Highest level of education"), (STUDY, master)) is None


@pytest.mark.parametrize(("skill", "asked_for"), [("C", "C++"), ("C++", "C"), ("C#", "C#")])
def test_names_that_differ_by_a_sign_are_not_mixed_up(skill: str, asked_for: str) -> None:
    question = asked(f"Do you have experience with {asked_for}?")

    assert answer(question, (fact(Skill(name=skill)),)) is None


@pytest.mark.parametrize(
    ("degree", "end"),
    [
        ("Bachelor of Science (did not graduate)", 2012),
        ("BSc, coursework only", 2012),
        ("MBA Essentials certificate", 2020),
        ("Master in Baking short course", 2020),
    ],
)
def test_a_course_beside_a_degree_is_not_the_degree(degree: str, end: int) -> None:
    study = fact(Education(degree=degree, end=PartialDate(year=end, month=None)))

    for question in (
        asked("Do you have a degree?"),
        asked("Do you have a Bachelor's degree?"),
        asked("Do you have a Master's degree?"),
        asked("Do you have an MBA?"),
        asked("Highest level of education"),
    ):
        assert answer(question, (study,)) is None


@pytest.mark.parametrize(
    ("locations", "open_to_moving", "said"),
    [
        (("Austin, TX",), False, "Yes"),
        (("Dallas, TX",), True, "Yes"),
        (("Dallas, TX",), False, None),
        (("Berlin",), True, None),
        (("Austin, TX", "Berlin"), True, None),
        ((), True, None),
    ],
)
def test_an_office_is_accepted_only_where_the_person_would_be(
    locations: tuple[str, ...], said: str | None, *, open_to_moving: bool
) -> None:
    wishes = fact(
        JobPreferences(
            roles=("Nurse",),
            workplaces=frozenset({"onsite"}),
            open_to_relocation=open_to_moving,
        )
    )
    job = JobAsked.at("Example Orchard", locations)

    found = answer(asked("Are you able to work in our office?"), (HOME, wishes), job)

    assert (found.value if found else None) == (TextAnswer(text=said) if said else None)


def test_without_a_home_nothing_is_said_of_an_office_or_a_move() -> None:
    wishes = fact(
        JobPreferences(
            roles=("Nurse",), workplaces=frozenset({"onsite", "remote"}), open_to_relocation=True
        )
    )

    assert answer(asked("Can you work on-site?"), (wishes,)) is None
    assert answer(asked("Are you willing to relocate?"), (wishes,)) is None
    assert answer(asked("Can you work remotely?"), (wishes,)) is not None


def test_more_months_than_a_range_holds_leave_the_choice_open() -> None:
    question = offering("Years of experience", "5-12 years", "More than 12 years")

    assert answer(question) is None
