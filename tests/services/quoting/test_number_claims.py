import pytest

from applywell.services.quoting.number_claims import changes_a_number, keeps_all_numbers

NURSE = (
    "Worked as Staff Nurse at Riverside in Leeds from March 2019 until June 2021. There: Trained "
    "20 nurses on wound care Worked as Nurse at Hillside from 2015 until 2018. Has worked for 5 "
    "full years in all jobs together."
)


@pytest.mark.parametrize(
    ("text", "original"),
    [
        ("Cut costs by 5% for 20 clients", "Cut costs by 20% for 5 clients"),
        ("Raised $3 billion", "Raised $3 million"),
        ("Raised 3 million", "Raised $3 million"),
        ("Raised ₹3 million", "Raised $3 million"),
        ("Raised INR 3 million", "Raised USD 3 million"),
        ("Trained twenty nurses", "Trained two nurses"),
        ("Trained nurses", "Trained two nurses"),
        ("Trained two nurses", "Trained nurses"),
        ("Trained 20 doctors", "Trained 20 nurses"),
        ("Cut costs by 20 dollars", "Cut costs by 20%"),
        ("Cut costs 20x", "Cut costs by 20%"),
        ("Cut costs to 20%", "Cut costs by 20%"),
        ("Served 500+ clients", "Served 500 clients"),
        ("Served over 500 clients", "Served 500 clients"),
        ("Served 500 clients", "Served up to 500 clients"),
        ("Served more than 500 clients", "Served fewer than 500 clients"),
        ("Took 200 calls per hour", "Took 200 calls per day"),
        ("Took 200 calls a week", "Took 200 calls daily"),
        ("Answered 30 requests per minute", "Answered 30 requests per second"),
        ("Raised sales by 5% and cut costs by 20%", "Raised sales by 20% and cut costs by 5%"),
        ("Raised costs by 20% and cut sales by 5%", "Raised sales by 20% and cut costs by 5%"),
        ("Led 10 nurses in Leeds and 5 nurses in York", "Led 5 nurses in Leeds and 10 in York"),
        (
            "Led 10 nurses in Leeds and 5 nurses in York",
            "Led 5 nurses in Leeds and 10 nurses in York",
        ),
        (
            "Cut deploy time by 20 minutes and build time by 5 minutes",
            "Cut build time by 20 minutes and deploy time by 5 minutes",
        ),
        ("Cut build time from 5 to 20 minutes", "Cut build time from 20 to 5 minutes"),
        ("Built tools in 2021 and games in 2019", "Built tools in 2019 and games in 2021"),
        ("Halved the cost", "Doubled the cost"),
        ("Came second in the league", "Came first in the league"),
        ("Trained two hundred and five nurses", "Trained two hundred and fifty nurses"),
        ("Trained 10-15 nurses", "Trained 5-15 nurses"),
        ("Moved files to S3 with EC3", "Moved files to S3 with EC2"),
        ("Moved files to S3", "Moved files to S3 with EC2"),
    ],
)
def test_a_changed_number_is_never_kept(text: str, original: str) -> None:
    assert not keeps_all_numbers(text, original)


@pytest.mark.parametrize(
    ("text", "original"),
    [
        ("Reduced costs by 20% for 5 clients", "Cut costs by 20% for 5 clients"),
        ("For 5 clients, cut costs by 20%", "Cut costs by 20% for 5 clients"),
        ("Secured $3 million", "Raised $3 million"),
        ("Trained 2 nurses", "Trained two nurses"),
        ("Cared for 20 patients", "Provided care to 20 patients"),
        ("Served over 500 clients", "Served more than 500 clients"),
        ("Took 200 calls a day", "Took 200 calls per day"),
        ("Cut costs by 5% and raised sales by 20%", "Raised sales by 20% and cut costs by 5%"),
        ("Taught 20 nurses across 3 wards", "Trained 20 nurses across 3 wards"),
        ("Led a 5-nurse team", "Led a team of 5 nurses"),
        ("Moved files to S3", "Copied files to S3"),
        ("Wrote reports", "Made reports"),
    ],
)
def test_other_words_around_the_same_number_are_kept(text: str, original: str) -> None:
    assert keeps_all_numbers(text, original)


@pytest.mark.parametrize(
    "text",
    [
        "I worked as a nurse at Riverside from 2019 to 2021.",
        "I worked at Riverside from March 2019 and trained 20 nurses.",
        "At Riverside I trained twenty nurses on wound care.",
        "I have 5 years of experience.",
        "5 years",
        "5",
        "I was a nurse at Hillside until 2018.",
        "I am a nurse.",
    ],
)
def test_what_the_facts_say_can_be_said(text: str) -> None:
    assert not changes_a_number(text, NURSE)


@pytest.mark.parametrize(
    "text",
    [
        "I worked as a nurse at Hillside from 2019.",
        "I worked at Riverside from June 2019.",
        "I trained 5 nurses.",
        "I have 20 years of experience.",
        "I have 5+ years of experience.",
        "I have over five years of experience.",
        "I have six years of experience.",
        "6",
        "5%",
    ],
)
def test_what_the_facts_do_not_say_is_found(text: str) -> None:
    assert changes_a_number(text, NURSE)
