from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from starlette.responses import RedirectResponse, Response

from applywell.schemas.application_answers import ForThePerson
from applywell.schemas.applications import WantedJob
from applywell.services.applications import (
    ApplicationView,
    SettledView,
    answer_questions,
    list_applications,
    read_application,
)
from applywell.web.application_form import (
    QuestionField,
    can_be_entered,
    filled_field,
    read_submitted,
)
from applywell.web.application_view import (
    APPLICATIONS_PATH,
    ApplicationPage,
    Standing,
    application_page,
    grouped,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.routes.jobs import RequestedJob
from applywell.web.templating import templates

LIST_PATH: Final = f"{APPLICATIONS_PATH}/list"
APPLICATION_PATH: Final = f"{APPLICATIONS_PATH}/{{job_id}}"
CHANGE_PATH: Final = f"{APPLICATION_PATH}/change"
NEWS_PATH: Final = f"{APPLICATION_PATH}/news"
SAVED: Final = "Your answers are saved."
NOTHING_ENTERED: Final = "Nothing was filled in, so nothing was saved."
SETTLED_MEANWHILE: Final = "Nothing was saved, because these questions are no longer open."

router = APIRouter()


class NewsQuery(BaseModel):
    seen: str
    typing: bool = False


def page_of(view: ApplicationView) -> ApplicationPage:
    return application_page(view, CHANGE_PATH.format(job_id=view.wanted.posting_id))


def saved_at(page: ApplicationPage, said: str = "saved") -> Response:
    return RedirectResponse(f"{page.path}?said={said}", status_code=303)


_SAID: Final = {"saved": SAVED, "nothing": NOTHING_ENTERED, "settled": SETTLED_MEANWHILE}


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
        "errors": {one.name: one.errors for one in shown if one.errors},
        "said": _SAID.get(said) if said else None,
        "news_path": f"{page.path}/news",
    }


def asked_about(view: ApplicationView, question_id: str) -> SettledView:
    for one in view.questions:
        if one.question.id == question_id and can_be_entered(one.question):
            return one
    raise HTTPException(status_code=404)


def change_response(request: Request, page: ApplicationPage, entered: QuestionField) -> Response:
    errors = {entered.name: entered.errors} if entered.errors else {}
    return templates.TemplateResponse(
        request,
        "application_change.html",
        {"page": page, "field": entered, "errors": errors, "action": str(request.url.path)},
        status_code=422 if errors else 200,
    )


@router.get(APPLICATIONS_PATH)
async def show_applications(request: Request, context: Context, user: CurrentSession) -> Response:
    applications = await list_applications(user.account.id, database=context.database)
    return templates.TemplateResponse(
        request, "applications.html", {"groups": grouped(applications), "list_path": LIST_PATH}
    )


@router.get(LIST_PATH)
async def show_list(request: Request, context: Context, user: CurrentSession) -> Response:
    applications = await list_applications(user.account.id, database=context.database)
    return templates.TemplateResponse(
        request, "partials/application_groups.html", {"groups": grouped(applications)}
    )


@router.get(APPLICATION_PATH)
async def show_application(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    said: str | None = None,
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    return application_response(request, page_of(view), said=said)


@router.get(NEWS_PATH)
async def show_application_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    query: Annotated[NewsQuery, Query()],
) -> Response:
    """Shows the page as it is now, but takes nothing away that the person may be filling in."""
    page = page_of(await read_application(user.account.id, job_id, database=context.database))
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


@router.post(APPLICATION_PATH)
async def save_answers(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    page = page_of(view)
    asked = [
        one
        for one in view.questions
        if isinstance(one.outcome, ForThePerson) and can_be_entered(one.question)
    ]
    if page.standing is not Standing.NEEDS_YOU or not asked:
        return saved_at(page, "settled")
    submitted = read_submitted(asked, await request.form(), all_at_once=True)
    if submitted.errors:
        return application_response(request, page, fields=submitted.fields)
    if not submitted.answers:
        return saved_at(page, "nothing")
    await answer_questions(
        WantedJob(account_id=user.account.id, posting_id=job_id),
        submitted.answers,
        for_all_jobs=submitted.for_all_jobs,
        database=context.database,
    )
    return saved_at(page)


@router.get(CHANGE_PATH)
async def show_change(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob, question: str
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    return change_response(request, page_of(view), filled_field(asked_about(view, question)))


@router.post(CHANGE_PATH)
async def save_change(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob, question: str
) -> Response:
    view = await read_application(user.account.id, job_id, database=context.database)
    page = page_of(view)
    asked = asked_about(view, question)
    if page.standing in (Standing.STUCK, Standing.CLOSED):
        return saved_at(page, "settled")
    submitted = read_submitted([asked], await request.form(), all_at_once=False)
    if submitted.errors:
        return change_response(request, page, submitted.fields[0])
    await answer_questions(
        WantedJob(account_id=user.account.id, posting_id=job_id),
        submitted.answers,
        for_all_jobs=submitted.for_all_jobs,
        database=context.database,
    )
    return saved_at(page)
