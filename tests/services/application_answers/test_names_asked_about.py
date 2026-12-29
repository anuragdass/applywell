import pytest

from applywell.services.application_answers.names_asked_about import is_certainly_not_asked_about


@pytest.mark.parametrize(
    ("held", "asked", "unrelated"),
    [
        ("Excel", "do you have experience with python", True),
        ("Excel", "do you have experience with python and excel", False),
        ("Excel", "do you have experience with python and sql", False),
        ("SQL", "do you have experience with python", False),
        ("French", "do you speak german", True),
        ("C++", "do you have experience with python", False),
        ("Excel", "do you have experience", False),
    ],
)
def test_two_names_are_unrelated_only_where_that_is_listed(
    held: str, asked: str, *, unrelated: bool
) -> None:
    assert is_certainly_not_asked_about(held, asked) is unrelated
