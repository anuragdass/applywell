import pytest

from applywell.schemas.profile import Residence
from applywell.services.application_answers.settled_questions import (
    AcceptsWorkplaces,
    FoundOnOwnPage,
    HasJob,
    HasWorked,
    HoldsDegree,
    LivesIn,
    Settles,
    Verdict,
    WouldMove,
    has_skill,
    is_certified,
    speaks,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.places import place_spellings, place_words


def living_in(city: str, region: str | None, country: str) -> LivesIn:
    written = place_words(Residence(city=city, region=region, country=country))
    return LivesIn(written, place_spellings(written), country)


IN_AUSTIN = living_in("Austin", "Texas", "US")
IN_LEEDS = living_in("Leeds", None, "GB")
IN_DUBAI = living_in("Dubai", None, "AE")
REMOTE = AcceptsWorkplaces(frozenset({"remote"}))
HYBRID = AcceptsWorkplaces(frozenset({"hybrid"}))
STAYS = WouldMove(willing=False, country="US")
MOVES = WouldMove(willing=True, country="US")
TEN_YEARS = HasWorked(10)
ANYWHERE = AcceptsWorkplaces(frozenset({"remote", "hybrid", "onsite"}))
NURSING = HoldsDegree(("BSc", "Bachelor's Degree", "Bachelor"), "Nursing", is_only=True)
ONE_OF_TWO = HoldsDegree(("BSc", "Bachelor's Degree", "Bachelor"), None, is_only=False)
AT_RIVERSIDE = HasJob("Staff Nurse", "Riverside")


@pytest.mark.parametrize(
    ("settles", "label", "verdict"),
    [
        (IN_AUSTIN, "Do you live in Austin?", "yes"),
        (IN_AUSTIN, "Are you located in the US?", "yes"),
        (IN_AUSTIN, "Are you a resident of Texas?", "yes"),
        (IN_AUSTIN, "Do you live in Leeds?", "no"),
        (IN_AUSTIN, "Do you live in Dallas?", "unknown"),
        (IN_LEEDS, "Do you live in the UK?", "yes"),
        (IN_LEEDS, "Do you live in the US?", "no"),
        (IN_DUBAI, "Are you based in the UAE?", "yes"),
        (IN_AUSTIN, "Are you currently based in the San Francisco Bay Area?", "unknown"),
        (IN_AUSTIN, "Do you live in the Boston area?", "unknown"),
        (REMOTE, "Are you comfortable working on-site?", "no"),
        (REMOTE, "Are you open to working in a hybrid environment?", "no"),
        (REMOTE, "Would you be open to a remote role?", "yes"),
        (HYBRID, "Are you willing to work in the office?", "unknown"),
        (HYBRID, "Are you open to working remotely?", "no"),
        (STAYS, "Are you willing to relocate?", "no"),
        (STAYS, "Are you open to relocation for this role?", "no"),
        (STAYS, "Would you consider moving to Leeds?", "no"),
        (STAYS, "Are you willing to move to another state?", "no"),
        (MOVES, "Are you willing to relocate?", "yes"),
        (MOVES, "Are you willing to move to another city?", "yes"),
        (MOVES, "Would you consider moving to Dallas?", "yes"),
        (MOVES, "Are you willing to relocate to San Francisco, CA?", "yes"),
        (MOVES, "Would you consider moving to Leeds?", "unknown"),
        (MOVES, "Are you willing to relocate to London?", "unknown"),
        (MOVES, "Are you willing to relocate to Toronto, ON?", "unknown"),
        (MOVES, "Are you willing to move to another state?", "unknown"),
        (MOVES, "Are you willing to move to another country?", "unknown"),
        (TEN_YEARS, "Do you have more than 10 years of experience?", "unknown"),
        (TEN_YEARS, "Do you have more than 9 years of experience?", "yes"),
        (TEN_YEARS, "Do you have at least 5 years of professional experience?", "yes"),
        (TEN_YEARS, "Do you have ten years of experience?", "yes"),
        (TEN_YEARS, "Do you have 11+ years of work experience?", "no"),
        (ANYWHERE, "Can you work onsite?", "yes"),
        (MOVES, "Are you able to relocate?", "yes"),
        (NURSING, "Do you have a degree?", "yes"),
        (NURSING, "Do you have a BSc?", "yes"),
        (NURSING, "Do you have a degree in nursing?", "yes"),
        (NURSING, "Have you completed a bachelor's degree?", "yes"),
        (AT_RIVERSIDE, "Are you currently employed?", "yes"),
        (has_skill("Excel"), "Do you know Excel?", "yes"),
        (has_skill("Excel"), "Do you have any experience with Excel?", "yes"),
        (has_skill("Excel"), "Have you ever used Excel?", "yes"),
        (has_skill("Python"), "Do you have Python experience?", "yes"),
        (speaks("Spanish"), "Do you speak Spanish?", "yes"),
        (is_certified("PMP"), "Do you have a PMP certification?", "yes"),
        (is_certified("PMP certificate"), "Are you PMP certified?", "yes"),
    ],
)
def test_a_fact_settles_a_question_about_nothing_else(
    settles: Settles, label: str, verdict: Verdict
) -> None:
    assert settles.verdict(plain_words(label)) == verdict


@pytest.mark.parametrize(
    ("settles", "label"),
    [
        (IN_AUSTIN, "Do you hold a local driving permit?"),
        (IN_AUSTIN, "Do you live in Leeds or are you willing to move?"),
        (IN_AUSTIN, "Do you live in Leeds with a driving licence?"),
        (IN_AUSTIN, "Have you ever lived in Leeds?"),
        (IN_AUSTIN, "Do you live in shared housing?"),
        (IN_AUSTIN, "Do you live in a smoke free home?"),
        (IN_AUSTIN, "Do you live in the area?"),
        (REMOTE, "Do you have experience with Microsoft Office?"),
        (REMOTE, "Have you led remote teams?"),
        (REMOTE, "Are you comfortable working with remote teams?"),
        (REMOTE, "Are you able to work on site three days a week?"),
        (STAYS, "Have you moved data between databases?"),
        (STAYS, "Are you willing to move heavy boxes?"),
        (STAYS, "Are you open to moving to management?"),
        (STAYS, "Would you consider moving to a contract?"),
        (TEN_YEARS, "Do you have 5 years of experience with Kubernetes?"),
        (TEN_YEARS, "How many years of Python experience do you have?"),
        (TEN_YEARS, "Do you have 5 years of relevant experience?"),
        (TEN_YEARS, "Have you worked nights in the last 5 years?"),
        (has_skill("Amazon Web Services"), "Have you ever worked for Amazon?"),
        (has_skill("Amazon Web Services"), "Do you have experience with Amazon?"),
        (has_skill("Excel"), "Do you have experience with Excel and Word?"),
        (has_skill("Python"), "Do you have 4 years of Python experience?"),
        (has_skill("Python"), "Do you have professional Python experience?"),
        (has_skill("German"), "How familiar are you with Salesforce?"),
        (has_skill("Kubernetes"), "Where did you use Kubernetes?"),
        (speaks("Spanish"), "Do you speak fluent Spanish?"),
        (is_certified("PMP"), "Do you have a current PMP certification?"),
        (NURSING, "Do you have a master's degree?"),
        (NURSING, "Do you have a degree in physics?"),
        (AT_RIVERSIDE, "Do you currently work at Riverside?"),
        (AT_RIVERSIDE, "Have you been a shop manager?"),
    ],
)
def test_a_question_that_asks_for_more_is_not_settled(settles: Settles, label: str) -> None:
    assert settles.verdict(plain_words(label)) is None


@pytest.mark.parametrize(
    ("settles", "label", "answer"),
    [
        (IN_AUSTIN, "Where do you live?", "Austin, Texas, United States"),
        (IN_AUSTIN, "City", "Austin"),
        (IN_AUSTIN, "What is your current state?", "Texas"),
        (IN_AUSTIN, "Which country do you live in?", "United States"),
        (IN_LEEDS, "State", None),
        (IN_AUSTIN, "Where would you like to live?", None),
        (REMOTE, "Preferred work arrangement", "Remote"),
        (ANYWHERE, "Preferred work arrangement", None),
        (TEN_YEARS, "How many years of professional experience do you have?", "10"),
        (TEN_YEARS, "How many years of nursing experience do you have?", None),
        (NURSING, "What is the highest level of education you have completed?", "BSc"),
        (ONE_OF_TWO, "Highest level of education", None),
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
        (IN_AUSTIN, "Where are you based?", ["Austin", "Austin, TX", "USA"], ["Dallas, TX"]),
        (IN_LEEDS, "State", [], ["Leeds", ""]),
        (REMOTE, "Preferred work arrangement", ["Remote", "Fully remote"], ["Hybrid"]),
        (ANYWHERE, "Preferred work arrangement", [], ["Remote", "Hybrid"]),
        (
            TEN_YEARS,
            "Years of experience",
            ["10", "10+ years", "6-10 years", "5+", "More than 5 years", "10 or more"],
            ["More than 10 years", "3-5 years", "11+", "9 years", "Many"],
        ),
        (NURSING, "Highest level of education", ["Bachelor's Degree", "BSc"], ["Master"]),
        (ONE_OF_TWO, "Highest level of education", [], ["Bachelor's Degree"]),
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
