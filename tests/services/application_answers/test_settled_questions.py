import pytest

from applywell.services.application_answers.settled_questions import Settled, asks_only_about
from tests.services.application_answers.asking import asked


@pytest.mark.parametrize(
    ("topic", "label"),
    [
        ("home", "Do you live in Leeds?"),
        ("home", "Are you currently based in the San Francisco Bay Area?"),
        ("home", "Are you a resident of New York?"),
        ("workplaces", "Are you comfortable working on-site?"),
        ("workplaces", "Are you open to working in a hybrid environment?"),
        ("workplaces", "Are you willing to work in the office?"),
        ("workplaces", "Would you be open to a remote role?"),
        ("moving", "Are you willing to relocate?"),
        ("moving", "Are you open to relocation for this role?"),
        ("moving", "Would you consider moving to Leeds?"),
        ("years", "Do you have at least 5 years of professional experience?"),
        ("years", "Do you have 5+ years of work experience?"),
        ("years", "How many years of total experience do you have?"),
    ],
)
def test_a_question_about_nothing_else_is_settled(topic: Settled, label: str) -> None:
    assert asks_only_about(topic, asked(label))


@pytest.mark.parametrize(
    ("topic", "label"),
    [
        ("home", "Do you hold a local driving permit?"),
        ("home", "Do you live in Leeds or are you willing to move?"),
        ("home", "Do you live in Leeds with a driving licence?"),
        ("home", "Have you ever lived in Leeds?"),
        ("workplaces", "Do you have experience with Microsoft Office?"),
        ("workplaces", "Have you led remote teams?"),
        ("workplaces", "Are you comfortable working with remote teams?"),
        ("workplaces", "Are you able to work on site three days a week?"),
        ("moving", "Have you moved data between databases?"),
        ("moving", "Are you willing to move heavy boxes?"),
        ("years", "Do you have 5 years of experience with Kubernetes?"),
        ("years", "How many years of Python experience do you have?"),
        ("years", "Do you have 5 years of relevant experience?"),
        ("years", "Have you worked nights in the last 5 years?"),
    ],
)
def test_a_question_that_only_shares_a_word_is_not(topic: Settled, label: str) -> None:
    assert not asks_only_about(topic, asked(label))
