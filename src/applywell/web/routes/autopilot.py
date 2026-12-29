from collections.abc import Mapping
from typing import Annotated, Final

from fastapi import APIRouter, Form, Request
from starlette.responses import RedirectResponse, Response

from applywell.schemas.autopilot import AutopilotState
from applywell.services.autopilot import (
    AutopilotNotEarnedError,
    read_autopilot_state,
    turn_off_autopilot,
    turn_on_autopilot,
)
from applywell.web.autopilot_form import (
    STRICTNESS,
    AutopilotFields,
    AutopilotForm,
    read_rules,
    saved_fields,
)
from applywell.web.autopilot_words import summary_of
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.settings_answers import AUTOPILOT_PATH
from applywell.web.templating import templates

AUTOPILOT_OFF_PATH: Final = f"{AUTOPILOT_PATH}/off"
_DONE: Final[Mapping[str, str]] = {
    "on": "Autopilot is on. Applications that already wait for your approval still wait for it.",
    "saved": "Your choices are saved.",
    "off": "Autopilot is off. What it had not sent yet waits for your approval.",
}

router = APIRouter()


def autopilot_page(
    request: Request,
    context: AppContext,
    state: AutopilotState,
    *,
    fields: AutopilotFields | None = None,
    done: str = "",
) -> Response:
    settings = context.settings
    return templates.TemplateResponse(
        request,
        "autopilot.html",
        {
            "state": state,
            "summary": summary_of(state),
            "fields": fields or saved_fields(state, settings.applications_per_day),
            "strictness": STRICTNESS,
            "company_limit": settings.company_limit,
            "done": _DONE.get(done),
            "action": AUTOPILOT_PATH,
            "off_action": AUTOPILOT_OFF_PATH,
        },
        status_code=422 if fields else 200,
    )


def after(done: str) -> Response:
    return RedirectResponse(f"{AUTOPILOT_PATH}?done={done}", status_code=303)


@router.get(AUTOPILOT_PATH)
async def show_autopilot(
    request: Request, context: Context, user: CurrentSession, done: str = ""
) -> Response:
    state = await read_autopilot_state(
        user.account.id, database=context.database, settings=context.settings
    )
    return autopilot_page(request, context, state, done=done)


@router.post(AUTOPILOT_PATH)
async def save_autopilot(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[AutopilotForm, Form()],
) -> Response:
    account_id, database, settings = user.account.id, context.database, context.settings
    state = await read_autopilot_state(account_id, database=database, settings=settings)
    if not state.can_be_set_up:
        return RedirectResponse(AUTOPILOT_PATH, status_code=303)
    rules = read_rules(form, state, settings.applications_per_day)
    if isinstance(rules, AutopilotFields):
        return autopilot_page(request, context, state, fields=rules)
    try:
        await turn_on_autopilot(account_id, rules, database=database, settings=settings)
    except AutopilotNotEarnedError:
        return RedirectResponse(AUTOPILOT_PATH, status_code=303)
    return after("saved" if state.is_on else "on")


@router.post(AUTOPILOT_OFF_PATH)
async def stop_autopilot(context: Context, user: CurrentSession) -> Response:
    await turn_off_autopilot(user.account.id, database=context.database)
    return after("off")


# A failed press leaves its address in the bar, and opening it again has to lead somewhere.
@router.get(AUTOPILOT_OFF_PATH)
async def back_to_autopilot() -> Response:
    return RedirectResponse(AUTOPILOT_PATH, status_code=303)
