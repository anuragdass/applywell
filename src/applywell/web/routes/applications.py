from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Final, Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from starlette.datastructures import FormData
from starlette.responses import RedirectResponse, Response

from applywell.schemas.application_answers import Answered, ForThePerson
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
    question_words,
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
from applywell.web.saved_words import ANSWERED_BEFORE, PROFILE_CHANGED, said_words
from applywell.web.templating import templates

type Back = Literal["home"] | None
"""The page the question was answered on, when it is not the application's own."""
HOME_PATH: Final = "/"
LIST_PATH: Final = f"{APPLICATIONS_PATH}/list"
CHANGE_PATH: Final = f"{APPLICATION_PATH}/change"
NEWS_PATH: Final = f"{APPLICATION_PATH}/news"

_SAVE_FIRST: Final = "Save your answers first, because showing it now clears what you have typed."

router = APIRouter()


class NewsQuery(BaseModel):
    seen: str
    typing: bool = False


class SaidQuery(BaseModel):
    """What the last action did, for a browser that was sent back to a page."""

    said: str | None = None
    job: UUID | None = None
    question: tuple[str, ...] = ()
    """Those that had been answered elsewhere before."""


def surroundings_of(context: AppContext) -> Surroundings:
    return Surroundings(now=datetime.now(UTC), per_day=context.settings.applications_per_day)


def page_of(view: ApplicationView, context: AppContext) -> ApplicationPage:
    change_path = CHANGE_PATH.format(job_id=view.wanted.posting_id)
    return application_page(view, change_path, surroundings_of(context))


def said_at(
    job_id: UUID, said: str, back: Back = None, answered_before: Sequence[SettledView] = ()
) -> Response:
    at_home = back == "home"
    path = HOME_PATH if at_home else APPLICATION_PATH.format(job_id=job_id)
    query = [("said", said)]
    if answered_before and at_home:
        query.append(("job", str(job_id)))
    query.extend(("question", one.question.id) for one in answered_before)
    return RedirectResponse(f"{path}?{urlencode(query)}", status_code=303)


def labels_of(view: ApplicationView, question_ids: Sequence[str]) -> list[str]:
    return [
        question_words(one.question) for one in view.questions if one.question.id in question_ids
    ]


def application_response(
    request: Request,
    page: ApplicationPage,
    *,
    fields: tuple[QuestionField, ...] | None = None,
    said: str | None = None,
    refused: bool = False,
) -> Response:
    return templates.TemplateResponse(
        request,
        "application.html",
        fields_of(page, fields) | {"said": said, "refused": refused},
        status_code=422 if fields else 200,
    )


def fields_of(
    page: ApplicationPage, fields: tuple[QuestionField, ...] | None = None
) -> dict[str, object]:
    shown = page.fields if fields is None else fields
    return {
        "page": page,
        "fields": shown,
        "errors": errors_of(shown),
        "said": None,
        "refused": False,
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
            "said": said_words(said),
            "action": f"{request.url.path}?{request.url.query}",
        },
        status_code=422 if errors or said else 200,
    )


async def keep_answers(
    job: WantedJob,
    submitted: Submitted,
    context: AppContext,
    back: Back = None,
    answered_before: Sequence[SettledView] = (),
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
    said = "saved" if counts_for_all else "saved_only_here"
    return said_at(job.posting_id, said, back, answered_before)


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
    query: Annotated[SaidQuery, Query()],
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    said = said_words(query.said, labels_of(view, query.question))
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
        return templates.TemplateResponse(
            request, "partials/application_news.html", {"page": page, "advice": _SAVE_FIRST}
        )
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


def _asked_by(form: FormData, view: ApplicationView) -> list[SettledView]:
    """What the page asked, or some other page before it."""
    return [
        one
        for one in view.questions
        if can_be_entered(one.question) and form.get(ONLY, one.question.id) == one.question.id
    ]


def _answered_before(questions: Sequence[SettledView], form: FormData) -> list[SettledView]:
    """Those with another answer by now than the one that was entered."""
    entered = read_submitted(questions, form, all_at_once=True).answers
    return [
        one
        for one in questions
        if (answer := entered.get(one.question.id))
        and not (isinstance(one.outcome, Answered) and one.outcome.value == answer)
    ]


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
    questions = _asked_by(form, view)
    asked = [one for one in questions if isinstance(one.outcome, ForThePerson)]
    answered = [one for one in questions if one not in asked]
    if not asked:
        return said_at(job_id, ANSWERED_BEFORE, back, answered if back else ())
    before = _answered_before(answered, form)
    submitted = read_submitted(asked, form, all_at_once=True)
    fields = _beside_the_others(page, submitted)
    named = [question_words(one.question) for one in before]
    if submitted.errors:
        return application_response(
            request, _as_it_was_seen(page, submitted), fields=fields, said=said_words(None, named)
        )
    if not submitted.answers:
        return said_at(job_id, "nothing", back, before)
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    return await keep_answers(job, submitted, context, back, before) or application_response(
        request, page, fields=fields, said=said_words(PROFILE_CHANGED, named), refused=True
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
