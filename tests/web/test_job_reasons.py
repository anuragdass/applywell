import pytest

from applywell.schemas.job_fit import JobFit, YearsAsked, YearsComparison
from applywell.schemas.job_traits import LevelMismatch, PreferenceMismatch, WorkplaceMismatch
from applywell.web.job_reasons import reasons_against, reasons_for
from applywell.web.reason import Reason

QUOTE = "We look for years of experience"


def asking(
    years: float, comparison: YearsComparison, months: int = 0, *, exactly: bool = True
) -> JobFit:
    return JobFit(
        years=YearsAsked(
            minimum_years=years,
            evidence=QUOTE,
            comparison=comparison,
            months_worked=months,
            worked_exactly=exactly,
        )
    )


def test_nothing_known_gives_no_reason() -> None:
    assert (reasons_for(JobFit()), reasons_against(JobFit())) == ((), ())


def test_the_title_comes_before_the_skills_and_the_years() -> None:
    fit = asking(1, "met", 13).model_copy(update={"role": "Nurse", "skills": ("Triage",)})

    assert [reason.words for reason in reasons_for(fit)] == [
        "The title fits a role you prefer: Nurse",
        "Names 1 of your skills: Triage",
        "Asks for 1 year of experience, and the jobs in your profile add up to 1 year and 1 month",
    ]
    assert reasons_against(fit) == ()


@pytest.mark.parametrize(
    ("count", "words"),
    [
        (2, "Names 2 of your skills: S0 and S1"),
        (3, "Names 3 of your skills: S0, S1 and S2"),
        (10, "Names 10 of your skills: S0, S1, S2, S3, S4, S5, S6, S7, S8 and S9"),
        (12, "Names 12 of your skills: S0, S1, S2, S3, S4, S5, S6, S7, S8, S9 and 2 more"),
    ],
)
def test_many_skills_are_counted_and_the_first_are_named(count: int, words: str) -> None:
    fit = JobFit(skills=tuple(f"S{number}" for number in range(count)))

    assert reasons_for(fit) == (Reason(words=words),)


@pytest.mark.parametrize(
    ("fit", "words"),
    [
        (
            asking(6, "met", 76, exactly=False),
            "Asks for 6 years of experience, and the jobs in your profile add up to at least "
            "6 years and 4 months",
        ),
        (asking(0, "met", 0), "Takes people without experience"),
    ],
)
def test_years_that_are_met_speak_for_the_job_with_the_words_of_the_post(
    fit: JobFit, words: str
) -> None:
    assert reasons_for(fit) == (Reason(words=words, quote=QUOTE),)
    assert reasons_against(fit) == ()


@pytest.mark.parametrize(
    ("fit", "words"),
    [
        (
            asking(2.5, "short", 24),
            "Asks for 2 years and 6 months of experience, and the jobs in your profile add up to "
            "2 years",
        ),
        (
            asking(0.5, "short", 1, exactly=False),
            "Asks for 6 months of experience, and the jobs in your profile add up to at most "
            "1 month",
        ),
        (
            asking(5, "unknown"),
            "Asks for 5 years of experience, and your profile does not show whether you have that",
        ),
    ],
)
def test_years_that_are_not_met_speak_against_it_with_the_words_of_the_post(
    fit: JobFit, words: str
) -> None:
    assert reasons_against(fit) == (Reason(words=words, quote=QUOTE),)
    assert reasons_for(fit) == ()


def test_unclear_years_are_said_to_be_unclear() -> None:
    [reason] = reasons_against(JobFit(years_unclear=True))

    assert reason.words == "It is not clear how much experience the job asks for"


def test_what_goes_against_a_preference_comes_first_and_names_both_sides() -> None:
    mismatch = PreferenceMismatch(
        level=LevelMismatch(stated=("senior", "lead"), accepted=("entry", "mid")),
        workplace=WorkplaceMismatch(stated=("hybrid", "onsite"), accepted=("remote",)),
        in_another_city=True,
    )

    reasons = reasons_against(JobFit(years_unclear=True, mismatch=mismatch))

    assert [reason.words for reason in reasons] == [
        "By its title the level is Senior or Lead, and you look for Entry level or Mid level",
        "The work is hybrid or on site, and you chose Remote",
        "It is not in or near a city you named",
        "It is not clear how much experience the job asks for",
    ]
