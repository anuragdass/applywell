import pytest

from applywell.schemas.application_answers import Answered, ChoiceAnswer, TextAnswer
from applywell.schemas.application_forms import Choice, Question
from applywell.schemas.career import Certification, Education, Job, Language, Skill
from applywell.schemas.profile import ConfirmedFact, JobPreferences, Residence
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers.from_profile import answer_from_profile
from tests.services.application_answers.asking import asked, fact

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


def answer(question: Question, facts: tuple[ConfirmedFact, ...] = FACTS) -> Answered | None:
    return answer_from_profile(question, facts, company="Example Orchard")


def offering(label: str, *choices: str) -> Question:
    offered = tuple(Choice(id=one, label=one) for one in choices)
    return asked(label).model_copy(update={"kind": "single_choice", "choices": offered})


@pytest.mark.parametrize(
    ("label", "said", "proof"),
    [
        ("City", "Austin", (HOME,)),
        ("Current location", "Austin, Texas, United States", (HOME,)),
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
        (asked("Do you live in the US?", "yes_no"), "1"),
        (offering("Country", "Canada", "USA"), "USA"),
        (offering("How did you hear about this job?", "LinkedIn", "Your website"), "Your website"),
    ],
)
def test_the_choice_that_says_the_same_is_taken(question: Question, taken: str) -> None:
    found = answer(question)

    assert found is not None
    assert found.value == ChoiceAnswer(choice_ids=(taken,))


@pytest.mark.parametrize(
    "question",
    [
        asked("What is your current job title?"),
        asked("Current employer"),
        asked("Are you currently employed?", "yes_no"),
        asked("How many years of experience do you have?"),
        asked("Do you have at least 5 years of experience?", "yes_no"),
        asked("Do you know Excel?", "yes_no"),
        asked("Do you speak Spanish?", "yes_no"),
        asked("Do you have a PMP certification?", "yes_no"),
        asked("How did you first hear about our company?"),
        asked("How many years have you worked as a nurse?"),
        asked("How long did you work at Riverside?"),
        asked("Have you worked as a data scientist?", "yes_no"),
        asked("Do you know Word?", "yes_no"),
        asked("Do you live in Dallas?", "yes_no"),
        asked("Do you live in Leeds?", "yes_no"),
        asked("Are you located in the US or Canada?", "yes_no"),
        asked("Are you willing to relocate?", "yes_no"),
        asked("Can you work remotely?", "yes_no"),
        asked("Are you able to work in our office?", "yes_no"),
        asked("Do you have a degree?", "yes_no"),
        asked("Do you have a BSc?", "yes_no"),
        asked("Highest level of education"),
        offering("City", "Austin", "Dallas"),
        offering("Preferred work arrangement", "Remote", "Hybrid"),
        offering("Years of experience", "12 years", "More than 12 years"),
        asked("Tell us about your experience", "long_text"),
        asked("City").model_copy(update={"description": "Where you would work"}),
        offering("Are you willing to relocate?", "Yes, at my own expense", "No"),
        offering("Country", "Canada", "Mexico"),
    ],
)
def test_what_is_not_certain_is_not_answered(question: Question) -> None:
    assert answer(question) is None
