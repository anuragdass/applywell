"""Tells a person in their browsers that applications wait for their answers."""

import logging
from collections.abc import Sequence
from uuid import UUID

from applywell.clients.web_push import PushError, PushGoneError, PushLaterError
from applywell.config import Settings
from applywell.db.applications import list_wanted
from applywell.db.connection import Database
from applywell.db.waiting_alerts import (
    AlertClaim,
    claim_alert,
    end_alert,
    end_sent_alert,
    put_back_alert,
)
from applywell.schemas.push import PushMessage
from applywell.services.push_alerts import AlertsNotOnError, OtherKeysError, PushAlerts

APPLICATIONS_PATH = "/applications"

logger = logging.getLogger(__name__)


async def send_question_alert(
    subscription_id: UUID, *, alerts: PushAlerts, database: Database, settings: Settings
) -> None:
    async with database.unit_of_work() as session:
        claim = await claim_alert(session, subscription_id, settings.alert_lease_seconds)
        if claim is None:
            return
        waiting = [
            one.posting_id
            for one in await list_wanted(session, claim.account_id)
            if one.still_open and one.state == "needs_you"
        ]
    keys = await alerts.keys()
    if not waiting or keys is None or _is_tried_too_often(claim, settings):
        await _end(claim, database)
        return
    try:
        await alerts.send(
            claim.account_id,
            keys,
            subscription_id,
            question_alert(waiting),
            lifetime_seconds=settings.alert_lifetime_seconds,
        )
    except AlertsNotOnError, OtherKeysError, PushGoneError:
        await _end(claim, database)
    except PushError as error:
        await _after(error, claim, database, settings)
    else:
        async with database.unit_of_work() as session:
            await end_sent_alert(session, claim, spacing_seconds=settings.alert_spacing_seconds)


def question_alert(waiting: Sequence[UUID]) -> PushMessage:
    """Names no employer: whoever stands beside the screen can read it."""
    if len(waiting) == 1:
        return PushMessage(
            title="An application needs your answers",
            body="Press to see its questions.",
            topic="questions",
            path=f"{APPLICATIONS_PATH}/{waiting[0]}",
        )
    return PushMessage(
        title=f"{len(waiting)} applications need your answers",
        body="Press to see their questions.",
        topic="questions",
        path=APPLICATIONS_PATH,
    )


def _is_tried_too_often(claim: AlertClaim, settings: Settings) -> bool:
    if claim.attempt <= settings.alert_max_attempts:
        return False
    logger.warning("An alert is given up: its sending never finished")
    return True


async def _after(
    error: PushError, claim: AlertClaim, database: Database, settings: Settings
) -> None:
    logger.warning("An alert was not sent: %s", error)
    if not isinstance(error, PushLaterError) or claim.attempt >= settings.alert_max_attempts:
        await _end(claim, database)
        return
    grown = settings.alert_retry_seconds * 2 ** (claim.attempt - 1)
    async with database.unit_of_work() as session:
        await put_back_alert(session, claim, max(grown, error.retry_after_seconds or 0))


async def _end(claim: AlertClaim, database: Database) -> None:
    async with database.unit_of_work() as session:
        await end_alert(session, claim)
