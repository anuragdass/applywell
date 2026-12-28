from dataclasses import dataclass
from datetime import timedelta

import httpx2
from redis.asyncio import Redis
from starlette.requests import HTTPConnection

from applywell.clients.personal_mail import PersonalMail
from applywell.clients.redis_client import create_redis
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.events import EVENTS_CHANNEL, HEARTBEAT_CHANNEL
from applywell.db.listener import Listener
from applywell.schemas.accounts import LiveSession
from applywell.services.account_links import AccountLinks
from applywell.services.accounts import AccountService
from applywell.services.address_change import AddressChange
from applywell.services.connected_mailboxes import ConnectedMailboxes
from applywell.services.csrf import CsrfSigner
from applywell.services.known_devices import KnownDevices
from applywell.services.push_alerts import PushAlerts
from applywell.services.rate_limit import AttemptLimits
from applywell.services.secret_storage import SecretStorage
from applywell.web.live.broker import Broker
from applywell.web.live.feed import EventFeed
from applywell.web.live.presence import WorkerPresence

WEB_APPLICATION_NAME = "applywell-web"
VIEWERS_APPLICATION_NAME = "applywell-web-viewers"
LISTENER_APPLICATION_NAME = "applywell-web-listener"


@dataclass(frozen=True)
class AppContext:
    settings: Settings
    database: Database
    accounts: AccountService
    links: AccountLinks
    address_change: AddressChange
    mailboxes: ConnectedMailboxes
    csrf: CsrfSigner
    known_devices: KnownDevices
    redis: Redis
    viewers: Redis
    """Has a connection for each person who looks at a page in the browser."""
    attempt_limits: AttemptLimits
    broker: Broker
    presence: WorkerPresence
    listener: Listener
    alerts: PushAlerts


def build_context(settings: Settings) -> AppContext:
    database = Database(
        settings, WEB_APPLICATION_NAME, settings.db_pool_size, settings.db_max_overflow
    )
    accounts = AccountService(
        database,
        timedelta(seconds=settings.session_lifetime_seconds),
        open_sign_up=settings.open_sign_up,
        confirmed_addresses_only=settings.confirms_addresses,
    )
    redis = create_redis(settings, WEB_APPLICATION_NAME)
    broker = Broker(settings.live_queue_size)
    presence = WorkerPresence(
        settings.heartbeat_timeout_seconds,
        on_change=lambda: broker.publish_to_everyone("worker"),
    )
    return AppContext(
        settings=settings,
        database=database,
        accounts=accounts,
        links=AccountLinks(database, accounts),
        address_change=AddressChange(
            database, accounts, confirmed_addresses_only=settings.confirms_addresses
        ),
        mailboxes=ConnectedMailboxes(
            database,
            accounts,
            SecretStorage(settings.encryption_keys),
            PersonalMail(settings.smtp_timeout_seconds),
        ),
        csrf=CsrfSigner(settings.secret_key),
        known_devices=KnownDevices(settings.secret_key),
        redis=redis,
        viewers=create_redis(
            settings, VIEWERS_APPLICATION_NAME, max_connections=settings.live_viewers_at_once
        ),
        attempt_limits=AttemptLimits(redis, settings),
        broker=broker,
        presence=presence,
        listener=Listener(
            settings,
            LISTENER_APPLICATION_NAME,
            (EVENTS_CHANNEL, HEARTBEAT_CHANNEL),
            EventFeed(database, broker, presence),
        ),
        alerts=PushAlerts(database, httpx2.AsyncHTTPTransport(), settings),
    )


def get_context(connection: HTTPConnection) -> AppContext:
    context = connection.app.state.context
    if not isinstance(context, AppContext):
        raise TypeError("The application context is not initialised")
    return context


def find_user_session(connection: HTTPConnection) -> LiveSession | None:
    session = getattr(connection.state, "user_session", None)
    return session if isinstance(session, LiveSession) else None
