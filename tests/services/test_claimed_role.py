import pytest

from applywell.services.claimed_role import claims_a_larger_role


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Moved 14 services to Docker", "Helped the team to move 14 services to Docker"),
        ("Moved services with the team", "Was helping the team to move services"),
        ("Raised sales by 12%", "Was part of the team that raised sales by 12%"),
        ("Planned the garden", "Planned the garden together with two colleagues"),
        ("Led the move to Docker", "Worked on the move to Docker"),
        ("Managed 40 shops", "Visited 40 shops"),
        ("Expert in soil testing", "Tested soil"),
        ("Trained 5 surgeons", "Assisted 5 surgeons"),
    ],
)
def test_a_larger_role_is_noticed(text: str, source: str) -> None:
    assert claims_a_larger_role(text, source)


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Assisted in moving 14 services", "Helped the team with moving 14 services"),
        ("Contributed to sales growth of 12%", "Was part of the team that raised sales by 12%"),
        ("Planned the garden as a team", "Planned the garden together with colleagues"),
        ("Led 6 gardeners", "Was leading a group of 6 gardeners"),
        ("Tested soil", "Did the testing of soil"),
        ("Served 200 customers a day", "Helped 200 customers a day"),
        ("Served over 60 guests", "Assisted more than 60 guests"),
    ],
)
def test_the_same_role_in_other_words_is_fine(text: str, source: str) -> None:
    assert not claims_a_larger_role(text, source)
