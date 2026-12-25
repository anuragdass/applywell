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
    errors = refused(questions())

    assert list(errors) == [
        "india_authorized",
        "india_sponsorship",
        "us_authorized",
        "us_sponsorship",
    ]
    assert errors["us_authorized"] == (
        "Choose Yes, No or Answer later for whether you can work in the United States now.",
    )
    assert errors["india_sponsorship"] == (
        "Choose Yes, No or Answer later for whether you will need visa sponsorship in India.",
    )


@pytest.mark.parametrize("tampered", ["", "YES", "true", "1", "maybe", " yes", "Later"])
def test_only_the_offered_choices_are_taken(tampered: str) -> None:
    errors = refused(questions(("us",)), us_authorized=tampered, us_sponsorship="no")

    assert list(errors) == ["us_authorized"]


def test_a_market_that_was_not_chosen_and_an_unknown_name_are_never_answers() -> None:
    result = checked(
        questions(("us",)),
        us_authorized="yes",
        us_sponsorship="no",
        india_authorized="later",
        india_sponsorship="later",
        uk_authorized="yes",
    )

    assert result == taken(answer("us", True, False))


def test_one_country_can_be_answered_and_the_other_left_for_later() -> None:
    result = checked(
        questions(),
        us_authorized="yes",
        us_sponsorship="no",
        india_authorized="later",
        india_sponsorship="later",
    )

    assert result == taken(answer("us", True, False), later=frozenset({"india"}))


@pytest.mark.parametrize("other", ["later", "yes", "no"])
@pytest.mark.parametrize(
    ("chosen", "left_open"),
    [("india_authorized", "india_sponsorship"), ("india_sponsorship", "india_authorized")],
)
def test_one_question_of_a_country_cannot_be_left_open_alone(
    chosen: str, left_open: str, other: str
) -> None:
    asked = questions(("india",))
    typed = {chosen: other} if other == "later" else {chosen: other, left_open: "later"}

    errors = refused(asked, **typed)

    assert list(errors) == [left_open]
    assert errors[left_open][0].startswith("Choose Yes or No for whether ")
    assert errors[left_open][0].endswith(", or choose Answer later for both India questions.")


@pytest.mark.parametrize("tampered", ["later", ""])
def test_a_saved_answer_cannot_be_left_for_later(tampered: str) -> None:
    asked = questions(("us",), answers=(answer("us", True, False),))

    errors = refused(asked, us_authorized=tampered, us_sponsorship=tampered)

    assert errors == {
        "us_authorized": ("Choose Yes or No for whether you can work in the United States now.",),
        "us_sponsorship": (
            "Choose Yes or No for whether you will need visa sponsorship in the United States.",
        ),
    }


def test_the_form_is_filled_with_what_is_saved_or_was_left_for_later() -> None:
    saved = filled_work_eligibility_form(
        questions(answers=(answer("us", False, True),), skipped=frozenset({"india"}))
    )
    untouched = filled_work_eligibility_form(questions())

    assert saved.answers_for("us") == ("no", "yes")
    assert saved.answers_for("india") == ("later", "later")
    assert untouched.answers_for("us") == untouched.answers_for("india") == ("", "")


def test_answers_stay_out_of_every_representation() -> None:
    saved = answer("us", True, False)
    asked = questions(answers=(saved,))
    form = WorkEligibilityForm(us_authorized="yes", us_sponsorship="no")
    choices = taken(saved)

    for shown in (repr(form), str(form), repr(asked), str(asked), repr(choices)):
        assert "yes" not in shown
        assert "True" not in shown
