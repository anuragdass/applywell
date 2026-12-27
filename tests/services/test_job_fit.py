from collections.abc import Sequence
from uuid import UUID, uuid4

import pytest

from applywell.schemas.job_fit import JobFit, PostingSignals
from applywell.schemas.skills import CountedSkill
from applywell.schemas.time_worked import TimeWorked, UncountedJob, UncountedReason
from applywell.services.job_fit import fit_of, fit_rule

NO_JOBS = TimeWorked(fewest_months=0, most_months=0, counted=frozenset(), uncounted=frozenset())


def skill(*fact_ids: UUID, open_count: int | None = 5) -> CountedSkill:
    return CountedSkill(fact_ids=fact_ids, open_count=open_count)


def counting(skills: Sequence[CountedSkill], confirmed: set[UUID] | None = None) -> dict[int, int]:
    held = {fact_id for item in skills for fact_id in item.fact_ids}
    rule = fit_rule(
        (),
        skills,
        held if confirmed is None else confirmed,
        open_postings=1000,
        worked=NO_JOBS,
    )
    return rule.written_skill_of_position


def worked(months: int, *, fewest: int = 0, uncounted: bool = False) -> TimeWorked:
    left = UncountedJob(fact_id=uuid4(), reason=UncountedReason.NO_END_DATE)
    return TimeWorked(
        fewest_months=fewest,
        most_months=months,
        counted=frozenset({uuid4()}),
        uncounted=frozenset({left} if uncounted else ()),
    )


@pytest.mark.parametrize(
    ("open_count", "counts"), [(0, True), (99, True), (100, False), (900, False), (None, False)]
)
def test_only_a_skill_that_few_open_postings_name_counts(
    open_count: int | None, counts: bool
) -> None:
    assert counting([skill(uuid4(), open_count=open_count)]) == ({0: 0} if counts else {})


def test_one_written_skill_under_several_searches_counts_as_one() -> None:
    cloud = uuid4()

    assert counting([skill(cloud), skill(cloud)]) == {0: 0, 1: 0}


def test_a_search_that_several_written_skills_share_counts_once() -> None:
    once, again = uuid4(), uuid4()

    assert counting([skill(once, again)]) == {0: 0}


def test_details_in_brackets_never_make_two_skills_of_what_is_written_plainly() -> None:
    plain, bracketed = sorted((uuid4(), uuid4()), reverse=True)
    shared = skill(plain, bracketed)

    assert counting([skill(bracketed), shared]) == {0: 0, 1: 1}
    assert counting([skill(bracketed), skill(bracketed, plain)]) == {0: 0, 1: 1}


def test_a_skill_that_is_no_longer_confirmed_does_not_count() -> None:
    kept, removed = uuid4(), uuid4()

    assert counting([skill(removed), skill(kept, removed)], {kept}) == {1: 0}


@pytest.mark.parametrize(
    ("time", "at_most"),
    [
        (worked(24), 3),
        (worked(18), 2.5),
        (worked(24, uncounted=True), None),
        (NO_JOBS, None),
    ],
)
def test_years_are_held_against_a_person_only_when_their_time_is_known(
    time: TimeWorked, at_most: float | None
) -> None:
    rule = fit_rule((), (), (), open_postings=0, worked=time)

    assert rule.asked_years_at_most == at_most


def asking(years: float | None, *positions: int) -> PostingSignals:
    return PostingSignals(
        posting_id=uuid4(),
        role_position=None,
        skill_positions=positions,
        experience_state="none_stated" if years is None else "decided",
        minimum_years=years,
        evidence=None if years is None else "Years asked.",
    )


@pytest.mark.parametrize(
    ("years", "time", "comparison", "months", "exactly"),
    [
        (2, worked(24, fewest=24), "met", 24, True),
        (2, worked(30, fewest=24), "met", 24, False),
        (2, worked(24, fewest=24, uncounted=True), "met", 24, False),
        (2, worked(24, fewest=23), "unknown", 24, False),
        (2, worked(23, fewest=20), "short", 23, False),
        (2, worked(23, fewest=23), "short", 23, True),
        (2, worked(23, fewest=23, uncounted=True), "unknown", 23, False),
        (2, NO_JOBS, "unknown", 0, True),
        (0, NO_JOBS, "met", 0, True),
    ],
)
def test_years_are_met_or_short_only_where_the_dates_prove_it(
    years: float, time: TimeWorked, comparison: str, months: int, exactly: bool
) -> None:
    found = fit_of(asking(years), (), (), {}, time).years

    assert found
    assert (found.comparison, found.months_worked, found.worked_exactly) == (
        comparison,
        months,
        exactly,
    )


def test_a_job_that_states_no_years_is_compared_with_none() -> None:
    assert fit_of(asking(None), (), (), {}, worked(24)) == JobFit()


def test_the_skills_few_postings_name_come_first_and_each_is_named_once() -> None:
    cloud, plain, common = uuid4(), uuid4(), uuid4()
    skills = [
        skill(common, open_count=900),
        skill(cloud, open_count=40),
        skill(cloud, plain, open_count=7),
        skill(cloud, open_count=8),
        skill(uuid4(), open_count=1),
    ]
    names = {cloud: "AWS (EC2, S3)", plain: "EC2", common: "Excel"}

    fit = fit_of(asking(None, 0, 1, 2, 3, 4), (), skills, names, NO_JOBS)

    assert fit.skills == ("EC2", "AWS (EC2, S3)", "Excel")
