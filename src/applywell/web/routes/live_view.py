from collections.abc import AsyncGenerator
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict, Json
from starlette.responses import RedirectResponse, Response

from applywell.clients.live_channel import LiveChannel, LiveChannelError
from applywell.db.agent_state import get_agent_state
from applywell.schemas.applications import WantedJob
from applywell.schemas.live_view import HandMoves, PageFrame
from applywell.services.application_standing import Standing, standing_of
from applywell.services.applications import find_attended_submission, read_application
from applywell.web.application_paths import APPLICATION_PATH, LIVE_PATH
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.live.page_view import frames_until_the_session_ends
from applywell.web.routes.applications import page_of
from applywell.web.routes.events import session_has_ended
from applywell.web.routes.jobs import RequestedJob
from applywell.web.templating import templates

STATE_PATH: Final = f"{LIVE_PATH}/state"
VIEW_PATH: Final = f"{LIVE_PATH}/view"
HAND_PATH: Final = f"{LIVE_PATH}/hand"

router = APIRouter()


class HandForm(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    moves: Json[HandMoves]


async def require_attended(context: Context, user: CurrentSession, job_id: RequestedJob) -> UUID:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    submission_id = await find_attended_submission(job, database=context.database)
    if submission_id is None:
        raise HTTPException(status_code=404)
    return submission_id


Attended = Annotated[UUID, Depends(require_attended)]


async def open_view(
    request: Request, context: Context, user: CurrentSession, submission_id: Attended
) -> AsyncGenerator[AsyncGenerator[PageFrame]]:
    subscription = context.broker.subscribe(user.session)
    try:
        # A sign-out between the middleware's lookup and the subscription could not close it.
        if await session_has_ended(context, request):
            raise HTTPException(status_code=401)
        async with LiveChannel(context.viewers, submission_id).view() as view:
            yield frames_until_the_session_ends(view, subscription, user.session.expires_at)
    except LiveChannelError:
        raise HTTPException(status_code=503) from None
    finally:
        context.broker.unsubscribe(subscription)


async def _fields(context: AppContext, account_id: UUID, job_id: UUID) -> dict[str, object] | None:
    """None when there is no page to show any more."""
    job = WantedJob(account_id=account_id, posting_id=job_id)
    if await find_attended_submission(job, database=context.database) is None:
        return None
    view = await read_application(account_id, job_id, database=context.database)
    async with context.database.unit_of_work() as session:
        agent = await get_agent_state(session, account_id)
    return {
        "page": page_of(view, context),
        "paused": agent.paused,
        "on_its_way": view.wanted.submission == "sending",
        "looked_at_again": standing_of(view.wanted) is Standing.PREPARING,
    }


@router.get(LIVE_PATH)
async def show_live_view(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    fields = await _fields(context, user.account.id, job_id)
    if fields is None:
        return RedirectResponse(APPLICATION_PATH.format(job_id=job_id), status_code=303)
    settings = context.settings
    times = {
        "live_path": LIVE_PATH.format(job_id=job_id),
        "stays_open": _minutes(settings.live_view_open_seconds),
        "stays_unseen": _minutes(settings.live_view_absence_seconds),
    }
    return templates.TemplateResponse(request, "live.html", fields | times)


@router.get(STATE_PATH)
async def show_live_state(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    """What became of the application is told on its own page."""
    fields = await _fields(context, user.account.id, job_id)
    if fields is None:
        location = APPLICATION_PATH.format(job_id=job_id)
        return Response(status_code=204, headers={"HX-Redirect": location})
    return templates.TemplateResponse(request, "partials/live_state.html", fields)


@router.get(VIEW_PATH, response_class=EventSourceResponse)
async def stream_view(
    frames: Annotated[AsyncGenerator[PageFrame], Depends(open_view)],
) -> AsyncGenerator[ServerSentEvent]:
    async for frame in frames:
        yield ServerSentEvent(event="frame", raw_data=frame.model_dump_json())


@router.post(HAND_PATH)
async def pass_on_the_hand(
    context: Context, submission_id: Attended, form: Annotated[HandForm, Form()]
) -> Response:
    try:
        reached = await LiveChannel(context.redis, submission_id).act(form.moves)
    except LiveChannelError:
        raise HTTPException(status_code=503) from None
    return Response(status_code=204 if reached else 409)


def _minutes(seconds: float) -> str:
    whole = max(1, int(seconds // 60))
    return "1 minute" if whole == 1 else f"{whole} minutes"
