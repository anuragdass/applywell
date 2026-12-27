from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from pydantic import ValidationError
from starlette.responses import Response

from applywell.db.connection import Database
from applywell.schemas.career import CareerForm
from applywell.schemas.check_page import Said
from applywell.schemas.profile import Fact
from applywell.schemas.profile_text import NAME_MAX_LENGTH
from applywell.services.profile import ProfileFullError, add_facts, read_newest_fact_id
from applywell.web.career_form import NAME_BOXES, check_new_entries
from applywell.web.career_page import (
    ADD_PATH,
    CAREER_FORM,
    CHECK_PATH,
    CareerPage,
    Existing,
    career_page,
    validated_form,
)
from applywell.web.check_wording import (
    ADD_REASON,
    ADD_WORDS,
    ALL_ON_THE_LIST,
    ALREADY_HAS,
    SEE_ONE_OF_THEM,
    SEE_THE_ONE,
    WAITS_ON_THE_LIST,
    full_sentence,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.hidden_characters import clean_text
from applywell.web.refused_form import RefusedForm
from applywell.web.routes.check import back_to_page

# The boxes that say which thing an entry is, at the first filled of which a repeat is said.
_NAMING_FIELDS: Final = ("url", "name", "title", "employer", "institution", "degree", "field")

router = APIRouter()


def new_form(kind: str, name: str = "") -> CareerForm:
    try:
        return CAREER_FORM.validate_python({"kind": kind, "name": name})
    except ValidationError:
        raise HTTPException(status_code=404) from None


async def submitted_addition(request: Request, kind: str) -> CareerForm:
    new_form(kind)
    return validated_form({**await request.form(), "kind": kind})


def _addition_page(form: CareerForm, since: UUID | None) -> CareerPage:
    return CareerPage(
        form=form,
        heading=ADD_WORDS[form.kind].heading,
        reason=ADD_REASON,
        action=ADD_PATH.format(kind=form.kind),
        back_path=f"{CHECK_PATH}#add-{form.kind}",
        box=NAME_BOXES.get(form.kind),
        since=since,
    )


def _naming_field(form: CareerForm) -> str:
    typed = form.model_dump()
    return next(name for name in _NAMING_FIELDS if typed.get(name, "").strip())


def _repeat_answer(request: Request, page: CareerPage, already: tuple[Fact, ...]) -> Response:
    """Nothing typed was new."""
    first = already[0]
    path = f"{CHECK_PATH}#fact-{first.id}"
    if len(already) > 1:
        words, existing = ALL_ON_THE_LIST, Existing(path, SEE_ONE_OF_THEM)
    else:
        words = WAITS_ON_THE_LIST if first.confirmed_at is None else ALREADY_HAS
        existing = Existing(path, SEE_THE_ONE)
    return career_page(
        request, page, errors={_naming_field(page.form): (words,)}, existing=existing
    )


async def _add(
    request: Request, page: CareerPage, account_id: UUID, database: Database
) -> Response:
    entries = check_new_entries(page.form)
    if isinstance(entries, RefusedForm):
        return career_page(request, page, errors=entries.errors)
    try:
        outcome = await add_facts(account_id, entries, since=page.since, database=database)
    except ProfileFullError as full:
        words = full_sentence(page.form.kind, full.at_most, full.held)
        return career_page(request, page, errors={_naming_field(page.form): (words,)})
    if not outcome.added:
        return _repeat_answer(request, page, outcome.already_there)
    # The first typed of the newest save: another tab may have saved some of these before.
    landing = max(outcome.added, key=lambda fact: fact.created_at).id
    return back_to_page(
        Said.ADDED,
        of=landing,
        at=landing,
        already=[fact.id for fact in outcome.already_there],
    )


@router.get(ADD_PATH)
async def show_addition(
    request: Request,
    context: Context,
    user: CurrentSession,
    kind: str,
    name: Annotated[str, Query(max_length=NAME_MAX_LENGTH)] = "",
) -> Response:
    """`name` is what a job asks for: it is only filled in, for the person to save or not."""
    form = new_form(kind, clean_text(name))
    since = await read_newest_fact_id(user.account.id, form.kind, database=context.database)
    return career_page(request, _addition_page(form, since))


@router.post(ADD_PATH)
async def save_addition(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[CareerForm, Depends(submitted_addition)],
    since: Annotated[UUID | None, Form()] = None,
) -> Response:
    page = _addition_page(form, since)
    return await _add(request, page, user.account.id, context.database)
