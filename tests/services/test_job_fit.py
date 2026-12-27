from collections.abc import Sequence
from uuid import UUID, uuid4

import pytest

from applywell.schemas.skills import CountedSkill
from applywell.schemas.time_worked import TimeWorked, UncountedJob, UncountedReason
from applywell.services.job_fit import fit_rule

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


def worked(months: int, *, uncounted: bool = False) -> TimeWorked:
    left = UncountedJob(fact_id=uuid4(), reason=UncountedReason.NO_END_DATE)
    return TimeWorked(
        fewest_months=0,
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
    ("time", "own", "at_most"),
    [
        (worked(24), 2, 3),
        (worked(18), 1.5, 2.5),
        (worked(24, uncounted=True), None, None),
        (NO_JOBS, None, None),
    ],
)
def test_years_are_held_against_a_person_only_when_their_time_is_known(
    time: TimeWorked, own: float | None, at_most: float | None
) -> None:
    rule = fit_rule((), (), (), open_postings=0, worked=time)

    assert (rule.own_years, rule.asked_years_at_most) == (own, at_most)
