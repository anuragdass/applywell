import pytest

from applywell.config import Settings
from applywell.schemas.requirements import Requirement, Strength
from applywell.services.posting_requirements import extract_posting_requirements
from tests.services.posting_requirements.answers import answering, item, names_of
from tests.services.posting_requirements.samples import (
    CASES,
    HEADING_CASES,
    LIVE_CASES,
    Asked,
    Case,
)
from tests.services.resume_facts.fake_model import UseModel

# A choice written over several lines can only be seen by whoever reads the lines together.
_ONLY_THE_ANSWER_SEES_THE_CHOICE = {
    "nested_bullets_of_one_choice",
    "degree_or_years_in_other_words",
}

ALL_CASES = CASES + HEADING_CASES + LIVE_CASES


def _claim(case: Case, names: tuple[str, ...], strength: Strength) -> dict[str, object]:
    return item(case.title, case.description, *names, kind=case.kind, strength=strength)


def _as_grouped(case: Case) -> list[dict[str, object]]:
    return [_claim(case, asked.names, asked.strength) for asked in case.asked]


def _as_single_names(case: Case) -> list[dict[str, object]]:
    return [_claim(case, (name,), asked.strength) for asked in case.asked for name in asked.names]


def _is(found: Requirement, asked: Asked) -> bool:
    names = names_of(found)
    return (
        len(names) == len(asked.names)
        and set(names) <= {*asked.names, *asked.also}
        and (found.strength, found.others_accepted) == (asked.strength, asked.others_accepted)
    )


async def _read(
    case: Case, use_model: UseModel, settings: Settings, *claims: object
) -> list[Requirement]:
    use_model(answering(*claims))
    result = await extract_posting_requirements(case.title, case.description, settings)
    return list(result.requirements)


def test_there_are_enough_cases() -> None:
    assert len({case.name for case in CASES}) == len(CASES) >= 40


@pytest.mark.parametrize("shape", [_as_grouped, _as_single_names], ids=["grouped", "single"])
@pytest.mark.parametrize("case", ALL_CASES, ids=lambda case: case.name)
async def test_a_right_answer_is_kept_as_it_is(
    case: Case, shape: object, settings: Settings, use_model: UseModel
) -> None:
    if shape is _as_single_names and case.name in _ONLY_THE_ANSWER_SEES_THE_CHOICE:
        pytest.skip("the lines say nothing of a choice by themselves")
    claims = _as_grouped(case) if shape is _as_grouped else _as_single_names(case)

    found = await _read(case, use_model, settings, *claims)

    assert len(found) == len(case.asked)
    for asked in case.asked:
        assert any(_is(one, asked) for one in found), (asked, found)


WISHED_FOR = [case for case in ALL_CASES if any(asked.strength == "nice" for asked in case.asked)]


@pytest.mark.parametrize("case", WISHED_FOR, ids=lambda case: case.name)
async def test_a_wish_that_an_answer_calls_a_must_is_lowered(
    case: Case, settings: Settings, use_model: UseModel
) -> None:
    claims = [_claim(case, asked.names, "must") for asked in case.asked]

    found = await _read(case, use_model, settings, *claims)

    wished = {name for asked in case.asked if asked.strength == "nice" for name in asked.names}
    musts = [names_of(one) for one in found if one.strength == "must"]
    assert [names for names in musts if wished & {*names}] == []


# Whose sentence "Our customers use Snowflake" is, only its reader can tell.
REFUSABLE = [case for case in ALL_CASES if case.not_asked and case.name != "what_customers_use"]


@pytest.mark.parametrize("case", REFUSABLE, ids=lambda case: case.name)
async def test_what_is_not_asked_is_never_a_must(
    case: Case, settings: Settings, use_model: UseModel
) -> None:
    claims = [_claim(case, (name,), "must") for name in case.not_asked]

    found = await _read(case, use_model, settings, *_as_grouped(case), *claims)

    musts = {name for one in found if one.strength == "must" for name in names_of(one)}
    assert musts.isdisjoint(case.not_asked)


ALL_NEEDED = [case for case in CASES if case.name in ("and_is_two", "comma_list_closed_by_and")]


@pytest.mark.parametrize("case", ALL_NEEDED, ids=lambda case: case.name)
async def test_an_answer_that_calls_what_is_all_needed_a_choice_is_not_followed(
    case: Case, settings: Settings, use_model: UseModel
) -> None:
    every_name = tuple(name for asked in case.asked for name in asked.names)

    found = await _read(case, use_model, settings, _claim(case, every_name, "must"))

    assert [set(names_of(one)) for one in found] == [{name} for name in every_name]
