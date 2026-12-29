import pytest

from applywell.schemas.profile import Residence
from applywell.services.application_answers.settled_questions import (
    FoundOnOwnPage,
    LivesIn,
    Settles,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.places import home_spellings, place_words


def living_in(city: str, region: str | None, country: str) -> LivesIn:
    home = Residence(city=city, region=region, country=country)
    return LivesIn(place_words(home), home_spellings(home))


IN_AUSTIN = living_in("Austin", "Texas", "US")
IN_LEEDS = living_in("Leeds", None, "GB")
IN_TBILISI = living_in("Tbilisi", None, "GE")
IN_PORTLAND = living_in("Portland", "Maine", "US")
IN_LONDON_ONTARIO = living_in("London", "Ontario", "CA")
IN_BONAIRE = living_in("Kralendijk", None, "BQ")
IN_BROOKLYN = living_in("Brooklyn, New York", "NY", "US")
IN_SPRINGFIELD = living_in("Springfield", "Greene County, Missouri", "US")
HERE = FoundOnOwnPage("Example Orchard")


@pytest.mark.parametrize(
    ("settles", "label"),
    [
        (IN_AUSTIN, "Are you located in the US?"),
        (IN_AUSTIN, "Do you currently live in the United States?"),
        (IN_LEEDS, "Do you live in the UK?"),
        (IN_LONDON_ONTARIO, "Are you based in Canada?"),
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
        (IN_AUSTIN, "Are you a resident of the US?"),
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
        (IN_AUSTIN, "Do you hold a local driving permit?"),
        (IN_AUSTIN, "Do you live in Leeds or are you willing to move?"),
        (IN_AUSTIN, "Do you live in Leeds with a driving licence?"),
        (IN_AUSTIN, "Have you ever lived in Leeds?"),
        (IN_AUSTIN, "Do you live in shared housing?"),
        (IN_AUSTIN, "Do you live in a smoke free home?"),
        (IN_AUSTIN, "Do you live in the area?"),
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
        (IN_AUSTIN, "What is your home country?", None),
        (IN_AUSTIN, "Home city", None),
        (IN_AUSTIN, "Home location", None),
        (IN_BROOKLYN, "City", "Brooklyn, New York"),
        (IN_BROOKLYN, "State", "NY"),
        (IN_SPRINGFIELD, "State", None),
        (IN_BONAIRE, "Country", "Bonaire, Sint Eustatius and Saba"),
        (IN_BONAIRE, "City", "Kralendijk"),
        (IN_AUSTIN, "Region", None),
        (IN_AUSTIN, "Location", None),
        (IN_AUSTIN, "Highest level of education", None),
        (IN_AUSTIN, "Where would you like to live?", None),
        (
            HERE,
            "Where did you see this job posted?",
            "Your careers page",
        ),
        (HERE, "How did you hear about our culture?", None),
        (HERE, "How did you hear about Example Orchard?", None),
        (HERE, "How did you hear about us?", None),
        (HERE, "How did you find us?", None),
        (HERE, "How did you first hear about our company?", None),
        (
            HERE,
            "How did you find out about this position at Example Orchard?",
            "Your careers page",
        ),
        (HERE, "How did you hear about Hillside?", None),
        (FoundOnOwnPage(None), "How did you hear about our opening?", "Your careers page"),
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
            HERE,
            "How did you hear about this position?",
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
