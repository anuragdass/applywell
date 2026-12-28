import pytest

from applywell.schemas.profile import Market, WorkEligibility
from applywell.services.application_answers import JobAsked
from applywell.services.application_answers.work_permission import find_permission
from tests.services.application_answers.asking import applicant, asked, fact

COMPANY = "Example Orchard"
CITIZEN = WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False)
SPONSORED = WorkEligibility.for_market("us", authorized=True, needs_sponsorship=True)
FROM_ABROAD = WorkEligibility.for_market("us", authorized=False, needs_sponsorship=True)


def answer(
    label: str,
    *stated: WorkEligibility,
    market: Market | None = "us",
    company: str | None = COMPANY,
    description: str = "",
) -> bool | None:
    person = applicant(*map(fact, stated))
    question = asked(label, "yes_no").model_copy(update={"description": description})
    found = find_permission(question, JobAsked(company, market), person.single_facts)
    return None if found is None else found.answer


MAY_WORK = [
    "Are you authorized to work in the United States?",
    "Are you legally authorised to work in the U.S.?",
    "Are you currently legally authorized to work in the US? *",
    "Are you authorized to work lawfully in the USA?",
    "Are you legally eligible to work in the country where this role is located?",
    "Are you legally authorized to work in the country in which you are applying for a position?",
    "Are you authorized to work in the country for which you applied?",
    "Are you authorized to work in the stated location of this role?",
    "Do you have the legal right to work in the country where you are applying to work?",
    "Are you currently legally authorized to work in the country in which this job is based?",
]
NEEDS_SPONSOR = [
    "Will you now or in the future require sponsorship?",
    "Will you now, or in the future, require sponsorship to legally work in the U.S.?",
    "Will you now (or in the future) require visa sponsorship in order to work in the US?",
    "Do you now or will you in the future need sponsorship for employment visa status in the "
    "country in which you are applying?",
    "Do you now, or will you in the future, require immigration sponsorship for work "
    "authorization to work in this location?",
    "Will you now or will you in the future require employment visa sponsorship to work in the "
    "country in which the job you're applying for is located?",
    "Will you require sponsorship for employment visa status now or in the future?",
    "Do you now or will you in the future require immigration sponsorship to work at Example "
    "Orchard?",
]


@pytest.mark.parametrize("label", MAY_WORK)
def test_a_question_about_permission_gets_what_the_person_stated(label: str) -> None:
    assert answer(label, CITIZEN) is True
    assert answer(label, SPONSORED) is True
    assert answer(label, FROM_ABROAD) is False
    assert answer(label) is None


@pytest.mark.parametrize("label", NEEDS_SPONSOR)
def test_a_question_about_sponsorship_gets_what_the_person_stated(label: str) -> None:
    assert answer(label, CITIZEN) is False
    assert answer(label, SPONSORED) is True
    assert answer(label) is None


@pytest.mark.parametrize(
    "label", ["Do you require visa sponsorship?", "Will you in the future require sponsorship?"]
)
def test_now_or_later_settles_a_question_about_one_of_them_only_with_a_no(label: str) -> None:
    assert answer(label, CITIZEN) is False
    assert answer(label, SPONSORED) is None


@pytest.mark.parametrize(
    "label",
    [
        "Are you legally authorized to work for Example Orchard in the United States?",
        "Are you authorized to work lawfully in the United States for Example Orchard?",
        "Are you legally authorized to work in the United States for our Company?",
    ],
)
def test_a_visa_of_another_employer_does_not_settle_work_for_this_one(label: str) -> None:
    assert answer(label, CITIZEN) is True
    assert answer(label, FROM_ABROAD) is False
    assert answer(label, SPONSORED) is None


@pytest.mark.parametrize(
    "label",
    [
        "Are you legally entitled to work in Canada?",
        "Do you now or in the future require sponsorship for employment visa status in Spain?",
        "Are you legally authorized to work in the country you reside?",
        "Are you authorized to work in the United States without restriction?",
        "Are you authorized to work in the United States for any employer?",
        "Are you authorized to work in the United States for Another Farm?",
        "Are you not authorized to work in the United States?",
        "Do you have the unrestricted right to work in the country where this role is located?",
        "Will you now or in the future require a work permit in order to work in the US?",
        "Will you now or in the future not require sponsorship?",
        "Will you now or in the future require sponsorship for a visa for your family?",
        "Are you a US citizen?",
        "Are you legally authorized to work in the United States (i.e., without visa sponsorship)?",
        "Are you authorized to work in the US (i.e. you are a US citizen or green card holder)?",
        "Are you authorized to work in the US (e.g. as a citizen)?",
        "Will you now or in the future require sponsorship (i.e. H-1B visa, etc.) to work in the "
        "US?",
        "Are you authorized to work in the United States or Canada?",
        "Are you authorized to work in the United States? Do you need sponsorship?",
        "",
    ],
)
def test_a_wording_that_is_not_fully_known_is_left_to_the_person(label: str) -> None:
    assert answer(label, CITIZEN) is None


@pytest.mark.parametrize(
    "description",
    [
        "Answer Yes only if you do not need sponsorship now or in the future.",
        "Citizens and green card holders only.",
        "Required",
    ],
)
@pytest.mark.parametrize("label", [MAY_WORK[0], NEEDS_SPONSOR[0]])
def test_a_question_with_a_description_is_left_to_the_person(label: str, description: str) -> None:
    assert answer(label, CITIZEN) is not None
    assert answer(label, CITIZEN, description=description) is None
    assert answer(label, SPONSORED, description=description) is None


def test_a_named_country_comes_before_the_country_of_the_job() -> None:
    india = WorkEligibility.for_market("india", authorized=False, needs_sponsorship=True)

    assert answer("Are you authorized to work in India?", CITIZEN, india) is False
    assert answer("Are you authorized to work in the US?", CITIZEN, india, market="india") is True
    assert answer("Are you authorized to work?", CITIZEN, india, market="india") is False


def test_without_a_certain_country_the_question_stays_open() -> None:
    assert answer("Are you authorized to work in this country?", CITIZEN, market=None) is None
    assert answer("Are you authorized to work in the US?", CITIZEN, market=None) is True


def test_an_unknown_company_does_not_match_any_name() -> None:
    label = "Do you require sponsorship to work for Example Orchard?"

    assert answer(label, CITIZEN, company=None) is None
    assert answer(label, CITIZEN, company="(.*)") is None


def test_the_answer_names_the_fact_it_rests_on() -> None:
    stated = fact(CITIZEN)

    question = asked(MAY_WORK[0], "yes_no")
    found = find_permission(question, JobAsked(None, "us"), applicant(stated).single_facts)

    assert found is not None
    assert found.fact_id == stated.id
