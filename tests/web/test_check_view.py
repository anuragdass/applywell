from datetime import UTC, datetime
from typing import get_args
from uuid import UUID, uuid4

import pytest

from applywell.schemas.career import CareerValue, Education, Job, Link, Skill
from applywell.schemas.career_facts import CareerFacts
from applywell.schemas.check_page import Said
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import Doubt, FactPart, LinkKind, PartialDate
from applywell.services.career_dates import latest_first
from applywell.web.check_view import check_page, digest_of
from applywell.web.check_wording import (
    DOUBT_SENTENCES,
    LINK_KIND_WORDS,
    UNKEPT_NOUNS,
    confirm_all_words,
    doubtful_sentence,
    period_words,
    said_sentence,
    summary_heading,
    unkept_sentence,
    unused_sentence,
    waiting_sentence,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def fact(value: CareerValue, *doubts: Doubt, confirmed: bool = False) -> Fact:
    return Fact(
        id=uuid4(),
        value=value,
        source="resume",
        evidence="words of the resume",
        doubts=doubts,
        confirmed_at=NOW if confirmed else None,
        created_at=NOW,
        updated_at=NOW,
    )


def facts(*, from_pictures: bool = False, **groups: tuple[Fact, ...]) -> CareerFacts:
    empty: dict[str, tuple[Fact, ...]] = dict.fromkeys(
        ("jobs", "education", "skills", "certifications", "languages", "achievements", "links"), ()
    )
    rest: dict[str, object] = {
        "resume": None,
        "unkept": {},
        "unused": (),
        "from_pictures": from_pictures,
    }
    return CareerFacts.model_validate(empty | groups | rest)


def job(
    title: str, start: int | None = None, end: int | None = None, *, current: bool = False
) -> Fact:
    return fact(
        Job(
            title=title,
            start=None if start is None else PartialDate(year=start, month=None),
            end=None if end is None else PartialDate(year=end, month=None),
            current=current,
        )
    )


def test_jobs_run_from_the_latest_and_keep_undated_ones_at_the_end_in_resume_order() -> None:
    given = (
        job("undated first"),
        job("ended 2015", 2010, 2015),
        job("now since 2018", 2018, current=True),
        job("undated second"),
        job("ended 2020 began 2012", 2012, 2020),
        job("ended 2020 began 2019", 2019, 2020),
        job("start only 2021", 2021),
        job("now since 2023", 2023, current=True),
    )

    ordered = latest_first(given)

    assert [item.value.title for item in ordered if isinstance(item.value, Job)] == [
        "now since 2023",
        "now since 2018",
        "start only 2021",
        "ended 2020 began 2019",
        "ended 2020 began 2012",
        "ended 2015",
        "undated first",
        "undated second",
    ]


def test_a_month_orders_two_dates_of_one_year() -> None:
    march = fact(Education(degree="March", end=PartialDate(year=2020, month=3)))
    june = fact(Education(degree="June", end=PartialDate(year=2020, month=6)))

    assert latest_first((march, june)) == (june, march)


@pytest.mark.parametrize(
    ("start", "end", "current", "words"),
    [
        ((2021, 3), None, True, "Mar 2021 to now"),
        ((2021, None), (2023, 12), False, "2021 to Dec 2023"),
        ((2021, None), None, False, "From 2021"),
        (None, (2023, 1), False, "Until Jan 2023"),
        (None, None, True, "Until now"),
        (None, None, False, "No dates"),
    ],
)
def test_dates_are_said_in_words(
    start: tuple[int, int | None] | None,
    end: tuple[int, int | None] | None,
    current: bool,
    words: str,
) -> None:
    def date(given: tuple[int, int | None] | None) -> PartialDate | None:
        return None if given is None else PartialDate(year=given[0], month=given[1])

    assert period_words(date(start), date(end), current) == words


def test_many_confirmed_ones_are_folded_away_but_never_one_that_waits() -> None:
    confirmed = [fact(Skill(name=f"Skill {at}"), confirmed=True) for at in range(12)]
    waiting = fact(Skill(name="Pruning"))

    page = check_page(facts(skills=(*confirmed, waiting)))

    group = page.group_of(waiting.id)
    assert group
    assert [item.id for item in group.in_view] == [
        *(one.id for one in confirmed[:10]),
        waiting.id,
    ]
    assert [item.id for item in group.folded] == [one.id for one in confirmed[10:]]


def test_what_needs_a_look_comes_first_and_only_while_it_waits() -> None:
    doubted = fact(Skill(name="Skills"), Doubt.MAY_BE_A_LABEL)
    certain = fact(Skill(name="Pruning"))
    settled = fact(Job(title="Gardener"), Doubt.LINES_SHARED, confirmed=True)

    page = check_page(facts(jobs=(settled,), skills=(certain, doubted)))

    assert [item.id for item in page.look_first] == [doubted.id]
    assert [(group.key, [item.id for item in group.items]) for group in page.groups] == [
        ("jobs", [settled.id]),
        ("education", []),
        ("skills", [certain.id]),
        ("courses", []),
        ("languages", []),
        ("achievements", []),
        ("links", []),
    ]
    assert page.groups[0].items[0].doubts == ()
    assert (page.waiting, page.certain, page.doubtful) == (2, 1, 1)
    assert page.certain_digest == digest_of([certain.id])
    assert page.seen == digest_of([settled.id, certain.id, doubted.id])


def test_a_card_names_the_job_and_a_link_shows_its_address() -> None:
    page = check_page(
        facts(
            jobs=(fact(Job(employer="Orchard Works", title="Gardener", location="Pune")),),
            links=(fact(Link(link_kind="github", url="github.com/asha")),),
        )
    )

    [card], [link] = (group.items for group in page.groups if group.items)
    assert (card.title, card.spoken_name) == ("Gardener", "Gardener at Orchard Works")
    assert card.lines == ("Orchard Works", "Pune", "No dates")
    assert (link.lines, link.title, link.address) == (
        ("GitHub",),
        "https://github.com/asha",
        "https://github.com/asha",
    )


def test_the_digest_does_not_depend_on_the_order() -> None:
    first, second = UUID(int=1), UUID(int=2)

    assert digest_of([first, second]) == digest_of([second, first]) != digest_of([first])


def test_the_neighbour_is_the_one_after_else_the_one_before() -> None:
    page = check_page(facts(skills=(fact(Skill(name="a1")), fact(Skill(name="b2")))))
    first, second = (item.id for item in page.items)

    assert page.neighbour_of(first) == second
    assert page.neighbour_of(second) == first
    assert page.neighbour_of(uuid4()) is None


def test_every_doubt_has_its_own_sentence() -> None:
    assert set(DOUBT_SENTENCES) == set(Doubt)
    assert len(set(DOUBT_SENTENCES.values())) == len(Doubt)


def test_every_part_and_every_kind_of_link_has_its_words() -> None:
    assert set(UNKEPT_NOUNS) == set(FactPart)
    assert set(LINK_KIND_WORDS) == set(get_args(LinkKind.__value__))


@pytest.mark.parametrize(
    ("certain", "doubtful", "words"),
    [
        (1, 0, "Confirm it"),
        (7, 0, "Confirm all 7"),
        (1, 2, "Confirm the clear one"),
        (7, 2, "Confirm the 7 clear ones"),
    ],
)
def test_the_main_button_says_how_many_it_confirms(certain: int, doubtful: int, words: str) -> None:
    assert confirm_all_words(certain, doubtful) == words


def test_what_could_not_be_read_is_counted_by_kind_without_technical_names() -> None:
    unkept = {FactPart.DATES: 2, FactPart.LINK: 1, FactPart.SKILL: 3, FactPart.PHONE: 1}

    assert unkept_sentence(unkept) == (
        "2 dates, 1 link and 3 skills could not be read. Compare with your resume."
    )
    assert unkept_sentence({FactPart.DATES: 1}) == (
        "1 date could not be read. Compare with your resume."
    )
    assert unkept_sentence({FactPart.EMAIL: 1}) is None
    assert unkept_sentence({}) is None
    for part in FactPart:
        assert "_" not in (unkept_sentence({part: 2}) or "")


def test_counts_are_said_in_words_that_agree() -> None:
    assert waiting_sentence(1) == "1 thing waits for you"
    assert waiting_sentence(3) == "3 things wait for you"
    assert doubtful_sentence(1, 4) == "1 still needs a closer look. It comes first below."
    assert doubtful_sentence(2, 2) == "Look at each one below, and confirm it or remove it."
    assert summary_heading(0) == "Everything here is confirmed"
    assert summary_heading(1) == "1 thing waits for you"
    at_once = said_sentence(Said.CONFIRMED_AT_ONCE, confirmed=7, doubtful=2)
    assert at_once == "7 confirmed. 2 still need a closer look."
    assert said_sentence(Said.CONFIRMED_AT_ONCE, confirmed=9) == "9 confirmed."
    assert said_sentence(Said.CONFIRMED_AT_ONCE) == "The clear ones are confirmed."


def test_how_many_lines_are_not_used_is_said_in_words() -> None:
    assert unused_sentence(0) is None
    assert unused_sentence(1) == "1 line of your resume is not used here."
    assert unused_sentence(12) == "12 lines of your resume are not used here."
