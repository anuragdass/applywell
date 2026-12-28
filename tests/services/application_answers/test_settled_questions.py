import pytest

from applywell.schemas.profile import Residence
from applywell.services.application_answers.known_facts import known_facts
from applywell.services.application_answers.settled_questions import (
    AcceptsWorkplaces,
    HasWorked,
    LivesIn,
    Settles,
    Verdict,
    WouldMove,
    verdict_on,
)
from tests.services.application_answers.asking import NOW, asked, fact


def living_in(city: str, region: str | None, country: str) -> LivesIn:
    home = fact(Residence(city=city, region=region, country=country))
    [_, lives] = known_facts([home], today=NOW.date(), max_bytes=1000)
    assert isinstance(lives.settles, LivesIn)
    return lives.settles


IN_AUSTIN = living_in("Austin", "Texas", "US")
IN_LEEDS = living_in("Leeds", None, "GB")
IN_DUBAI = living_in("Dubai", None, "AE")
REMOTE = AcceptsWorkplaces(frozenset({"remote"}))
HYBRID = AcceptsWorkplaces(frozenset({"hybrid"}))
STAYS = WouldMove(willing=False, country="US")
MOVES = WouldMove(willing=True, country="US")
TEN_YEARS = HasWorked(10)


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
    ],
)
def test_a_fact_settles_a_question_about_nothing_else(
    settles: Settles, label: str, verdict: Verdict
) -> None:
    assert verdict_on(asked(label), settles) == verdict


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
    ],
)
def test_a_question_that_asks_for_more_is_not_settled(settles: Settles, label: str) -> None:
    assert verdict_on(asked(label), settles) is None
