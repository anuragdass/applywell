"""Sends the emails about an account that wait in the database."""

import logging
from datetime import timedelta
from typing import Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from applywell import PRODUCT_NAME
from applywell.clients.mail import MailClient, MailError, MailTemporaryError
from applywell.config import Settings
from applywell.db.account_emails import (
    claim_account_email,
    end_email,
    end_sent_email,
    give_up_email,
    postpone_email,
    put_back_email,
)
from applywell.db.account_links import create_link
from applywell.db.alert_mailboxes import read_last_alert_email, record_alert_email
from applywell.db.applications import record_news
from applywell.db.connection import Database
from applywell.schemas.account_emails import (
    AccountEmailClaim,
    AccountEmailKind,
    LinkPurpose,
    NewLink,
)
from applywell.schemas.mail import OutgoingMessage
from applywell.schemas.push import PushMessage
from applywell.services.account_paths import (
    ALERTS_PATH,
    FORGOTTEN_PATH,
    LINK_PATHS,
    LOGIN_PATH,
)
from applywell.services.secret_tokens import new_secret_token
from applywell.services.time_in_words import wait_in_words
from applywell.services.waiting_alerts import News, read_news

CONFIRMATION = """\
Welcome to {product}.

Open this link and enter your password to confirm your email address:

{link}

The link works for {lifetime}. If you did not create an account, you can ignore this email.
"""
RESET = """\
Someone asked to choose a new password for your {product} account.

Open this link to choose it:

{link}

The link works once, for {lifetime}. If it was not you, you can ignore this email. Your password
stays as it is.
"""
CHANGE = """\
Someone asked to use this email address for their {product} account.

Open this link and enter your password to confirm it:

{link}

The link works once, for {lifetime}. If it was not you, you can ignore this email.
"""
CHANGED = """\
Your {product} account has a new email address. You sign in with that one now, and emails no longer
come here.

If it was not you, someone knows your password. Tell whoever runs {product} at once.
"""
ALREADY_REGISTERED = """\
Someone tried to use this email address for a {product} account. It already has one.

Sign in: {sign_in}
If you forgot your password: {forgotten}

If it was not you, you can ignore this email. Nothing has changed.
"""
APPLICATIONS_WAIT = """\
{title}.

Open it here: {link}

You get this email because you asked for alerts by email. Turn them off here: {settings}
"""

SUBJECTS: dict[AccountEmailKind, str] = {
    "confirm_address": f"Confirm your email address for {PRODUCT_NAME}",
    "reset_password": f"Choose a new {PRODUCT_NAME} password",
    "change_address": f"Confirm your new email address for {PRODUCT_NAME}",
    "address_changed": f"Your {PRODUCT_NAME} email address was changed",
    "already_registered": f"You already have an account on {PRODUCT_NAME}",
}
LINK_EMAILS: dict[LinkPurpose, str] = {
    "confirm_address": CONFIRMATION,
    "reset_password": RESET,
    "change_address": CHANGE,
}

logger = logging.getLogger(__name__)


async def new_link(
    session: AsyncSession,
    account_id: UUID,
    purpose: LinkPurpose,
    settings: Settings,
    new_email: str | None = None,
) -> str:
    token = new_secret_token()
    lifetime = timedelta(seconds=_lifetime_seconds(purpose, settings))
    await create_link(
        session,
        NewLink(
            account_id=account_id,
            purpose=purpose,
            token_hash=token.token_hash,
            lifetime=lifetime,
            new_email=new_email,
        ),
    )
    return f"{settings.public_url}{LINK_PATHS[purpose]}?link={token.token.get_secret_value()}"


async def send_account_email(
    email_id: UUID, *, mail: MailClient, database: Database, settings: Settings
) -> None:
    """Each attempt has a link of its own, since one that seemed to fail may still have arrived."""
    async with database.unit_of_work() as session:
        claim = await claim_account_email(session, email_id, settings.account_email_lease_seconds)
        if claim is None:
            return
        if claim.attempt > settings.account_email_max_attempts:
            logger.warning("An account email is given up: its sending never finished")
            await give_up_email(session, claim)
            return
        try:
            news = await _news(session, claim)
            if news == "not_yet":
                await postpone_email(session, claim, settings.alert_gather_seconds)
                return
            message = await _message(session, claim, news, settings)
            if message is None:
                await end_email(session, claim)
                return
        except ValidationError:
            logger.warning("An account email was not sent: its address cannot receive email")
            await give_up_email(session, claim)
            return
    try:
        await mail.send(message)
    except MailError as error:
        logger.warning("An account email was not sent: %s", error)
        await _after(error, claim, database, settings)
    else:
        async with database.unit_of_work() as session:
            if news is not None:
                await record_news(session, claim.account_id, news.left_out)
                await record_alert_email(
                    session,
                    claim,
                    was_all=not news.left_out,
                    spacing_seconds=settings.alert_spacing_seconds,
                )
            await end_sent_email(session, claim)


async def _news(
    session: AsyncSession, claim: AccountEmailClaim
) -> News | Literal["not_yet"] | None:
    if claim.kind != "applications_wait":
        return None
    last = await read_last_alert_email(session, claim.account_id)
    return await read_news(session, claim.account_id, since=last)


async def _message(
    session: AsyncSession, claim: AccountEmailClaim, news: News | None, settings: Settings
) -> OutgoingMessage | None:
    """None when nothing waits any more for the person who would be told so."""
    if claim.kind == "applications_wait":
        return None if news is None else _applications_wait(claim, news.message, settings)
    if claim.kind == "already_registered":
        text = ALREADY_REGISTERED.format(
            product=PRODUCT_NAME,
            sign_in=f"{settings.public_url}{LOGIN_PATH}",
            forgotten=f"{settings.public_url}{FORGOTTEN_PATH}",
        )
    elif claim.kind == "address_changed":
        text = CHANGED.format(product=PRODUCT_NAME)
    else:
        new_email = claim.recipient if claim.kind == "change_address" else None
        text = LINK_EMAILS[claim.kind].format(
            product=PRODUCT_NAME,
            link=await new_link(session, claim.account_id, claim.kind, settings, new_email),
            lifetime=wait_in_words(_lifetime_seconds(claim.kind, settings)),
        )
    return OutgoingMessage(recipient=claim.recipient, subject=SUBJECTS[claim.kind], text=text)


def _applications_wait(
    claim: AccountEmailClaim, alert: PushMessage, settings: Settings
) -> OutgoingMessage:
    text = APPLICATIONS_WAIT.format(
        title=alert.title,
        link=f"{settings.public_url}{alert.path}",
        settings=f"{settings.public_url}{ALERTS_PATH}",
    )
    return OutgoingMessage(recipient=claim.recipient, subject=alert.title, text=text)


def _lifetime_seconds(purpose: LinkPurpose, settings: Settings) -> int:
    if purpose != "reset_password":
        return settings.confirm_link_lifetime_seconds
    return settings.reset_link_lifetime_seconds


async def _after(
    error: MailError, claim: AccountEmailClaim, database: Database, settings: Settings
) -> None:
    if (
        not isinstance(error, MailTemporaryError)
        or claim.attempt >= settings.account_email_max_attempts
    ):
        await _give_up(claim, database)
        return
    delay = settings.account_email_retry_seconds * 2 ** (claim.attempt - 1)
    async with database.unit_of_work() as session:
        await put_back_email(session, claim, delay)


async def _give_up(claim: AccountEmailClaim, database: Database) -> None:
    async with database.unit_of_work() as session:
        await give_up_email(session, claim)
