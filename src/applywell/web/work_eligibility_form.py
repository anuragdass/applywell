from dataclasses import dataclass
from typing import Final

from applywell.schemas.profile import (
    Market,
    WorkEligibility,
    WorkEligibilityForm,
    WorkEligibilityQuestions,
)
from applywell.web.basics_form import MARKET_NAMES
from applywell.web.refused_form import RefusedForm

ANSWERS: Final = ("yes", "no")
LATER: Final = "later"
MARKET_NAMES_IN_A_SENTENCE: Final[dict[Market, str]] = {"us": "the United States", "india": "India"}


@dataclass(frozen=True)
class WorkEligibilityChoices:
    answers: tuple[WorkEligibility, ...]
    later: frozenset[Market]


def check_work_eligibility(
    form: WorkEligibilityForm, questions: WorkEligibilityQuestions
) -> WorkEligibilityChoices | RefusedForm:
    answers: list[WorkEligibility] = []
    later: set[Market] = set()
    errors: dict[str, tuple[str, ...]] = {}
    for market in questions.markets:
        authorized, sponsorship = form.answers_for(market)
        saved = questions.answer_for(market) is not None
        if authorized in ANSWERS and sponsorship in ANSWERS:
            answers.append(
                WorkEligibility.for_market(
                    market,
                    authorized=authorized == "yes",
                    needs_sponsorship=sponsorship == "yes",
                )
            )
        elif not saved and authorized == sponsorship == LATER:
            later.add(market)
        else:
            errors |= _open_questions(market, authorized, sponsorship, saved=saved)
    if errors:
        return RefusedForm(errors)
    return WorkEligibilityChoices(tuple(answers), frozenset(later))


def filled_work_eligibility_form(questions: WorkEligibilityQuestions) -> WorkEligibilityForm:
    values: dict[str, str] = {}
    for market in questions.markets:
        if answer := questions.answer_for(market):
            values[f"{market}_authorized"] = "yes" if answer.authorized else "no"
            values[f"{market}_sponsorship"] = "yes" if answer.needs_sponsorship else "no"
        elif market in questions.skipped:
            values[f"{market}_authorized"] = values[f"{market}_sponsorship"] = LATER
    return WorkEligibilityForm.model_validate(values)


def _open_questions(
    market: Market, authorized: str, sponsorship: str, *, saved: bool
) -> dict[str, tuple[str, ...]]:
    place = MARKET_NAMES_IN_A_SENTENCE[market]
    asked = {
        f"{market}_authorized": (authorized, f"whether you can work in {place} now"),
        f"{market}_sponsorship": (
            sponsorship,
            f"whether you will need visa sponsorship in {place}",
        ),
    }
    answered = authorized in ANSWERS or sponsorship in ANSWERS
    partly_chosen = answered or LATER in (authorized, sponsorship)
    errors: dict[str, tuple[str, ...]] = {}
    for field, (choice, question) in asked.items():
        # A lone "Answer later" is not the open question: the one without a choice is.
        if choice in ANSWERS or (choice == LATER and not saved and not answered):
            continue
        if saved:
            message = f"Choose Yes or No for {question}."
        elif partly_chosen:
            message = (
                f"Choose Yes or No for {question}, "
                f"or choose Answer later for both {MARKET_NAMES[market]} questions."
            )
        else:
            message = f"Choose Yes, No or Answer later for {question}."
        errors[field] = (message,)
    return errors
