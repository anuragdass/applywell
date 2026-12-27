from dataclasses import dataclass
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import TypeAdapter, ValidationError
from starlette.responses import Response

from applywell.db.connection import Database
from applywell.db.profile_facts import FactNotFoundError
from applywell.schemas.career import CareerForm, CareerValue
from applywell.schemas.check_page import Said
from applywell.services.career_facts import read_career_facts
from applywell.services.profile import RepeatedFactError, confirm_fact
from applywell.web.career_form import STILL_THERE, check_career_form, filled_career_form
from applywell.web.check_wording import (
    ALREADY_HAS,
    CORRECT_HEADINGS,
    GONE_WHILE_CORRECTING,
    LINK_KIND_CHOICES,
    MONTH_NAMES,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.refused_form import RefusedForm
from applywell.web.routes.check import CHECK_PATH, back_to_page
from applywell.web.templating import templates

CORRECT_PATH: Final = CHECK_PATH + "/{fact_id}/correct"

_CAREER_FORM: TypeAdapter[CareerForm] = TypeAdapter(CareerForm)

router = APIRouter()


@dataclass(frozen=True)
class Typed:
    fact_id: UUID
    form: CareerForm


async def submitted_form(request: Request) -> CareerForm:
    # FastAPI's own form models cannot be one of several, which the kind decides here.
    try:
        return _CAREER_FORM.validate_python(dict(await request.form()))
    except ValidationError as refused:
        raise RequestValidationError(refused.errors()) from None


def correction_page(
    request: Request,
    typed: Typed,
    *,
    errors: dict[str, tuple[str, ...]] | None = None,
    existing_id: UUID | None = None,
    gone: bool = False,
) -> Response:
    return templates.TemplateResponse(
        request,
        "check_correct.html",
        {
            "form": typed.form,
            "heading": CORRECT_HEADINGS[typed.form.kind],
            "errors": errors or {},
            "gone_words": GONE_WHILE_CORRECTING if gone else None,
            "action": CORRECT_PATH.format(fact_id=typed.fact_id),
            "back_path": CHECK_PATH if gone else f"{CHECK_PATH}#fact-{typed.fact_id}",
            "existing_path": f"{CHECK_PATH}#fact-{existing_id}" if existing_id else None,
            "months": MONTH_NAMES,
            "link_kinds": LINK_KIND_CHOICES,
            "still_there": STILL_THERE,
        },
        status_code=409 if gone else 422 if errors else 200,
    )


def saved_at(fact_id: UUID) -> Response:
    return back_to_page(Said.CORRECTED, of=fact_id, at=fact_id)


async def answer_gone(
    request: Request,
    typed: Typed,
    correction: CareerValue | RefusedForm,
    account_id: UUID,
    database: Database,
) -> Response:
    """A second press finds its fact replaced by what the first one saved."""
    if not isinstance(correction, RefusedForm):
        facts = await read_career_facts(account_id, database=database)
        if saved := facts.stated_as(correction):
            return saved_at(saved)
    return correction_page(request, typed, gone=True)


@router.get(CORRECT_PATH)
async def show_correction(
    request: Request, context: Context, user: CurrentSession, fact_id: UUID
) -> Response:
    facts = await read_career_facts(user.account.id, database=context.database)
    value = facts.value_of(fact_id)
    if value is None:
        return back_to_page(Said.GONE, of=fact_id)
    return correction_page(request, Typed(fact_id, filled_career_form(value)))


@router.post(CORRECT_PATH)
async def save_correction(
    request: Request,
    context: Context,
    user: CurrentSession,
    fact_id: UUID,
    form: Annotated[CareerForm, Depends(submitted_form)],
) -> Response:
    account_id, database = user.account.id, context.database
    facts = await read_career_facts(account_id, database=database)
    stored = facts.value_of(fact_id)
    correction = check_career_form(form)
    typed = Typed(fact_id, form)
    if stored is None or stored.kind != form.kind:
        return await answer_gone(request, typed, correction, account_id, database)
    if isinstance(correction, RefusedForm):
        return correction_page(request, typed, errors=correction.errors)
    try:
        saved = await confirm_fact(account_id, fact_id, correction=correction, database=database)
    except FactNotFoundError:
        return await answer_gone(request, typed, correction, account_id, database)
    except RepeatedFactError as repeated:
        named = "url" if form.kind == "link" else "name"
        return correction_page(
            request,
            typed,
            errors={named: (ALREADY_HAS,)},
            existing_id=repeated.existing_id,
        )
    return saved_at(saved.id)
