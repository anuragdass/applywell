from datetime import date
from typing import Final

import pytest

from applywell.schemas.application_forms import AnswerKind, Choice
from applywell.schemas.career import Certification, Education, Job, Language, Skill
from applywell.schemas.form_draft import DraftedAnswer
from applywell.schemas.profile import FactValue, JobPreferences, Residence
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers.draft_check import check_draft
from applywell.services.application_answers.known_facts import known_facts
from tests.services.application_answers.asking import asked, fact

NURSE: Final = (
    Residence(city="Austin", country="US"),
    JobPreferences(
        roles=("Nurse",), workplaces=frozenset({"remote", "hybrid"}), open_to_relocation=True
    ),
    Job(
        title="Nurse",
        start=PartialDate(year=2016, month=1),
        end=PartialDate(year=2026, month=2),
        highlights=(
            "Managed 3 wards and 12 people",
            "Used Epic for 3 years",
            "Ran Kubernetes for 12 teams",
        ),
    ),
    Education(
        institution="Hillside College",
        degree="Bachelor of Science",
        field="Biology",
        end=PartialDate(year=2014, month=None),
    ),
    Skill(name="German"),
    Skill(name="Docker"),
    Certification(name="PMP"),
    Language(name="Spanish"),
)
STAYS: Final = (
    Residence(city="Leeds", country="GB"),
    JobPreferences(roles=("Nurse",), workplaces=frozenset({"remote"}), open_to_relocation=False),
)
TOTAL, HOME, MOVES, PLACES = "jobs together.", "Lives in", "willing to move", "Accepts jobs"
KINDS: Final[tuple[AnswerKind, ...]] = ("single_choice", "short_text", "long_text")


def is_taken(
    question: str, answer: str, proof: str, kind: AnswerKind, person: tuple[FactValue, ...] = NURSE
) -> bool:
    """Whether the answer passes with the one line of the profile that holds these words."""
    known = known_facts([fact(one) for one in person], today=date(2026, 3, 15), max_bytes=9000)
    [cited] = [number for number, one in enumerate(known, 1) if proof in one.text]
    if kind == "single_choice":
        offered = (Choice(id="a", label=answer), Choice(id="b", label="Other"))
        asking = asked(question).model_copy(update={"kind": kind, "choices": offered})
        draft = DraftedAnswer(question=1, facts=[cited], known=True, choices=[1])
    else:
        asking = asked(question, kind)
        draft = DraftedAnswer(question=1, facts=[cited], known=True, text=answer)
    return check_draft(asking, draft, known) is not None


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("question", "answer", "proof"),
    [
        ("Do you have experience with Salesforce?", "Yes", "German"),
        ("Do you have a PMP certification?", "Yes", "German"),
        ("Do you speak French?", "Yes", "German"),
        ("Have you used Docker or Podman?", "Docker", "German"),
        ("Is your degree a bachelor or a master?", "Master", "German"),
        ("Are you a manager or an individual contributor?", "Manager", "Worked as Nurse"),
        ("Do you have a driving licence?", "Yes", HOME),
        ("Do you have a master's degree?", "Yes", "Bachelor"),
        ("How long have you used Kubernetes?", "10 years", TOTAL),
        ("How long have you used Kubernetes?", "12 years", "12 teams"),
        ("How long have you used Kubernetes?", "a year", "12 teams"),
        ("How much Kubernetes experience do you have?", "10 full years", TOTAL),
        ("What is your experience with Kubernetes?", "10 full years", TOTAL),
        ("How long have you been a manager?", "10 years", TOTAL),
        ("How many wards have you managed?", "12", "3 wards"),
        ("When did you start using Kubernetes?", "January 2016", "Worked as Nurse"),
        ("How many years of nursing experience do you have?", "5+ years", TOTAL),
        ("How many years of professional experience do you have?", "11+ years", TOTAL),
        ("How many years of professional experience do you have?", "3-5 years", TOTAL),
        ("How many years of professional experience do you have?", "More than 10 years", TOTAL),
        ("Highest level of education", "Master's Degree", "Bachelor"),
        ("Are you willing to relocate at your own expense?", "Yes", MOVES),
        ("Are you willing to relocate abroad?", "Yes", MOVES),
        ("Are you willing to relocate within 30 days?", "Yes", MOVES),
        ("Can you work onsite?", "Yes", PLACES),
        ("Preferred work arrangement", "On-site", PLACES),
        ("Country", "Canada", HOME),
    ],
)
def test_a_fact_about_something_else_proves_nothing(
    question: str, answer: str, proof: str, kind: AnswerKind
) -> None:
    assert not is_taken(question, answer, proof, kind)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("question", "answer", "proof"),
    [
        ("Can you relocate?", "Yes", MOVES),
        ("Can you move?", "Yes", MOVES),
        ("Can you work onsite?", "Yes", PLACES),
        ("Do you live in London?", "Yes", HOME),
        ("Do you live in the UK?", "No", HOME),
        ("Do you live in Great Britain?", "No", HOME),
        ("Do you live in England?", "No", HOME),
    ],
)
def test_an_answer_against_the_fact_is_refused(
    question: str, answer: str, proof: str, kind: AnswerKind
) -> None:
    assert not is_taken(question, answer, proof, kind, STAYS)


@pytest.mark.parametrize("kind", KINDS[:2])
@pytest.mark.parametrize(
    ("question", "answer", "proof"),
    [
        ("Do you have experience with Docker?", "Yes", "Docker"),
        ("Do you speak Spanish?", "Yes", "Spanish"),
        ("Do you have a PMP certification?", "Yes", "PMP"),
        ("Do you have a bachelor's degree?", "Yes", "Bachelor"),
        ("Highest level of education", "Bachelor's Degree", "Bachelor"),
        ("Can you relocate?", "Yes", MOVES),
        ("How many wards have you managed?", "3", "3 wards"),
        ("How many people have you managed?", "12", "3 wards"),
        ("How long have you used Epic?", "3 years", "3 years"),
        ("How many years of professional experience do you have?", "5+ years", TOTAL),
        ("How many years of professional experience do you have?", "6-10 years", TOTAL),
        ("How many years of professional experience do you have?", "More than 5 years", TOTAL),
        ("How many years of professional experience do you have?", "10 or more", TOTAL),
        ("Country", "USA", HOME),
        ("Country", "United States of America", HOME),
        ("Preferred work arrangement", "Hybrid", PLACES),
        ("How did you hear about us?", "Your website", "This job"),
        ("How did you hear about this job?", "Careers site", "This job"),
        ("How did you hear about this position?", "Corporate website", "This job"),
    ],
)
def test_another_name_for_what_the_fact_says_is_taken(
    question: str, answer: str, proof: str, kind: AnswerKind
) -> None:
    assert is_taken(question, answer, proof, kind)


def test_a_degree_that_is_not_finished_or_not_the_only_one_is_not_the_highest() -> None:
    studying = Education(institution="Hillside College", degree="Bachelor of Science")
    done = studying.model_copy(update={"end": PartialDate(year=2014, month=None)})
    master = done.model_copy(update={"degree": "Master of Science"})
    highest = ("Highest level of education", "Bachelor's Degree", "Bachelor", KINDS[0])

    assert is_taken(*highest, (done,))
    assert not is_taken(*highest, (studying,))
    assert not is_taken(*highest, (done, master))


@pytest.mark.parametrize(
    ("home", "question", "answer"),
    [
        (("Belfast", "GB"), "Do you live in Northern Ireland?", "No"),
        (("Brooklyn", "US"), "Do you live in New York City?", "No"),
        (("Atlanta", "US"), "Do you live in Georgia?", "No"),
        (("Bengaluru", "IN"), "Do you live in Bangalore?", "No"),
        (("Ankara", "TR"), "Do you live in Turkey?", "No"),
        (("Ponce", "PR"), "Do you live in the United States?", "No"),
        (("Leeds", "GB"), "Do you live in France?", "Yes"),
    ],
)
def test_a_place_with_two_names_or_inside_another_is_left_open(
    home: tuple[str, str], question: str, answer: str
) -> None:
    city, country = home
    person = (Residence(city=city, country=country),)

    assert not is_taken(question, answer, HOME, "single_choice", person)
