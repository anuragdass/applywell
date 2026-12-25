from dataclasses import dataclass
from typing import Final

from applywell.schemas.profile import (
    Market,
    WorkEligibility,
    WorkEligibilityForm,
    WorkEligibilityQuestions,
)
from applywell.web.refused_form import RefusedForm

ANSWERS: Final = ("yes", "no")
LATER: Final = "yes"
LATER_INSTEAD: Final = "instead"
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
        answered = authorized in ANSWERS or sponsorship in ANSWERS
        offered = questions.can_leave_for_later(market)
        waits = form.later_for(market)
        if offered and (waits == LATER_INSTEAD or (waits == LATER and not answered)):
            later.add(market)
        elif waits in (LATER, LATER_INSTEAD) and answered:
            errors |= (
                _answered_and_later(market)
                if offered
                else _no_longer_later(
                    market,
                    (authorized, sponsorship),
                    filled_work_eligibility_form(questions).answers_for(market),
                )
            )
        elif authorized in ANSWERS and sponsorship in ANSWERS:
            answers.append(
                WorkEligibility.for_market(
                    market,
                    authorized=authorized == "yes",
                    needs_sponsorship=sponsorship == "yes",
                )
            )
        else:
            errors |= _missing_answers(market, authorized, sponsorship)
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
            values[f"{market}_later"] = LATER
    return WorkEligibilityForm.model_validate(values)


def _missing_answers(
    market: Market, authorized: str, sponsorship: str
) -> dict[str, tuple[str, ...]]:
    place = MARKET_NAMES_IN_A_SENTENCE[market]
    questions = {
        f"{market}_authorized": (authorized, f"Say whether you can work in {place} now."),
        f"{market}_sponsorship": (
            sponsorship,
            f"Say whether you will need visa sponsorship in {place}.",
        ),
    }
    return {
        field: (message,) for field, (choice, message) in questions.items() if choice not in ANSWERS
    }


def _answered_and_later(market: Market) -> dict[str, tuple[str, ...]]:
    return {
        f"{market}_later": (
            f"You answered about {MARKET_NAMES_IN_A_SENTENCE[market]} and also chose later. "
            "Untick later to keep your answers.",
        )
    }


def _no_longer_later(
    market: Market, chosen: tuple[str, str], saved: tuple[str, str]
) -> dict[str, tuple[str, ...]]:
    place = MARKET_NAMES_IN_A_SENTENCE[market]
    first = f"{market}_authorized"
    subjects = {
        first: f"working in {place} now",
        f"{market}_sponsorship": f"sponsorship in {place}",
    }
    replaced = {
        field: (f"Saving replaces your answer {before.capitalize()} about {subject}.",)
        for (field, subject), choice, before in zip(subjects.items(), chosen, saved, strict=True)
        if choice in ANSWERS and before not in ("", choice)
    }
    others = _missing_answers(market, *chosen) | replaced
    notice = f"You can no longer leave {place} for later here. Check both answers, then save."
    return {first: (notice, *others.pop(first, ())), **others}
