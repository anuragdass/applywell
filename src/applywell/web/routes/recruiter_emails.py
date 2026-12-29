from collections.abc import Mapping
from typing import Annotated, Final

from fastapi import APIRouter, Form, Query, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.services.recruiter_emails import (
    approve_email,
    decline_email,
    list_emails,
    read_email,
    settle_email,
    take_back_email,
    write_email,
)
from applywell.services.waiting_alerts import EMAILS_PATH, email_path
from applywell.web.application_paths import APPLICATION_PATH, APPLICATIONS_PATH, EMAIL_PATH
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.email_form import (
    AddressForm,
    EmailAction,
    EmailForm,
    EmailStepForm,
    Refused,
    read_contact,
    read_text,
)
from applywell.web.email_list_view import grouped_emails
from applywell.web.email_view import EmailPage, email_page
from applywell.web.leading import lead_to
from applywell.web.routes.applications import NewsQuery, surroundings_of
from applywell.web.routes.jobs import RequestedJob
from applywell.web.settings_answers import MAILBOX_PATH
from applywell.web.templating import templates

STEP_PATH: Final = f"{EMAIL_PATH}/step"
ADDRESS_PATH: Final = f"{EMAIL_PATH}/address"
EMAIL_NEWS_PATH: Final = f"{EMAIL_PATH}/news"
EMAIL_LIST_PATH: Final = f"{EMAILS_PATH}/list"
_SAID: Final[Mapping[str, str]] = {
    "take_back": "This email is not sent until you say so.",
    "left": "Saved: this email was sent.",
    "not_left": "Saved: this email was not sent. You can send it now.",
    "changed": "Nothing was done, because this email has changed. Look at it again.",
}
_CHANGED_BESIDE_THE_TEXT: Final = (
    "It was not sent, because something else about it has changed: the recipient, your name, your "
    "mailbox or your resume. Your words are still here, and may still say it the old way. Check "
    "everything, also the subject, and send it again."
)

_COPY_FIRST: Final = (
    "Copy what you have typed if you want to keep it, because showing it now clears it."
)

router = APIRouter()


async def _page(job: WantedJob, context: AppContext) -> EmailPage | None:
    view = await read_email(job, database=context.database)
    return email_page(view, surroundings_of(context))


def _fields(page: EmailPage, **changed: object) -> dict[str, object]:
    return {
        "page": page,
        "draft": page.draft,
        "address": AddressForm(),
        "errors": {},
        "said": None,
        "warning": None,
        "news_path": f"{page.path}/news",
        "step_path": f"{page.path}/step",
        "address_path": f"{page.path}/address",
        "emails_path": EMAILS_PATH,
    } | changed


def _refused(request: Request, page: EmailPage, **changed: object) -> Response:
    fields = _fields(page, **changed)
    return templates.TemplateResponse(request, "recruiter_email.html", fields, status_code=422)


def _said_at(job: WantedJob, said: str = "") -> Response:
    path = email_path(job.posting_id)
    return RedirectResponse(f"{path}?said={said}" if said else path, status_code=303)


def _to_the_application(request: Request, job: WantedJob) -> Response:
    return lead_to(request, APPLICATION_PATH.format(job_id=job.posting_id))


async def _do_as_told(job: WantedJob, action: EmailAction, database: Database) -> bool:
    """False when the email is no longer as the person saw it."""
    match action:
        case "write":
            return await write_email(job, database=database)
        case "decline":
            return await decline_email(job, database=database)
        case "take_back":
            return await take_back_email(job, database=database)
        case "left" | "not_left":
            return await settle_email(job, left=action == "left", database=database)


async def _list_fields(user: CurrentSession, context: AppContext) -> dict[str, object]:
    found = await list_emails(user.account.id, database=context.database)
    return {
        "groups": grouped_emails(found.emails, surroundings_of(context)),
        "mailbox": found.mailbox,
        "mailbox_path": MAILBOX_PATH,
        "list_path": EMAIL_LIST_PATH,
        "applications_path": APPLICATIONS_PATH,
    }


@router.get(EMAILS_PATH)
async def show_emails(request: Request, context: Context, user: CurrentSession) -> Response:
    fields = await _list_fields(user, context)
    return templates.TemplateResponse(request, "recruiter_emails.html", fields)


@router.get(EMAIL_LIST_PATH)
async def show_email_list(request: Request, context: Context, user: CurrentSession) -> Response:
    fields = await _list_fields(user, context)
    return templates.TemplateResponse(request, "partials/recruiter_email_groups.html", fields)


@router.get(EMAIL_PATH)
async def show_email(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob, said: str = ""
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    page = await _page(job, context)
    if page is None:
        return _to_the_application(request, job)
    fields = _fields(page, said=_SAID.get(said))
    return templates.TemplateResponse(request, "recruiter_email.html", fields)


@router.get(EMAIL_NEWS_PATH)
async def show_email_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    query: Annotated[NewsQuery, Query()],
) -> Response:
    """Shows the page as it is now, but takes nothing away that the person may be filling in."""
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    page = await _page(job, context)
    if page is None:
        return _to_the_application(request, job)
    if page.version == query.seen:
        return Response(status_code=204)
    if query.typing:
        return templates.TemplateResponse(
            request, "partials/application_news.html", {"page": page, "advice": _COPY_FIRST}
        )
    return templates.TemplateResponse(
        request,
        "partials/recruiter_email_body.html",
        _fields(page),
        headers={"HX-Retarget": "#email-body", "HX-Reswap": "outerHTML"},
    )


@router.post(EMAIL_PATH)
async def send_email(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    form: Annotated[EmailForm, Form()],
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    page = await _page(job, context)
    if page is None:
        return _to_the_application(request, job)
    if page.draft is None:
        return _said_at(job, "changed")
    typed = form.model_copy(update={"seen": page.draft.seen})
    text = read_text(form)
    if isinstance(text, Refused):
        return _refused(request, page, draft=typed, errors=text.errors)
    if await approve_email(job, seen=form.seen, text=text, database=context.database):
        return _said_at(job)
    return _refused(request, page, draft=typed, warning=_CHANGED_BESIDE_THE_TEXT)


@router.post(STEP_PATH)
async def take_step(
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    form: Annotated[EmailStepForm, Form()],
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    done = await _do_as_told(job, form.action, context.database)
    return _said_at(job, form.action if done else "changed")


@router.post(ADDRESS_PATH)
async def write_to_address(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    form: Annotated[AddressForm, Form()],
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    contact = read_contact(form)
    if isinstance(contact, Refused):
        page = await _page(job, context)
        if page is None or page.asks_for_address is None:
            return _said_at(job, "changed")
        return _refused(request, page, address=form, errors=contact.errors)
    done = await write_email(job, contact=contact, database=context.database)
    return _said_at(job, "" if done else "changed")


# A failed press leaves its address in the bar, and opening it again has to lead somewhere.
@router.get(STEP_PATH)
@router.get(ADDRESS_PATH)
async def back_to_email(user: CurrentSession, job_id: RequestedJob) -> Response:
    return _said_at(WantedJob(account_id=user.account.id, posting_id=job_id))
