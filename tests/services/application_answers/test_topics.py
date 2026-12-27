import pytest

from applywell.schemas.application_forms import SectionKind
from applywell.services.application_answers.topics import topic_for_the_person
from tests.services.application_answers.asking import asked


@pytest.mark.parametrize(
    ("label", "topic"),
    [
        ("Will you require sponsorship?", "work_permission"),
        ("Do you hold an H-1B visa?", "work_permission"),
        ("What is your citizenship status in Singapore?", "work_permission"),
        ("What are your salary expectations?", "pay"),
        ("Expected CTC (in LPA)", "pay"),
        ("Gender:", "identity"),
        ("Are you at least 18 years of age?", "identity"),
        ("PROTECTED VETERAN STATUS", "identity"),
        ("Do you live with a disability (as outlined by the ADA)?", "identity"),
        ("Have you ever been convicted of a felony?", "record"),
        ("Agreement to Arbitrate", "agreement"),
        ("I certify that my answers are true", "agreement"),
        ("Example Orchard Candidate Privacy Policy", "agreement"),
        ("I agree to work three days a week in the office", "agreement"),
        ("Are you a close relative of a government official?", "relationship"),
        ("Passport number", "document"),
        ("What is your home address?", "document"),
    ],
)
def test_a_private_or_legal_question_is_for_the_person(label: str, topic: str) -> None:
    assert topic_for_the_person(asked(label)) == topic


@pytest.mark.parametrize(
    "label",
    [
        "Why do you want to work here?",
        "Do you have 6+ years of experience focused on privacy and data protection?",
        "How did you hear about this job?",
        "Which certifications do you hold?",
        "Tell us how you agree on priorities with others",
        "Which languages do you speak?",
        "How do you manage a garden?",
    ],
)
def test_a_question_about_the_work_is_not_kept_back(label: str) -> None:
    assert topic_for_the_person(asked(label)) is None


@pytest.mark.parametrize(
    ("section", "topic"),
    [("compliance", "identity"), ("demographic", "identity"), ("consent", "agreement")],
)
def test_a_private_section_is_for_the_person_whatever_it_asks(
    section: SectionKind, topic: str
) -> None:
    question = asked("Favourite tree?").model_copy(update={"section": section})

    assert topic_for_the_person(question) == topic


def test_the_text_below_a_question_counts_too_but_its_label_comes_first() -> None:
    explained = asked("Our policy").model_copy(
        update={"description": "By submitting, you consent to a background check."}
    )
    labelled = asked("Your salary").model_copy(update={"description": explained.description})

    assert topic_for_the_person(explained) == "record"
    assert topic_for_the_person(labelled) == "pay"
