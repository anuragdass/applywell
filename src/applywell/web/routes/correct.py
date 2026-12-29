from dataclasses import dataclass
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from applywell.db.connection import Database
from applywell.db.profile_facts import FactNotFoundError
from applywell.schemas.career import CareerForm, CareerValue
from applywell.schemas.check_page import Said
from applywell.schemas.page_copy import UNREADABLE_WORD
from applywell.services.career_facts import read_career_facts
from applywell.services.profile import RepeatedFactError, UnreadableWordError, confirm_fact
from applywell.web.career_form import check_career_form, filled_career_form
from applywell.web.career_page import CHECK_PATH, CareerPage, Existing, career_page, validated_form
from applywell.web.check_view import Item, check_page
from applywell.web.check_wording import (
    ALREADY_HAS,
    CORRECT_HEADINGS,
    CORRECT_REASON,
    GONE_WHILE_CORRECTING,
    SEE_THE_ONE,
    TYPE_THE_WORD,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.refused_form import RefusedForm
from applywell.web.routes.check import back_to_page

CORRECT_PATH: Final = CHECK_PATH + "/{fact_id}/correct"

router = APIRouter()


@dataclass(frozen=True)
class Typed:
    fact_id: UUID
    form: CareerForm
    entry: Item | None


async def submitted_form(request: Request) -> CareerForm:
    return validated_form(dict(await request.form()))


def correction_page(
    request: Request,
    typed: Typed,
    *,
    errors: dict[str, tuple[str, ...]] | None = None,
    existing_id: UUID | None = None,
    gone: bool = False,
) -> Response:
    page = CareerPage(
        form=typed.form,
        heading=CORRECT_HEADINGS[typed.form.kind],
        reason=CORRECT_REASON,
        action=CORRECT_PATH.format(fact_id=typed.fact_id),
        back_path=CHECK_PATH if gone else f"{CHECK_PATH}#fact-{typed.fact_id}",
        entry=None if gone else typed.entry,
    )
    existing = Existing(f"{CHECK_PATH}#fact-{existing_id}", SEE_THE_ONE) if existing_id else None
    return career_page(
        request,
        page,
        errors=errors,
        existing=existing,
        gone_words=GONE_WHILE_CORRECTING if gone else None,
    )


def missing_word_errors(form: CareerForm) -> dict[str, tuple[str, ...]]:
    typed: dict[str, str] = form.model_dump(exclude={"kind"})
    return {name: (TYPE_THE_WORD,) for name, text in typed.items() if UNREADABLE_WORD in text}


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
    return correction_page(
        request,
        Typed(fact_id, filled_career_form(value), check_page(facts).find(fact_id)),
    )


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
    typed = Typed(fact_id, form, check_page(facts).find(fact_id))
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
    except UnreadableWordError:
        return correction_page(request, typed, errors=missing_word_errors(form))
    return saved_at(saved.id)
