from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Form, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.connection import Database
from applywell.schemas.profile import (
    JOB_PREFERENCES_KIND,
    SETUP_KINDS,
    BasicsForm,
    JobPreferences,
    JobPreferencesForm,
    WorkEligibilityForm,
    WorkEligibilityQuestions,
    work_eligibility_kind,
)
from applywell.services.countries import country_names, dialing_codes
from applywell.services.profile import (
    find_missing_work_eligibility,
    find_work_eligibility_to_ask,
    read_confirmed_facts,
    read_job_preferences,
    read_work_eligibility_questions,
    save_basics,
    save_job_preferences,
    save_work_eligibility,
    skip_questions,
)
from applywell.web.basics_form import MARKET_NAMES, check_basics, filled_form
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.job_preferences_form import (
    LEVEL_NAMES,
    WORKPLACE_NAMES,
    check_job_preferences,
    filled_job_preferences_form,
)
from applywell.web.journey import (
    PROFILE_PATH,
    SETUP_PATH,
    Journey,
    journey_of,
    saying_saved,
)
from applywell.web.refused_form import RefusedForm
from applywell.web.setup_steps import (
    BASICS,
    JOB_PREFERENCES,
    SETUP_STEPS,
    WORK_ELIGIBILITY,
    SetupStep,
    next_step,
)
from applywell.web.templating import templates
from applywell.web.work_eligibility_form import (
    LATER,
    LATER_INSTEAD,
    MARKET_NAMES_IN_A_SENTENCE,
    check_work_eligibility,
    filled_work_eligibility_form,
)

SAVED_SO_ASKED: Final = (
    "Your details are saved. One more thing: say whether you may work where you want to look."
)

router = APIRouter()
steps = APIRouter()


def step_context(
    journey: Journey,
    step: SetupStep,
    errors: dict[str, tuple[str, ...]],
    fields: dict[str, object],
    *,
    can_skip: bool = False,
) -> dict[str, object]:
    place = f"Your setup, step {SETUP_STEPS.index(step) + 1} of {len(SETUP_STEPS)}"
    changing = journey is Journey.PROFILE
    return {
        **fields,
        "step": step,
        "step_path": journey.path_of(step),
        "place": None if changing else place,
        "save": "Save" if changing else "Save and continue",
        "cancel_path": PROFILE_PATH if changing else None,
        "errors": errors,
        "skip_path": journey.skip_path_of(step) if can_skip else None,
    }


def step_page(
    request: Request,
    step: SetupStep,
    errors: dict[str, tuple[str, ...]],
    fields: dict[str, object],
    *,
    can_skip: bool = False,
) -> Response:
    return templates.TemplateResponse(
        request,
        step.template,
        step_context(journey_of(request), step, errors, fields, can_skip=can_skip),
        status_code=422 if errors else 200,
    )


def basics_page(
    request: Request, email: str, form: BasicsForm, refused: RefusedForm | None = None
) -> Response:
    return step_page(
        request,
        BASICS,
        refused.errors if refused else {},
        {
            "email": email,
            "form": form,
            "countries": country_names(),
            "dialing_codes": dialing_codes(),
            "markets": MARKET_NAMES,
        },
    )


def work_eligibility_page(
    request: Request,
    questions: WorkEligibilityQuestions,
    form: WorkEligibilityForm,
    refused: RefusedForm | None = None,
    *,
    saved_before: bool = False,
) -> Response:
    unanswered = [market for market in questions.markets if not questions.answer_for(market)]
    return step_page(
        request,
        WORK_ELIGIBILITY,
        refused.errors if refused else {},
        {
            "questions": questions,
            "form": form,
            "market_names": MARKET_NAMES,
            "places": MARKET_NAMES_IN_A_SENTENCE,
            "later": LATER,
            "later_instead": LATER_INSTEAD,
            "saved_words": SAVED_SO_ASKED if saved_before else None,
        },
        can_skip=bool(unanswered),
    )


def job_preferences_page(
    request: Request,
    saved: JobPreferences | None,
    form: JobPreferencesForm,
    refused: RefusedForm | None = None,
) -> Response:
    return step_page(
        request,
        JOB_PREFERENCES,
        refused.errors if refused else {},
        {"form": form, "levels": LEVEL_NAMES, "workplaces": WORKPLACE_NAMES},
        can_skip=saved is None,
    )


@router.get(SETUP_PATH)
async def continue_setup(context: Context, user: CurrentSession) -> Response:
    step = await next_step(user.account.id, context.database)
    return RedirectResponse(Journey.SETUP.path_of(step) if step else "/", status_code=303)


@steps.get(f"/{BASICS.key}")
async def show_basics(request: Request, context: Context, user: CurrentSession) -> Response:
    facts = await read_confirmed_facts(
        user.account.id, kinds=SETUP_KINDS, database=context.database
    )
    return basics_page(request, user.account.email, filled_form(facts))


async def path_after_basics(journey: Journey, account_id: UUID, database: Database) -> str:
    if journey is Journey.PROFILE:
        asked = await find_work_eligibility_to_ask(account_id, database=database)
        if asked.markets:
            return saying_saved(journey.path_of(WORK_ELIGIBILITY), BASICS)
    return journey.path_after_saving(BASICS)


@steps.post(f"/{BASICS.key}")
async def submit_basics(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[BasicsForm, Form()],
) -> Response:
    checked = check_basics(form)
    if isinstance(checked, RefusedForm):
        return basics_page(request, user.account.email, form, checked)
    await save_basics(user.account.id, checked, database=context.database)
    return RedirectResponse(
        await path_after_basics(journey_of(request), user.account.id, context.database),
        status_code=303,
    )


@steps.get(f"/{WORK_ELIGIBILITY.key}")
async def show_work_eligibility(
    request: Request,
    context: Context,
    user: CurrentSession,
    saved: str | None = None,
) -> Response:
    questions = await read_work_eligibility_questions(user.account.id, database=context.database)
    if not questions.markets:
        return RedirectResponse(journey_of(request), status_code=303)
    form = filled_work_eligibility_form(questions)
    return work_eligibility_page(request, questions, form, saved_before=saved == BASICS.key)


@steps.post(f"/{WORK_ELIGIBILITY.key}")
async def submit_work_eligibility(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[WorkEligibilityForm, Form()],
) -> Response:
    questions = await read_work_eligibility_questions(user.account.id, database=context.database)
    checked = check_work_eligibility(form, questions)
    if isinstance(checked, RefusedForm):
        return work_eligibility_page(request, questions, form, checked)
    await save_work_eligibility(
        user.account.id, checked.answers, skipped=checked.later, database=context.database
    )
    return RedirectResponse(
        journey_of(request).path_after_saving(WORK_ELIGIBILITY), status_code=303
    )


@router.post(f"{SETUP_PATH}/{WORK_ELIGIBILITY.key}/skip")
async def skip_work_eligibility(context: Context, user: CurrentSession) -> Response:
    missing = await find_missing_work_eligibility(user.account.id, database=context.database)
    kinds = {work_eligibility_kind(market) for market in missing.missing}
    await skip_questions(user.account.id, kinds, database=context.database)
    return RedirectResponse(SETUP_PATH, status_code=303)


@steps.get(f"/{JOB_PREFERENCES.key}")
async def show_job_preferences(
    request: Request, context: Context, user: CurrentSession
) -> Response:
    saved = await read_job_preferences(user.account.id, database=context.database)
    return job_preferences_page(request, saved, filled_job_preferences_form(saved))


@steps.post(f"/{JOB_PREFERENCES.key}")
async def submit_job_preferences(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[JobPreferencesForm, Form()],
) -> Response:
    checked = check_job_preferences(form)
    if isinstance(checked, RefusedForm):
        saved = await read_job_preferences(user.account.id, database=context.database)
        return job_preferences_page(request, saved, form, checked)
    await save_job_preferences(user.account.id, checked, database=context.database)
    return RedirectResponse(journey_of(request).path_after_saving(JOB_PREFERENCES), status_code=303)


@router.post(f"{SETUP_PATH}/{JOB_PREFERENCES.key}/skip")
async def skip_job_preferences(context: Context, user: CurrentSession) -> Response:
    await skip_questions(user.account.id, {JOB_PREFERENCES_KIND}, database=context.database)
    return RedirectResponse(SETUP_PATH, status_code=303)
