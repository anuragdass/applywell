import pytest

from applywell.services.quoting.new_claims import adds_a_claim


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Mentored 2 managers", "Reported to 2 managers"),
        ("Oversaw 2 managers", "Reported to 2 managers"),
        ("Delivered 4 projects", "Started 4 projects"),
        ("Held 3 jobs", "Interviewed for 3 jobs"),
        ("Performed 4 operations", "Attended 4 operations"),
        ("Won 6 clients", "Pitched to 6 clients"),
        ("Signed 3 clients", "Lost 3 clients"),
        ("Created 5 designs", "Reviewed 5 designs"),
        ("Trained 5 nurses", "Was trained by 5 nurses"),
        ("Was trained by 5 nurses", "Trained 5 nurses"),
        ("Trained all nurses", "Trained nurses"),
        ("Successfully trained nurses", "Trained nurses"),
        ("Cut sales by 20%", "Improved sales by 20%"),
        ("Improved sales by 20%", "Cut sales by 20%"),
        ("Raised load time by 20%", "Improved load time by 20%"),
        ("Raised bounce rate by 5%", "Improved bounce rate by 5%"),
        ("Extended cycle time", "Improved cycle time"),
        ("Raised morale", "Improved morale"),
    ],
)
def test_a_word_that_claims_something_new_is_found(text: str, source: str) -> None:
    assert adds_a_claim(text, source)


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Served 200 customers a day", "Helped 200 customers a day"),
        ("Took part in 3 hackathons", "Participated in 3 hackathons"),
        ("Planning events", "Planned an event"),
        ("Took orders monthly", "Was taking orders each month"),
        ("Reduced attrition by 5%", "Improved attrition by 5%"),
        ("Improved attrition by 5%", "Reduced attrition by 5%"),
        ("Increased on-time delivery by 10%", "Improved on-time delivery by 10%"),
        ("Increased uptime at lower cost", "Improved uptime at lower cost"),
        ("Cut load time by 20%", "Improved load time by 20%"),
        ("Supported three clients", "Assisted 3 customers"),
    ],
)
def test_the_same_in_other_words_adds_nothing(text: str, source: str) -> None:
    assert not adds_a_claim(text, source)


def test_words_that_the_caller_knows_to_add_nothing_pass() -> None:
    assert adds_a_claim("I have experience with Docker", "Skill: Docker")
    assert not adds_a_claim(
        "I have experience with Docker", "Skill: Docker", allowed=frozenset({"experience"})
    )
