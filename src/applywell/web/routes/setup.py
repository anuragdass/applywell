from typing import Annotated

from fastapi import APIRouter, Form, Request
from starlette.responses import RedirectResponse, Response

from applywell.schemas.profile import (
    JOB_PREFERENCES_KIND,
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
from applywell.web.refused_form import RefusedForm
from applywell.web.setup_steps import (
    BASICS,
    JOB_PREFERENCES,
    SETUP_PATH,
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

router = APIRouter()


def step_context(
    step: SetupStep,
    errors: dict[str, tuple[str, ...]],
    fields: dict[str, object],
    skip_path: str | None = None,
) -> dict[str, object]:
    return {
        **fields,
        "step": step,
        "step_number": SETUP_STEPS.index(step) + 1,
        "step_count": len(SETUP_STEPS),
        "errors": errors,
        "skip_path": skip_path,
    }


def step_page(
    request: Request,
    step: SetupStep,
    errors: dict[str, tuple[str, ...]],
    fields: dict[str, object],
    *,
    skip_path: str | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        step.template,
        step_context(step, errors, fields, skip_path),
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
        },
        skip_path=WORK_ELIGIBILITY.skip_path if unanswered else None,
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
        skip_path=None if saved else JOB_PREFERENCES.skip_path,
    )


@router.get(SETUP_PATH)
async def continue_setup(context: Context, user: CurrentSession) -> Response:
    step = await next_step(user.account.id, context.database)
    return RedirectResponse(step.path if step else "/", status_code=303)


@router.get(BASICS.path)
async def show_basics(request: Request, context: Context, user: CurrentSession) -> Response:
    facts = await read_confirmed_facts(user.account.id, database=context.database)
    return basics_page(request, user.account.email, filled_form(facts))


@router.post(BASICS.path)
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
    return RedirectResponse(SETUP_PATH, status_code=303)


@router.get(WORK_ELIGIBILITY.path)
async def show_work_eligibility(
    request: Request, context: Context, user: CurrentSession
) -> Response:
    questions = await read_work_eligibility_questions(user.account.id, database=context.database)
    if not questions.markets:
        return RedirectResponse(SETUP_PATH, status_code=303)
    return work_eligibility_page(request, questions, filled_work_eligibility_form(questions))


@router.post(WORK_ELIGIBILITY.path)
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
    return RedirectResponse(SETUP_PATH, status_code=303)


@router.post(WORK_ELIGIBILITY.skip_path)
async def skip_work_eligibility(context: Context, user: CurrentSession) -> Response:
    missing = await find_missing_work_eligibility(user.account.id, database=context.database)
    kinds = {work_eligibility_kind(market) for market in missing.missing}
    await skip_questions(user.account.id, kinds, database=context.database)
    return RedirectResponse(SETUP_PATH, status_code=303)


@router.get(JOB_PREFERENCES.path)
async def show_job_preferences(
    request: Request, context: Context, user: CurrentSession
) -> Response:
    saved = await read_job_preferences(user.account.id, database=context.database)
    return job_preferences_page(request, saved, filled_job_preferences_form(saved))


@router.post(JOB_PREFERENCES.path)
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
    return RedirectResponse(SETUP_PATH, status_code=303)


@router.post(JOB_PREFERENCES.skip_path)
async def skip_job_preferences(context: Context, user: CurrentSession) -> Response:
    await skip_questions(user.account.id, {JOB_PREFERENCES_KIND}, database=context.database)
    return RedirectResponse(SETUP_PATH, status_code=303)
