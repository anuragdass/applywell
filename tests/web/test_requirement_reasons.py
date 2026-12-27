import pytest

from applywell.schemas.job_fit import ComparedRequirement, JobFit, ReadRequirements, YearsAsked
from applywell.schemas.requirement_fit import AnsweredRequirement, Standing
from applywell.web.job_reasons import reasons_against, reasons_for
from applywell.web.reading_words import unread_sentence
from applywell.web.reason import Reason
from tests.services.requirement_fit.asking import Asks

ADD = "/profile/check/add"


def stands(
    asks: Asks, standing: Standing, *near: str, years_short: float | None = None
) -> ComparedRequirement:
    return ComparedRequirement(
        answered=AnsweredRequirement(
            requirement=asks.requirement(), standing=standing, years_short=years_short
        ),
        near=near,
    )


def fit(*compared: ComparedRequirement, partly_read: bool = False, **known: object) -> JobFit:
    return JobFit.model_validate(
        known | {"requirements": ReadRequirements(compared=compared, partly_read=partly_read)}
    )


SKILL = Asks("skill", ("Kubernetes",))
MASTERS = Asks("education", ("Master's degree",))

MET = [
    ((stands(SKILL, "met"),), "Your profile shows the one thing it requires"),
    ((stands(SKILL, "met"),) * 3, "Your profile shows all 3 things it requires"),
    (
        (stands(SKILL, "met"), stands(MASTERS, "short"), stands(SKILL, "unclear")),
        "Your profile shows 1 of the 3 things it requires",
    ),
]


@pytest.mark.parametrize(("compared", "words"), MET)
def test_what_is_met_is_counted(compared: tuple[ComparedRequirement, ...], words: str) -> None:
    assert reasons_for(fit(*compared)) == (Reason(words=words),)


def test_what_is_only_wished_for_or_not_met_is_no_reason_for_a_job() -> None:
    wished = stands(Asks("skill", ("Kubernetes",), strength="nice"), "met")

    assert reasons_for(fit(wished, stands(SKILL, "not_found"))) == ()
    assert reasons_against(fit(wished)) == ()


OPEN = [
    (stands(SKILL, "not_found"), "Requires Kubernetes, which is not in your profile"),
    (
        stands(SKILL, "unclear", "K8s"),
        "Requires Kubernetes. Check it against “K8s” in your profile",
    ),
    (
        stands(SKILL, "unclear", "K8s", "Cloud"),
        "Requires Kubernetes. Check it against “K8s” and “Cloud” in your profile",
    ),
    (
        stands(SKILL, "unclear"),
        "Requires Kubernetes. Check this one yourself",
    ),
    (
        stands(Asks("skill", ("Kubernetes",), strength="nice"), "not_found"),
        "Would like Kubernetes, which is not in your profile",
    ),
    (
        stands(Asks("skill", ("Kubernetes",), strength="unclear"), "not_found"),
        "Mentions Kubernetes, which is not in your profile",
    ),
    (
        stands(Asks("skill", ("Go", "Rust", "Zig")), "not_found"),
        "Requires Go, Rust or Zig, which is not in your profile",
    ),
    (
        stands(Asks("skill", ("Go", "Rust"), others=True), "not_found"),
        "Requires Go, Rust or something similar, which is not in your profile",
    ),
    (
        stands(MASTERS, "short", "BSc"),
        "Requires Master's degree, and the education in your profile is below that",
    ),
    (
        stands(Asks("experience", ("nursing",), 5), "short", years_short=1.5),
        "Requires 5 years of nursing, and the jobs in your profile add up to at most "
        "3 years and 6 months",
    ),
    (
        stands(Asks("experience", (None,), 5), "short", years_short=2),
        "Requires 5 years of experience, and the jobs in your profile add up to at most 3 years",
    ),
    (
        stands(Asks("education", ("Bachelor's",), 5), "short", years_short=5),
        "Requires Bachelor's with 5 years of experience, and the jobs in your profile add up to "
        "at most 0 months",
    ),
    (
        stands(Asks("eligibility", ("authorized to work in the US",)), "short"),
        "Requires “authorized to work in the US”, which does not fit what you answered about "
        "working there",
    ),
    (
        stands(Asks("other", ("weekend shifts",)), "unclear"),
        "Requires “weekend shifts”. Check this one yourself",
    ),
]


@pytest.mark.parametrize(("compared", "words"), OPEN)
def test_what_is_open_is_said_without_claiming_a_lack(
    compared: ComparedRequirement, words: str
) -> None:
    [reason] = reasons_against(fit(compared))

    assert reason.words == words
    assert reason.quote == compared.answered.requirement.evidence


def test_what_weighs_most_comes_first() -> None:
    wished = stands(Asks("skill", ("Wished",), strength="nice"), "short")
    missing, unclear = stands(SKILL, "not_found"), stands(Asks("other", ("Travel",)), "unclear")

    reasons = reasons_against(fit(wished, unclear, missing, stands(MASTERS, "short")))

    assert [reason.words.split(",")[0].split(".")[0] for reason in reasons] == [
        "Requires Master's degree",
        "Requires Kubernetes",
        "Requires “Travel”",
        "Would like Wished",
    ]


LINKS = [
    (SKILL, "Add Kubernetes if you have it", f"{ADD}/skill?name=Kubernetes"),
    (
        Asks("skill", ("C++ & Qt",)),
        "Add C++ & Qt if you have it",
        f"{ADD}/skill?name=C%2B%2B+%26+Qt",
    ),
    (Asks("certificate", ("CPA",)), "Add CPA if you have it", f"{ADD}/certification?name=CPA"),
    (Asks("language", ("Hindi",)), "Add Hindi if you have it", f"{ADD}/language?name=Hindi"),
    (Asks("skill", ("Go", "Rust")), "Add the one you have", f"{ADD}/skill"),
]


@pytest.mark.parametrize(("asks", "words", "path"), LINKS)
def test_what_is_missing_leads_to_where_it_is_added(asks: Asks, words: str, path: str) -> None:
    [reason] = reasons_against(fit(stands(asks, "not_found")))

    assert reason.link is not None
    assert (reason.link.words, reason.link.path) == (words, path)


@pytest.mark.parametrize(
    "compared", [stands(SKILL, "unclear"), stands(MASTERS, "not_found"), stands(MASTERS, "short")]
)
def test_nothing_else_offers_to_add_it(compared: ComparedRequirement) -> None:
    [reason] = reasons_against(fit(compared))

    assert reason.link is None


def test_hidden_characters_of_a_posting_are_neither_shown_nor_filled_in() -> None:
    [reason] = reasons_against(fit(stands(Asks("skill", ("Ku\u200bber\u202enetes",)), "not_found")))

    assert reason.words == "Requires Kubernetes, which is not in your profile"
    assert reason.link is not None
    assert reason.link.path == f"{ADD}/skill?name=Kubernetes"


def test_a_posting_that_was_partly_read_says_so_last() -> None:
    reasons = reasons_against(fit(stands(SKILL, "not_found"), partly_read=True))

    assert reasons[-1].words.startswith("Not everything it asks for could be read")


def test_years_in_all_are_said_once() -> None:
    years = YearsAsked(
        minimum_years=5,
        evidence="5 years",
        comparison="short",
        months_worked=36,
        worked_exactly=True,
    )
    in_all = stands(Asks("experience", (None,), 5), "short", years_short=2)
    in_a_field = stands(Asks("experience", ("nursing",), 2), "not_found")

    said = [reason.words for reason in reasons_against(fit(in_all, in_a_field, years=years))]
    read = [reason.words for reason in reasons_against(fit(in_all, years_unclear=True))]
    unread = [reason.words for reason in reasons_against(fit(in_a_field, years_unclear=True))]

    assert len(said) == 2
    assert said[0].endswith("add up to 3 years")
    assert said[1].startswith("Requires 2 years of nursing")
    assert read == [
        "Requires 5 years of experience, and the jobs in your profile add up to at most 3 years"
    ]
    assert unread[0] == "It is not clear how much experience the job asks for"


UNREAD = [
    ((0, 25), None),
    ((0, 0), None),
    ((1, 1), "This job has not been read in full, so only its title"),
    ((25, 25), "The jobs on this page have not been read in full, so only their title"),
    ((1, 25), "1 of the jobs on this page has not been read in full, so only its title"),
    ((7, 25), "7 of the jobs on this page have not been read in full, so only their title"),
]


@pytest.mark.parametrize(("counts", "start"), UNREAD)
def test_the_page_says_how_many_jobs_are_unread(counts: tuple[int, int], start: str | None) -> None:
    words = unread_sentence(unread=counts[0], shown=counts[1], paused=False, reads=True)

    if start is None:
        assert words is None
    else:
        assert words is not None
        assert words.startswith(start)
        assert words.endswith("The best fits are read first, a few at a time.")


@pytest.mark.parametrize(
    ("paused", "reads", "end"),
    [
        (True, True, "None are read while Applywell is paused."),
        (True, False, "Reading jobs in full needs an AI, and none is set up for it."),
        (False, False, "Reading jobs in full needs an AI, and none is set up for it."),
    ],
)
def test_the_page_says_why_nothing_more_is_read(paused: bool, reads: bool, end: str) -> None:
    words = unread_sentence(unread=2, shown=3, paused=paused, reads=reads)

    assert words is not None
    assert words.endswith(end)
