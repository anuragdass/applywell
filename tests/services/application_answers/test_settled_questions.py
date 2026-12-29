import pytest

from applywell.schemas.profile import Residence
from applywell.services.application_answers.settled_questions import (
    FoundOnOwnPage,
    HasJob,
    HasWorked,
    LivesIn,
    Settles,
    has_skill,
    is_certified,
    speaks,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.places import place_spellings, place_words


def living_in(city: str, region: str | None, country: str) -> LivesIn:
    written = place_words(Residence(city=city, region=region, country=country))
    return LivesIn(written, place_spellings(written))


IN_AUSTIN = living_in("Austin", "Texas", "US")
IN_LEEDS = living_in("Leeds", None, "GB")
IN_TBILISI = living_in("Tbilisi", None, "GE")
IN_PORTLAND = living_in("Portland", "Maine", "US")
IN_LONDON_ONTARIO = living_in("London", "Ontario", "CA")
TEN_YEARS = HasWorked(10)
AT_RIVERSIDE = HasJob("Staff Nurse", "Riverside")


@pytest.mark.parametrize(
    ("settles", "label"),
    [
        (IN_AUSTIN, "Are you located in the US?"),
        (IN_AUSTIN, "Do you currently live in the United States?"),
        (IN_LEEDS, "Do you live in the UK?"),
        (IN_LONDON_ONTARIO, "Are you a resident of Canada?"),
        (TEN_YEARS, "Do you have more than 9 years of experience?"),
        (TEN_YEARS, "Do you have at least 5 years of experience?"),
        (TEN_YEARS, "Do you have ten years of experience?"),
        (AT_RIVERSIDE, "Are you currently employed?"),
        (has_skill("Excel"), "Do you know Excel?"),
        (has_skill("Excel"), "Do you have any experience with Excel?"),
        (has_skill("Excel"), "Have you ever used Excel?"),
        (has_skill("Python"), "Do you have Python experience?"),
        (speaks("Spanish"), "Do you speak Spanish?"),
        (is_certified("PMP"), "Do you have a PMP certification?"),
        (is_certified("PMP certificate"), "Are you PMP certified?"),
    ],
)
def test_a_fact_that_is_the_answer_says_yes(settles: Settles, label: str) -> None:
    assert settles.is_true(plain_words(label))


@pytest.mark.parametrize(
    ("settles", "label"),
    [
        (IN_AUSTIN, "Do you live in Leeds?"),
        (IN_AUSTIN, "Do you live in Austin?"),
        (IN_AUSTIN, "Are you a resident of Texas?"),
        (IN_AUSTIN, "Are you located in the US or Canada?"),
        (IN_AUSTIN, "Are you located in the US, UK?"),
        (IN_AUSTIN, "Are you located in Austin or Toronto?"),
        (IN_LEEDS, "Are you based in England or Wales?"),
        (IN_PORTLAND, "Are you located in Portland?"),
        (IN_TBILISI, "Do you live in Georgia?"),
        (IN_AUSTIN, "Can you work remotely?"),
        (IN_AUSTIN, "Are you able to work on-site?"),
        (IN_AUSTIN, "Are you willing to relocate?"),
        (IN_AUSTIN, "Are you willing to relocate to Austin, TX?"),
        (TEN_YEARS, "Do you have more than 10 years of experience?"),
        (TEN_YEARS, "Do you have 11+ years of work experience?"),
        (IN_AUSTIN, "Do you hold a local driving permit?"),
        (IN_AUSTIN, "Do you live in Leeds or are you willing to move?"),
        (IN_AUSTIN, "Do you live in Leeds with a driving licence?"),
        (IN_AUSTIN, "Have you ever lived in Leeds?"),
        (IN_AUSTIN, "Do you live in shared housing?"),
        (IN_AUSTIN, "Do you live in a smoke free home?"),
        (IN_AUSTIN, "Do you live in the area?"),
        (TEN_YEARS, "Do you have 5 years of experience with Kubernetes?"),
        (TEN_YEARS, "How many years of Python experience do you have?"),
        (TEN_YEARS, "Do you have 5 years of relevant experience?"),
        (TEN_YEARS, "Have you worked nights in the last 5 years?"),
        (has_skill("Amazon Web Services"), "Have you ever worked for Amazon?"),
        (has_skill("Amazon Web Services"), "Do you have experience with Amazon?"),
        (has_skill("Excel"), "Do you have experience with Excel and Word?"),
        (has_skill("Excel"), "Do you have work experience with Excel?"),
        (has_skill("Excel"), "Do you have prior work experience with Excel?"),
        (has_skill("Excel"), "Do you have previous experience with Excel?"),
        (has_skill("Excel"), "Do you have hands-on experience with Excel?"),
        (has_skill("Excel"), "Have you worked with Excel?"),
        (TEN_YEARS, "Do you have 5 years of full-time experience?"),
        (TEN_YEARS, "Do you have 5 years of professional experience?"),
        (has_skill("Python"), "Do you have 4 years of Python experience?"),
        (has_skill("Python"), "Do you have professional Python experience?"),
        (has_skill("German"), "How familiar are you with Salesforce?"),
        (has_skill("Kubernetes"), "Where did you use Kubernetes?"),
        (speaks("Spanish"), "Do you speak fluent Spanish?"),
        (is_certified("PMP"), "Do you have a current PMP certification?"),
        (AT_RIVERSIDE, "Do you currently work at Riverside?"),
        (AT_RIVERSIDE, "Have you been a shop manager?"),
    ],
)
def test_a_question_that_asks_for_more_is_not_settled(settles: Settles, label: str) -> None:
    assert not settles.is_true(plain_words(label))


@pytest.mark.parametrize(
    ("settles", "label", "answer"),
    [
        (IN_AUSTIN, "Where do you live?", "Austin, Texas, United States"),
        (IN_AUSTIN, "City", "Austin"),
        (IN_AUSTIN, "What is your current state?", "Texas"),
        (IN_AUSTIN, "Which country do you live in?", "United States"),
        (IN_LEEDS, "State", None),
        (IN_AUSTIN, "Region", None),
        (IN_AUSTIN, "Location", None),
        (IN_AUSTIN, "Highest level of education", None),
        (IN_AUSTIN, "Where would you like to live?", None),
        (TEN_YEARS, "How many years of work experience do you have?", "10"),
        (TEN_YEARS, "How many years of full-time work experience do you have?", None),
        (TEN_YEARS, "How many years of nursing experience do you have?", None),
        (AT_RIVERSIDE, "What is your current job title?", "Staff Nurse"),
        (AT_RIVERSIDE, "Current employer", "Riverside"),
        (HasJob("Staff Nurse", None), "Current employer", None),
        (AT_RIVERSIDE, "Previous employer", None),
        (
            FoundOnOwnPage("Example Orchard"),
            "Where did you see this job posted?",
            "Your careers page",
        ),
        (FoundOnOwnPage("Example Orchard"), "How did you hear about our culture?", None),
        (
            FoundOnOwnPage("Example Orchard"),
            "How did you hear about Example Orchard?",
            "Your careers page",
        ),
        (
            FoundOnOwnPage("Example Orchard"),
            "How did you find out about this position at Example Orchard?",
            "Your careers page",
        ),
        (FoundOnOwnPage("Example Orchard"), "How did you hear about Hillside?", None),
        (FoundOnOwnPage(None), "How did you hear about us?", "Your careers page"),
        (has_skill("Excel"), "Excel", None),
    ],
)
def test_a_fact_is_told_only_where_it_is_the_whole_answer(
    settles: Settles, label: str, answer: str | None
) -> None:
    assert settles.says(plain_words(label)) == answer


@pytest.mark.parametrize(
    ("settles", "label", "named", "others"),
    [
        (IN_LEEDS, "Country", ["UK", "United Kingdom"], ["Leeds", "Ireland"]),
        (IN_AUSTIN, "State", ["Texas", "TX"], ["Austin", "Utah"]),
        (IN_AUSTIN, "Where are you based?", [], ["Austin", "Austin, TX", "USA"]),
        (IN_LEEDS, "State", [], ["Leeds", ""]),
        (IN_LONDON_ONTARIO, "Where are you based?", [], ["London, Ontario", "London"]),
        (IN_PORTLAND, "City", [], ["Portland", "Seattle"]),
        (
            TEN_YEARS,
            "Years of experience",
            ["10+ years", "6-11 years", "5+", "More than 5 years", "10 or more"],
            [
                "10",
                "10 years",
                "More than 10 years",
                "6-10 years",
                "3-5 years",
                "11+",
                "9 years",
                "Many",
            ],
        ),
        (AT_RIVERSIDE, "Current employer", ["Riverside"], ["Riverside North", ""]),
        (
            FoundOnOwnPage("Example Orchard"),
            "How did you hear about us?",
            ["Your website", "Careers page", "Company website"],
            ["LinkedIn", "Job website"],
        ),
    ],
)
def test_a_choice_can_be_another_name_for_the_fact(
    settles: Settles, label: str, named: list[str], others: list[str]
) -> None:
    found = [one for one in named + others if settles.is_named(plain_words(label), one)]
    assert found == named
