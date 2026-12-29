import asyncio
import logging
from enum import Enum, auto
from uuid import UUID

import httpx2

from applywell.clients.web_push import (
    PushGoneError,
    PushLaterError,
    PushSender,
    PushSignatures,
    send_push,
)
from applywell.config import Settings
from applywell.db.alert_mailboxes import (
    has_alert_emails,
    turn_off_alert_emails,
    turn_on_alert_emails,
)
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.db.push_subscriptions import (
    StoredSubscription,
    delete_settled_subscription,
    delete_subscription,
    delete_subscription_of_others,
    find_subscription,
    keep_private_key,
    renew_subscription,
    save_subscription,
    stored_private_key,
)
from applywell.schemas.accounts import LiveSession
from applywell.schemas.push import (
    PushMessage,
    PushSubscription,
    VapidKeys,
    new_vapid_private_key,
    vapid_keys,
)
from applywell.services.account_paths import ALERTS_PATH
from applywell.services.accounts import SessionEndedError

SUBSCRIPTIONS_PER_ACCOUNT = 10
# A test alert is only of use to somebody who is waiting for it.
TEST_TTL_SECONDS = 60
# Google's service has answered "gone" about a subscription made under a second before.
NEW_SUBSCRIPTION_SECONDS = 10
# Push services want a contact address; local mode has no person to name to them.
LOCAL_CONTACT_EMAIL = "applywell@example.com"
TEST_ALERT = PushMessage(
    title="This is a test alert",
    body="Alerts work in this browser. Press to open Applywell.",
    topic="test",
    path=ALERTS_PATH,
)

logger = logging.getLogger(__name__)


class BrowserAlerts(Enum):
    ON = auto()
    OFF = auto()
    OTHER_KEYS = auto()


class AlertsNotOnError(Exception):
    def __init__(self) -> None:
        super().__init__("alerts are not on in this browser")


class OtherKeysError(Exception):
    def __init__(self) -> None:
        super().__init__("the subscription was made with other keys")


class PushAlerts:
    def __init__(
        self, database: Database, transport: httpx2.AsyncBaseTransport, settings: Settings
    ) -> None:
        self._database = database
        self._transport = transport
        self._settings = settings
        self._signatures = PushSignatures()

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def keys(self) -> VapidKeys | None:
        """None where alerts are not offered: production without keys of its own."""
        if self._settings.vapid_private_key is not None:
            return vapid_keys(self._settings.vapid_private_key.get_secret_value())
        if not self._settings.debug:
            return None
        async with self._database.unit_of_work() as session:
            private_key = await stored_private_key(session)
        return vapid_keys(private_key) if private_key else None

    async def make_local_keys(self, database_reached: asyncio.Event) -> None:
        """Local mode without keys of its own makes a pair once, as soon as it can be kept."""
        if self._settings.vapid_private_key is not None or not self._settings.debug:
            return
        while True:
            await database_reached.wait()
            try:
                async with self._database.unit_of_work() as session:
                    await keep_private_key(session, new_vapid_private_key())
                return
            except DATABASE_UNAVAILABLE as error:
                logger.warning("The keys for alerts are not made yet (%s)", type(error).__name__)
                await asyncio.sleep(self._settings.listener_backoff_initial_seconds)

    async def browser_state(
        self, account_id: UUID, keys: VapidKeys, browser: UUID
    ) -> BrowserAlerts:
        async with self._database.unit_of_work() as session:
            found = await find_subscription(session, account_id, browser)
        if found is None:
            return BrowserAlerts.OFF
        return BrowserAlerts.ON if found.server_key == keys.server_key else BrowserAlerts.OTHER_KEYS

    async def turn_on(
        self,
        signed_in: LiveSession,
        subscription: PushSubscription,
        keys: VapidKeys,
        browser: UUID,
    ) -> None:
        async with self._database.unit_of_work() as session:
            if not await save_subscription(
                session,
                signed_in.session,
                browser,
                StoredSubscription(subscription=subscription, server_key=keys.server_key),
                limit=SUBSCRIPTIONS_PER_ACCOUNT,
            ):
                raise SessionEndedError

    async def renew(
        self, account_id: UUID, subscription: PushSubscription, keys: VapidKeys, browser: UUID
    ) -> None:
        """Follows a browser that changed its subscription; it never turns alerts on."""
        async with self._database.unit_of_work() as session:
            stored = StoredSubscription(subscription=subscription, server_key=keys.server_key)
            await renew_subscription(session, account_id, browser, stored)

    async def are_emailed(self, account_id: UUID) -> bool:
        async with self._database.unit_of_work() as session:
            return await has_alert_emails(session, account_id)

    async def email_too(self, account_id: UUID) -> None:
        async with self._database.unit_of_work() as session:
            await turn_on_alert_emails(session, account_id)

    async def email_no_more(self, account_id: UUID) -> None:
        async with self._database.unit_of_work() as session:
            await turn_off_alert_emails(session, account_id)

    async def forget_browser(self, browser: UUID) -> None:
        async with self._database.unit_of_work() as session:
            await delete_subscription(session, browser)

    async def forget_other_accounts(self, browser: UUID, account_id: UUID) -> None:
        async with self._database.unit_of_work() as session:
            await delete_subscription_of_others(session, browser, account_id)

    async def send_test(self, account_id: UUID, keys: VapidKeys, browser: UUID | None) -> None:
        if browser is None:
            raise AlertsNotOnError
        try:
            await self.send(
                account_id, keys, browser, TEST_ALERT, lifetime_seconds=TEST_TTL_SECONDS
            )
        except OtherKeysError:
            await self.forget_browser(browser)
            raise

    async def send(
        self,
        account_id: UUID,
        keys: VapidKeys,
        browser: UUID,
        message: PushMessage,
        *,
        lifetime_seconds: int,
    ) -> None:
        """A subscription that the push service no longer knows is deleted."""
        async with self._database.unit_of_work() as session:
            found = await find_subscription(session, account_id, browser)
        if found is None:
            raise AlertsNotOnError
        if found.server_key != keys.server_key:
            raise OtherKeysError
        sender = PushSender(
            keys=keys,
            contact_email=self._settings.vapid_contact_email or LOCAL_CONTACT_EMAIL,
            timeout_seconds=self._settings.push_timeout_seconds,
            signatures=self._signatures,
        )
        try:
            await send_push(
                self._transport, found.subscription, message, sender, ttl_seconds=lifetime_seconds
            )
        except PushGoneError:
            async with self._database.unit_of_work() as session:
                removed = await delete_settled_subscription(
                    session, browser, NEW_SUBSCRIPTION_SECONDS
                )
            if not removed:
                problem = "the push service does not know the new subscription yet"
                raise PushLaterError(problem) from None
            raise
