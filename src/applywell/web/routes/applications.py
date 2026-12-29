from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from starlette.responses import RedirectResponse, Response

from applywell.schemas.application_answers import ForThePerson
from applywell.schemas.applications import WantedJob
from applywell.services.applications import (
    AnswersGiven,
    ApplicationSentError,
    ApplicationView,
    ProfileChangedError,
    SettledView,
    answer_questions,
    list_applications,
    read_application,
)
from applywell.services.recruiter_emails import list_emails
from applywell.services.waiting_alerts import EMAILS_PATH
from applywell.web.application_form import (
    ONLY,
    QuestionField,
    Submitted,
    can_be_entered,
    errors_of,
    filled_field,
    read_submitted,
)
from applywell.web.application_paths import APPLICATION_PATH, APPLICATIONS_PATH, INSIGHTS_PATH
from applywell.web.application_standing import Surroundings
from applywell.web.application_view import (
    ApplicationPage,
    application_page,
    grouped,
)
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.email_list_view import waiting_emails
from applywell.web.routes.jobs import RequestedJob
from applywell.web.templating import templates

type Back = Literal["home"] | None
"""The page the question was answered on, when it is not the application's own."""
HOME_PATH: Final = "/"
LIST_PATH: Final = f"{APPLICATIONS_PATH}/list"
CHANGE_PATH: Final = f"{APPLICATION_PATH}/change"
NEWS_PATH: Final = f"{APPLICATION_PATH}/news"
PROFILE_CHANGED: Final = "profile_changed"
SAID: Final[Mapping[str, str]] = {
    "saved": "Your answers are saved.",
    "saved_only_here": "Your answers are saved. You are asked again for the next application "
    "where an answer names this employer, a day, or something that soon changes.",
    "nothing": "Nothing was filled in, so nothing was saved.",
    "settled": "Nothing was saved, because these answers can no longer be changed.",
    "answered_before": "Nothing was saved, because this question has been answered in the "
    "meantime. To change the answer, open the application under Applications.",
    PROFILE_CHANGED: "Nothing has been saved yet, because your profile has changed since this "
    "page was opened. Check your answers, then save them again.",
    "approve": "You have approved this application.",
    "withdraw": "This application is not sent until you approve it again.",
    "arrived": "Saved: this application has arrived.",
    "not_arrived": "Saved: this application has not arrived.",
    "by_hand": "Saved: you have applied yourself.",
    "not_by_hand": "Saved: you have not applied.",
    "fit": "Your resume is being fitted to this job.",
    "use": "The fitted resume goes with this application.",
    "uploaded": "The resume you uploaded goes with this application.",
    "changed": "Nothing was done, because this application has changed. Look at it again.",
}

router = APIRouter()


class NewsQuery(BaseModel):
    seen: str
    typing: bool = False


def surroundings_of(context: AppContext) -> Surroundings:
    return Surroundings(now=datetime.now(UTC), per_day=context.settings.applications_per_day)


def page_of(view: ApplicationView, context: AppContext) -> ApplicationPage:
    change_path = CHANGE_PATH.format(job_id=view.wanted.posting_id)
    return application_page(view, change_path, surroundings_of(context))


def said_at(job_id: UUID, said: str, back: Back = None) -> Response:
    path = HOME_PATH if back == "home" else APPLICATION_PATH.format(job_id=job_id)
    return RedirectResponse(f"{path}?said={said}", status_code=303)


def application_response(
    request: Request,
    page: ApplicationPage,
    *,
    fields: tuple[QuestionField, ...] | None = None,
    said: str | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "application.html",
        fields_of(page, fields, said),
        status_code=422 if fields else 200,
    )


def fields_of(
    page: ApplicationPage, fields: tuple[QuestionField, ...] | None = None, said: str | None = None
) -> dict[str, object]:
    shown = page.fields if fields is None else fields
    return {
        "page": page,
        "fields": shown,
        "errors": errors_of(shown),
        "said": SAID.get(said) if said else None,
        "refused": said == PROFILE_CHANGED,
        "news_path": f"{page.path}/news",
        "sending_path": f"{page.path}/sending",
        "resume_path": f"{page.path}/resume",
    }


def asked_about(view: ApplicationView, question_id: str) -> SettledView:
    for one in view.questions:
        if one.question.id == question_id and can_be_entered(one.question):
            return one
    raise HTTPException(status_code=404)


def change_response(
    request: Request, page: ApplicationPage, entered: QuestionField, *, said: str | None = None
) -> Response:
    errors = entered.named_errors
    return templates.TemplateResponse(
        request,
        "application_change.html",
        {
            "page": page,
            "field": entered,
            "errors": errors,
            "said": SAID.get(said) if said else None,
            "action": f"{request.url.path}?{request.url.query}",
        },
        status_code=422 if errors or said else 200,
    )


async def keep_answers(
    job: WantedJob, submitted: Submitted, context: AppContext, back: Back = None
) -> Response | None:
    """None when the profile has changed since the person was asked, and nothing is saved."""
    try:
        counts_for_all = await answer_questions(
            job,
            AnswersGiven(
                submitted.answers,
                datetime.now(UTC).date(),
                submitted.profile_version,
                submitted.for_all_jobs,
            ),
            database=context.database,
            company_limit=context.settings.company_limit,
        )
    except ProfileChangedError:
        return None
    except ApplicationSentError:
        return said_at(job.posting_id, "settled", back)
    return said_at(job.posting_id, "saved" if counts_for_all else "saved_only_here", back)


async def list_fields(user: CurrentSession, context: AppContext) -> dict[str, object]:
    account_id, database = user.account.id, context.database
    applications = await list_applications(account_id, database=database)
    emails = await list_emails(account_id, database=database)
    return {
        "groups": grouped(applications, surroundings_of(context)),
        "emails_waiting": waiting_emails(emails.emails),
        "emails_path": EMAILS_PATH,
    }


@router.get(APPLICATIONS_PATH)
async def show_applications(request: Request, context: Context, user: CurrentSession) -> Response:
    fields = await list_fields(user, context)
    return templates.TemplateResponse(
        request,
        "applications.html",
        {**fields, "list_path": LIST_PATH, "insights_path": INSIGHTS_PATH},
    )


@router.get(LIST_PATH)
async def show_list(request: Request, context: Context, user: CurrentSession) -> Response:
    fields = await list_fields(user, context)
    return templates.TemplateResponse(request, "partials/application_groups.html", fields)


@router.get(APPLICATION_PATH)
async def show_application(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    said: str | None = None,
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    return application_response(request, page_of(view, context), said=said)


@router.get(NEWS_PATH)
async def show_application_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    query: Annotated[NewsQuery, Query()],
) -> Response:
    """Shows the page as it is now, but takes nothing away that the person may be filling in."""
    view = await read_application(user.account.id, job_id, database=context.database)
    page = page_of(view, context)
    if page.version == query.seen:
        return Response(status_code=204)
    if query.typing:
        return templates.TemplateResponse(request, "partials/application_news.html", {"page": page})
    return templates.TemplateResponse(
        request,
        "partials/application_body.html",
        fields_of(page),
        headers={"HX-Retarget": "#application-body", "HX-Reswap": "outerHTML"},
    )


def _beside_the_others(page: ApplicationPage, submitted: Submitted) -> tuple[QuestionField, ...]:
    """What was entered, and as before what the form did not ask for. While the application is
    prepared again it asks for nothing, and what was entered is still not lost."""
    entered = {one.question.id: one for one in submitted.fields}
    beside = tuple(entered.get(one.question.id, one) for one in page.fields)
    return beside or submitted.fields


def _as_it_was_seen(page: ApplicationPage, submitted: Submitted) -> ApplicationPage:
    """A mistake is named first. That the profile has changed is still to be said after it."""
    return replace(page, profile_version=submitted.profile_version)


@router.post(APPLICATION_PATH)
async def save_answers(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    back: Back = None,
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    page = page_of(view, context)
    if not page.can_change:
        return said_at(job_id, "settled", back)
    form = await request.form()
    asked = [
        one
        for one in view.questions
        if isinstance(one.outcome, ForThePerson)
        and can_be_entered(one.question)
        and form.get(ONLY, one.question.id) == one.question.id
    ]
    if not asked:
        return said_at(job_id, "answered_before", back)
    submitted = read_submitted(asked, form, all_at_once=True)
    fields = _beside_the_others(page, submitted)
    if submitted.errors:
        return application_response(request, _as_it_was_seen(page, submitted), fields=fields)
    if not submitted.answers:
        return said_at(job_id, "nothing", back)
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    return await keep_answers(job, submitted, context, back) or application_response(
        request, page, fields=fields, said=PROFILE_CHANGED
    )


@router.get(CHANGE_PATH)
async def show_change(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob, question: str
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    return change_response(
        request, page_of(view, context), filled_field(asked_about(view, question))
    )


@router.post(CHANGE_PATH)
async def save_change(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob, question: str
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    page = page_of(view, context)
    asked = asked_about(view, question)
    if not page.can_change:
        return said_at(job_id, "settled")
    submitted = read_submitted([asked], await request.form(), all_at_once=False)
    if submitted.errors:
        return change_response(request, _as_it_was_seen(page, submitted), submitted.fields[0])
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    return await keep_answers(job, submitted, context) or change_response(
        request, page, submitted.fields[0], said=PROFILE_CHANGED
    )
