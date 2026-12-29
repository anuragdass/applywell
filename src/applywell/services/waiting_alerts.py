"""Tells a person in their browsers that applications wait for them."""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.clients.web_push import PushError, PushGoneError, PushLaterError
from applywell.config import Settings
from applywell.db.applications import list_wanted, record_news
from applywell.db.connection import Database
from applywell.db.recruiter_emails import list_recruiter_emails
from applywell.db.waiting_alerts import (
    AlertClaim,
    claim_alert,
    end_alert,
    end_sent_alert,
    put_back_alert,
)
from applywell.schemas.applications import WantedApplication
from applywell.schemas.push import PushMessage
from applywell.schemas.recruiter_emails import WAITING_STATES, ListedEmail
from applywell.services.application_standing import Standing, last_known_standing
from applywell.services.push_alerts import AlertsNotOnError, OtherKeysError, PushAlerts

APPLICATIONS_PATH = "/applications"
EMAILS_PATH = f"{APPLICATIONS_PATH}/emails"


@dataclass(frozen=True)
class _Words:
    one: str
    many: str
    body: str


_WORDS: Final[Mapping[Standing, _Words]] = {
    Standing.NEEDS_YOU: _Words(
        "An application needs your answers",
        "applications need your answers",
        "Press to see the questions.",
    ),
    Standing.STOPPED: _Words(
        "An application could not be sent",
        "applications could not be sent",
        "Press to see what happened.",
    ),
    Standing.UNCONFIRMED: _Words(
        "An application may not have arrived",
        "applications may not have arrived",
        "Press to see what to look for.",
    ),
    Standing.READY: _Words(
        "An application waits for your approval",
        "applications wait for your approval",
        "Nothing is sent before you approve it.",
    ),
}


@dataclass(frozen=True)
class News:
    message: PushMessage
    left_out: tuple[UUID, ...]
    """The jobs whose applications have news too, which is less pressing or looked at again."""


logger = logging.getLogger(__name__)


async def send_waiting_alert(
    subscription_id: UUID, *, alerts: PushAlerts, database: Database, settings: Settings
) -> None:
    async with database.unit_of_work() as session:
        claim = await claim_alert(session, subscription_id, settings.alert_lease_seconds)
        if claim is None:
            return
        news = await read_news(session, claim.account_id, since=claim.alerted_at)
        if news == "not_yet":
            await put_back_alert(session, claim, settings.alert_gather_seconds, counts=False)
            return
    keys = await alerts.keys()
    if news is None or keys is None or _is_tried_too_often(claim, settings):
        await _end(claim, database)
        return
    try:
        await alerts.send(
            claim.account_id,
            keys,
            subscription_id,
            news.message,
            lifetime_seconds=settings.alert_lifetime_seconds,
        )
    except AlertsNotOnError, OtherKeysError, PushGoneError:
        await _end(claim, database)
    except PushError as error:
        await _after(error, claim, database, settings)
    else:
        async with database.unit_of_work() as session:
            await record_news(session, claim.account_id, news.left_out)
            await end_sent_alert(
                session,
                claim,
                was_all=not news.left_out,
                spacing_seconds=settings.alert_spacing_seconds,
            )


async def read_news(
    session: AsyncSession, account_id: UUID, *, since: datetime | None
) -> News | Literal["not_yet"] | None:
    """What came up since the person was last told. Not yet while the answers of all that did are
    looked at again, since what an application asks for then plans no other alert."""
    applications = [
        one
        for one in await list_wanted(session, account_id)
        if since is None or (one.news_at is not None and one.news_at >= since)
    ]
    message = waiting_alert(applications, await list_recruiter_emails(session, account_id))
    if message is None:
        return "not_yet" if any(map(_is_prepared, applications)) else None
    told = _most_pressing(applications)
    left_out = [
        one.posting_id
        for one in applications
        if one not in told
        and one.news_at is not None
        and (_is_prepared(one) or last_known_standing(one) in _WORDS)
    ]
    return News(message, tuple(left_out))


def waiting_alert(
    applications: Sequence[WantedApplication], emails: Sequence[ListedEmail] = ()
) -> PushMessage | None:
    """The most pressing thing. Names no employer: whoever stands beside the screen can read it.
    What is only looked at again still counts, since nothing is told a second time."""
    waiting = _most_pressing(applications)
    if not waiting:
        return _alert_of_emails([one for one in emails if one.state in WAITING_STATES])
    words = _WORDS[last_known_standing(waiting[0])]
    one = len(waiting) == 1
    return PushMessage(
        title=words.one if one else f"{len(waiting)} {words.many}",
        body=words.body,
        topic="applications",
        path=f"{APPLICATIONS_PATH}/{waiting[0].posting_id}" if one else APPLICATIONS_PATH,
    )


def _most_pressing(applications: Sequence[WantedApplication]) -> Sequence[WantedApplication]:
    for standing in _WORDS:
        waiting = [one for one in applications if last_known_standing(one) is standing]
        if waiting:
            return waiting
    return ()


def _is_prepared(application: WantedApplication) -> bool:
    return application.state == "preparing" and (
        last_known_standing(application) is Standing.PREPARING
    )


def _alert_of_emails(waiting: Sequence[ListedEmail]) -> PushMessage | None:
    if not waiting:
        return None
    one = len(waiting) == 1
    return PushMessage(
        title="An email to a recruiter waits for you"
        if one
        else f"{len(waiting)} emails to recruiters wait for you",
        body="Press to see it." if one else "Press to see them.",
        topic="applications",
        path=email_path(waiting[0].posting_id) if one else EMAILS_PATH,
    )


def email_path(posting_id: UUID) -> str:
    return f"{APPLICATIONS_PATH}/{posting_id}/email"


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
