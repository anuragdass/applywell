from typing import Annotated, Final

from fastapi import APIRouter, Form
from starlette.responses import RedirectResponse, Response

from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.services.applications import (
    approve_application,
    forget_applied_by_hand,
    record_applied_by_hand,
    settle_unconfirmed,
    withdraw_approval,
)
from applywell.web.application_paths import APPLICATION_PATH, LIVE_PATH
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.routes.applications import said_at
from applywell.web.routes.jobs import RequestedJob
from applywell.web.sending_view import SendingForm

SENDING_PATH: Final = f"{APPLICATION_PATH}/sending"

router = APIRouter()


async def do_as_told(job: WantedJob, form: SendingForm, database: Database) -> bool:
    """False when the application is no longer as the person saw it."""
    match form.action:
        case "approve" | "finish":
            attended = form.action == "finish"
            return await approve_application(
                job, seen=form.seen, attended=attended, database=database
            )
        case "withdraw":
            return await withdraw_approval(job, database=database)
        case "arrived" | "not_arrived":
            arrived = form.action == "arrived"
            return await settle_unconfirmed(job, arrived=arrived, database=database)
        case "by_hand":
            return await record_applied_by_hand(job, database=database)
        case "not_by_hand":
            return await forget_applied_by_hand(job, database=database)


@router.post(SENDING_PATH)
async def decide_on_sending(
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    form: Annotated[SendingForm, Form()],
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    done = await do_as_told(job, form, context.database)
    if done and form.action == "finish":
        return RedirectResponse(LIVE_PATH.format(job_id=job_id), status_code=303)
    return said_at(job_id, form.action if done else "changed")
