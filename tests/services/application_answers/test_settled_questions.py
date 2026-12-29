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
IN_LONDON_ONTARIO = living_in("London", "Ontario", "CA")
IN_PARIS_TEXAS = living_in("Paris", "Texas", "US")
REMOTE = AcceptsWorkplaces(frozenset({"remote"}), job_is_in_reach=True)
HYBRID = AcceptsWorkplaces(frozenset({"hybrid"}), job_is_in_reach=True)
STAYS = WouldMove(willing=False, home=IN_AUSTIN, job_country="US")
STAYS_FOR_BERLIN = WouldMove(willing=False, home=IN_AUSTIN, job_country="DE")
MOVES = WouldMove(willing=True, home=IN_AUSTIN, job_country="US")
MOVES_FOR_BERLIN = WouldMove(willing=True, home=IN_AUSTIN, job_country="DE")
MOVES_FOR_ANYWHERE = WouldMove(willing=True, home=IN_AUSTIN, job_country=None)
TEN_YEARS = HasWorked(10)
ANYWHERE = AcceptsWorkplaces(frozenset({"remote", "hybrid", "onsite"}), job_is_in_reach=True)
OUT_OF_REACH = AcceptsWorkplaces(frozenset({"remote", "hybrid", "onsite"}), job_is_in_reach=False)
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
        (OUT_OF_REACH, "Are you able to work in our office?", "unknown"),
        (OUT_OF_REACH, "Can you work on-site?", "unknown"),
        (OUT_OF_REACH, "Would you be open to a hybrid role?", "unknown"),
        (OUT_OF_REACH, "Would you be open to a remote role?", "yes"),
        (IN_LONDON_ONTARIO, "Are you based in London?", "unknown"),
        (IN_LONDON_ONTARIO, "Do you live in Canada?", "yes"),
        (IN_PARIS_TEXAS, "Do you live in Paris?", "unknown"),
        (STAYS, "Are you willing to relocate?", "unknown"),
        (STAYS_FOR_BERLIN, "Are you willing to relocate?", "no"),
        (STAYS_FOR_BERLIN, "Are you open to relocation for this role?", "no"),
        (STAYS, "Are you willing to relocate to Austin, TX?", "unknown"),
        (STAYS, "Are you willing to relocate to Austin?", "unknown"),
        (STAYS, "Are you willing to relocate to Texas?", "unknown"),
        (STAYS, "Are you willing to relocate to the United States?", "unknown"),
        (STAYS, "Are you willing to relocate to Round Rock?", "unknown"),
        (STAYS, "Would you consider moving to Leeds?", "no"),
        (STAYS, "Are you willing to move to another state?", "no"),
        (MOVES, "Are you willing to relocate?", "yes"),
        (MOVES, "Are you willing to relocate to Austin?", "unknown"),
        (MOVES_FOR_BERLIN, "Are you willing to relocate for this position?", "unknown"),
        (MOVES_FOR_BERLIN, "Are you willing to move to another city?", "unknown"),
        (MOVES_FOR_BERLIN, "Would you consider moving to Dallas?", "yes"),
        (MOVES_FOR_ANYWHERE, "Are you willing to relocate?", "unknown"),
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
        (TEN_YEARS, "Do you have at least 5 years of experience?", "yes"),
        (TEN_YEARS, "Do you have ten years of experience?", "yes"),
        (TEN_YEARS, "Do you have 11+ years of work experience?", "unknown"),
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
        (REMOTE, "Preferred work location", None),
        (ANYWHERE, "Preferred work arrangement", None),
        (TEN_YEARS, "How many years of work experience do you have?", "10"),
        (TEN_YEARS, "How many years of full-time work experience do you have?", None),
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
        (IN_LONDON_ONTARIO, "Where are you based?", ["London, Ontario"], ["London"]),
        (IN_LONDON_ONTARIO, "City", ["London"], ["Toronto"]),
        (REMOTE, "Preferred work arrangement", ["Remote", "Fully remote"], ["Hybrid"]),
        (ANYWHERE, "Preferred work arrangement", [], ["Remote", "Hybrid"]),
        (
            TEN_YEARS,
            "Years of experience",
            ["10", "10+ years", "6-11 years", "5+", "More than 5 years", "10 or more"],
            ["More than 10 years", "6-10 years", "3-5 years", "11+", "9 years", "Many"],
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


@pytest.mark.parametrize(
    ("home", "location", "expected"),
    [
        (IN_AUSTIN, "Austin, TX", True),
        (IN_AUSTIN, "Austin, Texas, USA", True),
        (IN_LEEDS, "Leeds, United Kingdom", True),
        (IN_AUSTIN, "Austin", False),
        (IN_AUSTIN, "Austin, MN", False),
        (IN_AUSTIN, "Texas", False),
        (IN_AUSTIN, "Austin, TX or Berlin", False),
        (IN_LEEDS, "Leeds", False),
    ],
)
def test_a_job_is_at_home_only_when_the_place_can_be_no_other(
    home: LivesIn, location: str, *, expected: bool
) -> None:
    assert home.is_certainly_at(location) is expected
