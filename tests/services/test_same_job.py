from array import array
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from applywell.services.same_job import (
    FEWEST_SHINGLES,
    Founder,
    Member,
    group_same_jobs,
    likeness,
    text_sketch,
    title_key,
)


def text(subject: str, words: int = 200, changed: range = range(0)) -> str:
    return " ".join(
        f"new{number}" if number in changed else f"{subject}{number}" for number in range(words)
    )


ORCHARD = text("orchard")


def posting(key: str, description: str = ORCHARD, *, stored: UUID | None = None) -> Member:
    return Member(
        key=key,
        title="Gardener",
        minimum_years=None,
        stored=stored,
        age=key,
        listed=True,
        changed=False,
        description=lambda: text_sketch(description),
    )


def grouped(*members: Member, founders: dict[UUID, Founder] | None = None) -> dict[str, UUID]:
    written: dict[str, UUID] = {}
    for ids in group_same_jobs(members, founders or {}):
        written.update(ids)
    held = {it.key: it.stored for it in members if it.stored is not None}
    return {**held, **written}


def together(ids: dict[str, UUID]) -> set[frozenset[str]]:
    jobs: dict[UUID, set[str]] = {}
    for key, job_id in ids.items():
        jobs.setdefault(job_id, set()).add(key)
    return {frozenset(keys) for keys in jobs.values()}


def apart(*keys: str) -> set[frozenset[str]]:
    return {frozenset(key) for key in keys}


def test_one_job_in_ten_places_is_one() -> None:
    places = [posting(str(number), f"{ORCHARD} Based in town{number}.") for number in range(10)]

    assert len(set(grouped(*places).values())) == 1


def test_one_title_for_two_teams_is_two_jobs() -> None:
    first = replace(posting("a", text("payments")), title="Product Manager")
    second = replace(posting("b", text("search")), title="Product Manager")

    assert together(grouped(first, second)) == apart("a", "b")


def test_the_same_text_under_two_titles_is_two_jobs() -> None:
    ids = grouped(
        replace(posting("a"), title="Engineer II"), replace(posting("b"), title="Engineer III")
    )

    assert together(ids) == apart("a", "b")


@pytest.mark.parametrize("title", ["gardener", "  GARDENER ", "Gardener\u00a0"])
def test_a_title_is_compared_without_case_and_spacing(title: str) -> None:
    assert together(grouped(posting("a"), replace(posting("b"), title=title))) == {frozenset("ab")}
    assert title_key("Head   Gardener") == title_key("head gardener")


@pytest.mark.parametrize(
    ("years", "jobs"),
    [
        ((3.0, 5.0), apart("a", "b")),
        ((3.0, 3.0), {frozenset("ab")}),
        ((3.0, None), {frozenset("ab")}),
        ((None, None), {frozenset("ab")}),
    ],
)
def test_two_stated_minimums_that_differ_make_two_jobs(
    years: tuple[float | None, float | None], jobs: set[frozenset[str]]
) -> None:
    first, second = years

    assert (
        together(
            grouped(
                replace(posting("a"), minimum_years=first),
                replace(posting("b"), minimum_years=second),
            )
        )
        == jobs
    )


def test_a_posting_that_states_no_years_joins_only_one_of_two_that_differ() -> None:
    ids = grouped(
        posting("a"),
        replace(posting("b"), minimum_years=3),
        replace(posting("c"), minimum_years=5),
    )

    assert together(ids) == {frozenset("ab"), frozenset("c")}


def test_likeness_is_to_the_posting_a_group_stands_around_never_through_a_chain() -> None:
    near = posting("b", text("orchard", changed=range(0, 15)))
    far = posting("c", text("orchard", changed=range(0, 30)))

    assert together(grouped(posting("a"), near, far)) == {frozenset("ab"), frozenset("c")}


@pytest.mark.parametrize(
    ("words", "one"), [(FEWEST_SHINGLES + 3, False), (FEWEST_SHINGLES + 4, True)]
)
def test_equal_text_too_short_to_prove_much_is_not_one_job(words: int, one: bool) -> None:
    ids = grouped(posting("a", text("short", words)), posting("b", text("short", words)))

    assert (len(set(ids.values())) == 1) is one


@pytest.mark.parametrize("description", ["", "Apply now."])
def test_empty_descriptions_are_never_one_job(description: str) -> None:
    ids = grouped(posting("a", description), posting("b", description))

    assert together(ids) == apart("a", "b")


@pytest.mark.parametrize(
    "alphabet",
    [(0x4E00, 0x9FA0), (0x3041, 0x3096), (0x0E01, 0x0E2E), (0xAC00, 0xD7A0), (0x0430, 0x044F)],
    ids=["han", "kana", "thai", "hangul", "cyrillic"],
)
def test_text_in_any_script_is_compared(alphabet: tuple[int, int]) -> None:
    low, high = alphabet

    def prose(seed: int) -> str:
        characters = (
            chr(low + (seed * place * place + place) % (high - low)) for place in range(600)
        )
        written = "".join(characters)
        if low in {0xAC00, 0x0430}:
            return " ".join(written[start : start + 3] for start in range(0, 600, 3))
        return written

    ids = grouped(posting("a", prose(7)), posting("b", prose(7)), posting("c", prose(11)))

    assert together(ids) == {frozenset("ab"), frozenset("c")}


def test_likeness_of_long_texts_is_close_to_the_share_they_have_in_common() -> None:
    def sketched(description: str) -> frozenset[int]:
        return frozenset(array("I", text_sketch(description)))

    shared = likeness(
        sketched(text("long", 4000)), sketched(text("long", 4000, changed=range(0, 400)))
    )

    assert shared == pytest.approx(0.82, abs=0.05)


def test_a_hostile_length_is_read_only_so_far() -> None:
    assert text_sketch(text("long", 20_000)) == text_sketch(text("long", 40_000))


def stored_group(
    *members: Member, founder: Member | None = None
) -> tuple[UUID, dict[UUID, Founder]]:
    first = founder or members[0]
    assert first.stored is not None
    size = len({it.key for it in (first, *members)})
    return first.stored, {first.stored: Founder(first, size)}


def test_a_rewritten_first_posting_leaves_without_taking_the_group_with_it() -> None:
    job_id = uuid4()
    rewritten = replace(posting("a", text("tractors"), stored=job_id), age="1", changed=True)
    others = [posting(key, stored=job_id) for key in ("2", "3")]
    _, founders = stored_group(rewritten, *others)

    ids = grouped(rewritten, *others, founders=founders)

    assert (ids["2"], ids["3"]) == (job_id, job_id)
    assert ids["a"] != job_id


def test_of_two_the_unchanged_one_keeps_the_id_when_the_first_is_rewritten() -> None:
    job_id = uuid4()
    rewritten = replace(posting("a", text("tractors"), stored=job_id), age="1", changed=True)
    other = posting("2", stored=job_id)
    _, founders = stored_group(rewritten, other)

    ids = grouped(rewritten, other, founders=founders)

    assert ids["2"] == job_id != ids["a"]


def test_a_rewritten_posting_leaves_the_copies_that_closed() -> None:
    job_id = uuid4()
    closed = replace(posting("closed", stored=job_id), age="1", listed=False)
    rewritten = replace(posting("b", text("tractors"), stored=job_id), age="2", changed=True)
    _, founders = stored_group(rewritten, founder=closed)

    assert grouped(rewritten, founders=founders)["b"] != job_id


def test_new_wording_of_every_open_copy_keeps_the_id() -> None:
    job_id = uuid4()
    closed = replace(posting("closed", stored=job_id), age="1", listed=False)
    reworded = [
        replace(posting(key, text("tractors"), stored=job_id), changed=True) for key in ("2", "3")
    ]
    _, founders = stored_group(*reworded, founder=closed)

    ids = grouped(*reworded, founders=founders)

    assert (ids["2"], ids["3"]) == (job_id, job_id)


def test_a_group_whose_titles_part_keeps_its_id_where_most_of_it_is() -> None:
    job_id = uuid4()
    moved = replace(posting("1", stored=job_id), title="Head Gardener", changed=True)
    stayed = [posting(key, stored=job_id) for key in ("2", "3")]
    _, founders = stored_group(moved, *stayed)

    ids = grouped(moved, *stayed, founders=founders)

    assert (ids["2"], ids["3"]) == (job_id, job_id)
    assert ids["1"] != job_id


def test_a_posting_that_is_not_listed_keeps_its_id_and_takes_in_its_replacement() -> None:
    job_id = uuid4()
    leaving = replace(posting("old", stored=job_id), age="1", listed=False)

    ids = grouped(leaving, posting("new"), founders={job_id: Founder(leaving, 1)})

    assert ids == {"old": job_id, "new": job_id}


def test_the_order_of_the_feed_changes_nothing() -> None:
    members = [
        posting(str(number), text("orchard", changed=range(number * 4))) for number in range(9)
    ]

    assert together(grouped(*members)) == together(grouped(*reversed(members)))
