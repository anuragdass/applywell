from typing import Annotated

from fastapi import APIRouter, Form, Request
from starlette.responses import RedirectResponse, Response

from applywell.schemas.profile import BasicsForm
from applywell.services.countries import country_names, dialing_codes
from applywell.services.profile import read_confirmed_facts, save_basics
from applywell.web.basics_form import MARKET_NAMES, check_basics, filled_form
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.refused_form import RefusedForm
from applywell.web.setup_steps import BASICS, SETUP_PATH, SETUP_STEPS, next_step
from applywell.web.templating import templates

router = APIRouter()


def basics_page(
    request: Request, email: str, form: BasicsForm, refused: RefusedForm | None = None
) -> Response:
    return templates.TemplateResponse(
        request,
        "setup_basics.html",
        {
            "step": BASICS,
            "step_number": SETUP_STEPS.index(BASICS) + 1,
            "step_count": len(SETUP_STEPS),
            "email": email,
            "form": form,
            "errors": refused.errors if refused else {},
            "countries": country_names(),
            "dialing_codes": dialing_codes(),
            "markets": MARKET_NAMES,
        },
        status_code=422 if refused else 200,
    )


@router.get(SETUP_PATH)
async def resume_setup(context: Context, user: CurrentSession) -> Response:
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
