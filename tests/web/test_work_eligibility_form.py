from itertools import product

import pytest

from applywell.schemas.profile import (
    Market,
    WorkEligibility,
    WorkEligibilityForm,
    WorkEligibilityQuestions,
)
from applywell.web.refused_form import RefusedForm
from applywell.web.work_eligibility_form import (
    WorkEligibilityChoices,
    check_work_eligibility,
    filled_work_eligibility_form,
)

BOTH: tuple[Market, ...] = ("india", "us")


def questions(
    markets: tuple[Market, ...] = BOTH,
    answers: tuple[WorkEligibility, ...] = (),
    skipped: frozenset[Market] = frozenset(),
) -> WorkEligibilityQuestions:
    return WorkEligibilityQuestions(markets=markets, answers=answers, skipped=skipped)


def answer(market: Market, authorized: bool, needs_sponsorship: bool) -> WorkEligibility:
    return WorkEligibility.for_market(
        market, authorized=authorized, needs_sponsorship=needs_sponsorship
    )


def checked(asked: WorkEligibilityQuestions, **typed: str) -> WorkEligibilityChoices | RefusedForm:
    return check_work_eligibility(WorkEligibilityForm.model_validate(typed), asked)


def taken(
    *answers: WorkEligibility, later: frozenset[Market] = frozenset()
) -> WorkEligibilityChoices:
    return WorkEligibilityChoices(answers, later)


def refused(asked: WorkEligibilityQuestions, **typed: str) -> dict[str, tuple[str, ...]]:
    result = checked(asked, **typed)
    assert isinstance(result, RefusedForm)
    return result.errors


@pytest.mark.parametrize("authorized", [True, False])
@pytest.mark.parametrize("needs_sponsorship", [True, False])
def test_each_answer_is_taken_as_given_and_neither_from_the_other(
    authorized: bool, needs_sponsorship: bool
) -> None:
    words = {True: "yes", False: "no"}

    result = checked(
        questions(("us",)),
        us_authorized=words[authorized],
        us_sponsorship=words[needs_sponsorship],
    )

    assert result == taken(answer("us", authorized, needs_sponsorship))


def test_every_missing_answer_is_named_in_the_order_of_the_screen() -> None:
    assert list(refused(questions()).items()) == [
        ("india_authorized", ("Say whether you can work in India now.",)),
        ("india_sponsorship", ("Say whether you will need visa sponsorship in India.",)),
        ("us_authorized", ("Say whether you can work in the United States now.",)),
        ("us_sponsorship", ("Say whether you will need visa sponsorship in the United States.",)),
    ]


CHOICES = ("", "yes", "no")
CONTRADICTION = "You answered about India and also chose later. Untick later to keep your answers."


def expected(
    market: Market, chosen: tuple[str, str, str], *, state: str, may_wait: bool
) -> WorkEligibility | str | set[str]:
    authorized, sponsorship, later = chosen
    given = {f"{market}_authorized": authorized, f"{market}_sponsorship": sponsorship}
    missing = {field for field, choice in given.items() if not choice}
    if may_wait and later == "instead":
        return "later"
    if may_wait and later == "yes":
        return f"{market}_later" if authorized or sponsorship else "later"
    if later and (authorized or sponsorship):
        replaced = {f"{market}_sponsorship"} if state == "saved" and sponsorship == "no" else set()
        return {f"{market}_authorized", *missing, *replaced}
    if authorized and sponsorship:
        return answer(market, authorized == "yes", sponsorship == "yes")
    return missing


def in_state(markets: tuple[Market, ...], states: tuple[str, ...]) -> WorkEligibilityQuestions:
    of = dict(zip(markets, states, strict=True))
    return questions(
        markets,
        answers=tuple(answer(market, False, True) for market in markets if of[market] == "saved"),
        skipped=frozenset(market for market in markets if of[market] == "skipped"),
    )


@pytest.mark.parametrize("markets", [("india",), ("us",), BOTH])
def test_every_combination_of_choices_gives_its_result(markets: tuple[Market, ...]) -> None:
    each = list(product(CHOICES, CHOICES, ("", "yes", "instead")))
    for states in product(("new", "saved", "skipped"), repeat=len(markets)):
        asked = in_state(markets, states)
        for chosen in product(each, repeat=len(markets)):
            typed: dict[str, str] = {}
            answers: list[WorkEligibility] = []
            later: set[Market] = set()
            wrong: set[str] = set()
            for market, state, (authorized, sponsorship, wait) in zip(
                markets, states, chosen, strict=True
            ):
                typed |= {
                    f"{market}_authorized": authorized,
                    f"{market}_sponsorship": sponsorship,
                    f"{market}_later": wait,
                }
                may_wait = len(markets) > 1 and state != "saved"
                choice = (authorized, sponsorship, wait)
                match expected(market, choice, state=state, may_wait=may_wait):
                    case WorkEligibility() as given:
                        answers.append(given)
                    case "later":
                        later.add(market)
                    case str() as contradicted:
                        wrong.add(contradicted)
                    case fields:
                        wrong |= fields

            result = checked(asked, **typed)

            if wrong:
                assert isinstance(result, RefusedForm), (states, typed)
                assert set(result.errors) == wrong, (states, typed)
            else:
                assert result == taken(*answers, later=frozenset(later)), (states, typed)


@pytest.mark.parametrize("tampered", ["", "YES", "true", "1", "maybe", " yes", "Later"])
def test_only_the_offered_choices_are_taken(tampered: str) -> None:
    errors = refused(questions(("us",)), us_authorized=tampered, us_sponsorship="no")

    assert list(errors) == ["us_authorized"]


def test_a_market_that_was_not_chosen_and_an_unknown_name_are_never_answers() -> None:
    result = checked(
        questions(("us",)),
        us_authorized="yes",
        us_sponsorship="no",
        india_later="yes",
        uk_authorized="yes",
    )

    assert result == taken(answer("us", True, False))


@pytest.mark.parametrize("answered", ["india_authorized", "india_sponsorship"])
def test_an_answer_and_later_for_one_country_contradict_until_one_is_dropped(
    answered: str,
) -> None:
    us = {"us_authorized": "yes", "us_sponsorship": "no"}
    typed = {**us, answered: "no"}

    assert refused(questions(), **typed, india_later="yes") == {"india_later": (CONTRADICTION,)}
    assert checked(questions(), **typed, india_later="instead") == taken(
        answer("us", True, False), later=frozenset({"india"})
    )


NO_LONGER_LATER = "You can no longer leave India for later here. Check both answers, then save."


@pytest.mark.parametrize("later", ["yes", "instead"])
def test_later_that_is_no_longer_offered_never_turns_into_answers(later: str) -> None:
    typed = {"india_authorized": "yes", "india_sponsorship": "no", "india_later": later}
    us = answer("us", True, False)
    answered_since = questions(answers=(us, answer("india", False, True)))

    assert refused(questions(("india",)), **typed) == {"india_authorized": (NO_LONGER_LATER,)}
    assert refused(answered_since, **typed, us_authorized="yes", us_sponsorship="no") == {
        "india_authorized": (
            NO_LONGER_LATER,
            "Saving replaces your answer No about working in India now.",
        ),
        "india_sponsorship": ("Saving replaces your answer Yes about sponsorship in India.",),
    }
    assert refused(
        answered_since,
        us_authorized="yes",
        us_sponsorship="no",
        india_authorized="no",
        india_sponsorship="yes",
        india_later=later,
    ) == {"india_authorized": (NO_LONGER_LATER,)}
    assert refused(questions(("india",)), india_sponsorship="no", india_later=later) == {
        "india_authorized": (NO_LONGER_LATER, "Say whether you can work in India now."),
    }


@pytest.mark.parametrize(
    ("typed", "missing"),
    [
        (("later", "later"), ["india_authorized", "india_sponsorship"]),
        (("yes", "later"), ["india_sponsorship"]),
        (("later", "no"), ["india_authorized"]),
    ],
)
@pytest.mark.parametrize("markets", [("india",), BOTH])
def test_the_values_of_an_older_page_are_asked_for_again(
    markets: tuple[Market, ...], typed: tuple[str, str], missing: list[str]
) -> None:
    errors = refused(
        questions(markets),
        us_authorized="yes",
        us_sponsorship="no",
        india_authorized=typed[0],
        india_sponsorship=typed[1],
    )

    assert list(errors) == missing


def test_the_form_is_filled_with_what_is_saved_or_was_left_for_later() -> None:
    saved = filled_work_eligibility_form(
        questions(answers=(answer("us", False, True),), skipped=frozenset({"india"}))
    )
    untouched = filled_work_eligibility_form(questions())

    assert saved == WorkEligibilityForm(us_authorized="no", us_sponsorship="yes", india_later="yes")
    assert untouched == WorkEligibilityForm()


def test_answers_stay_out_of_every_representation() -> None:
    saved = answer("us", True, False)
    asked = questions(answers=(saved,))
    form = WorkEligibilityForm(us_authorized="yes", us_sponsorship="no")
    choices = taken(saved)
    replacing = checked(asked, us_authorized="no", us_later="yes")

    assert isinstance(replacing, RefusedForm)
    for shown in (repr(form), str(form), repr(asked), str(asked), repr(choices), repr(replacing)):
        assert "yes" not in shown
        assert "Yes" not in shown
        assert "True" not in shown
