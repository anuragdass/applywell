from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Form, Request
from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.responses import RedirectResponse, Response

from applywell.clients.job_feed import BoardNameInvalidError
from applywell.schemas.job_boards import CompanyName
from applywell.services.added_companies import (
    TooManyCompaniesError,
    add_company,
    read_watched_companies,
    remove_company,
)
from applywell.services.job_board_links import JobBoardLinkError
from applywell.web.company_wording import (
    NAME_THE_COMPANY,
    NAME_TOO_LONG,
    PASTE_A_LINK,
    SAID,
    TOO_MANY,
    CompanySaid,
    company_card,
    link_problem,
)
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.hidden_characters import clean_text
from applywell.web.job_paths import COMPANIES_PATH, JOBS_PATH
from applywell.web.templating import templates

STATUSES_PATH: Final = f"{COMPANIES_PATH}/statuses"
_NAME: Final[TypeAdapter[str]] = TypeAdapter(CompanyName)

router = APIRouter()


class CompanyForm(BaseModel):
    link: str = ""
    company: str = ""


@dataclass(frozen=True)
class Entered:
    form: CompanyForm
    errors: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


NOTHING_ENTERED: Final = Entered(CompanyForm())


async def _companies_of(account_id: UUID, context: AppContext) -> dict[str, object]:
    watched = await read_watched_companies(
        account_id, database=context.database, settings=context.settings
    )
    return {
        "added": tuple(map(company_card, watched.added)),
        "from_the_start": watched.from_the_start,
    }


async def _page(
    request: Request,
    context: AppContext,
    account_id: UUID,
    entered: Entered = NOTHING_ENTERED,
    said: CompanySaid | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "companies.html",
        {
            **await _companies_of(account_id, context),
            "form": entered.form,
            "errors": entered.errors,
            "said": SAID[said] if said else None,
            "action": COMPANIES_PATH,
            "statuses_path": STATUSES_PATH,
            "jobs_path": JOBS_PATH,
        },
        status_code=422 if entered.errors else 200,
    )


def _saying(said: CompanySaid) -> Response:
    return RedirectResponse(f"{COMPANIES_PATH}?said={said}", status_code=303)


def _name_problem(name: str) -> str | None:
    if not name:
        return NAME_THE_COMPANY
    try:
        _NAME.validate_python(name)
    except ValidationError:
        return NAME_TOO_LONG
    return None


@router.get(COMPANIES_PATH)
async def show_companies(
    request: Request, context: Context, user: CurrentSession, said: str | None = None
) -> Response:
    known = CompanySaid(said) if said in tuple(CompanySaid) else None
    return await _page(request, context, user.account.id, said=known)


@router.get(STATUSES_PATH)
async def show_company_statuses(
    request: Request, context: Context, user: CurrentSession
) -> Response:
    companies = await _companies_of(user.account.id, context)
    return templates.TemplateResponse(request, "partials/company_statuses.html", companies)


@router.post(COMPANIES_PATH)
async def submit_company(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[CompanyForm, Form()],
) -> Response:
    account_id = user.account.id
    name = clean_text(form.company)
    errors: dict[str, tuple[str, ...]] = {}
    if not form.link.strip():
        errors["link"] = (PASTE_A_LINK,)
    if problem := _name_problem(name):
        errors["company"] = (problem,)
    if errors:
        return await _page(request, context, account_id, Entered(form, errors))
    try:
        outcome = await add_company(
            account_id, form.link, name, database=context.database, settings=context.settings
        )
    except (JobBoardLinkError, BoardNameInvalidError) as error:
        words = link_problem(error)
    except TooManyCompaniesError:
        words = TOO_MANY
    else:
        return _saying(CompanySaid(outcome))
    return await _page(request, context, account_id, Entered(form, {"link": (words,)}))


@router.post(COMPANIES_PATH + "/{board_id}/remove")
async def submit_removal(context: Context, user: CurrentSession, board_id: UUID) -> Response:
    outcome = await remove_company(
        user.account.id, board_id, database=context.database, settings=context.settings
    )
    return _saying(CompanySaid(outcome))
