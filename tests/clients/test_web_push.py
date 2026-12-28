import asyncio
import logging
import time

import httpx2
import pytest

from applywell.clients.web_push import (
    SIGNATURE_SECONDS,
    PushError,
    PushGoneError,
    PushLaterError,
    PushRefusedError,
    PushSender,
    send_push,
)
from applywell.schemas.push import PushMessage, VapidKeys, new_vapid_private_key, vapid_keys
from tests.push_service import ENDPOINT, Browser, PushService, signed_claims

MESSAGE = PushMessage(
    title="A title", body="Words with an accent: café", topic="test", path="/settings"
)


@pytest.fixture
def keys() -> VapidKeys:
    return vapid_keys(new_vapid_private_key())


async def send(
    transport: httpx2.AsyncBaseTransport, browser: Browser, keys: VapidKeys, seconds: float = 5
) -> None:
    await send_push(
        transport,
        browser.subscription,
        MESSAGE,
        PushSender(keys=keys, contact_email="owner@example.com", timeout_seconds=seconds),
        ttl_seconds=60,
    )


async def test_the_browser_can_read_what_arrives_and_knows_who_sent_it(keys: VapidKeys) -> None:
    browser, service = Browser(), PushService()

    await send(service, browser, keys)

    (request,) = service.received
    assert (request.method, str(request.url)) == ("POST", ENDPOINT)
    assert request.headers["ttl"] == "60"
    assert request.headers["content-encoding"] == "aes128gcm"
    assert browser.read(request) == MESSAGE
    claims = signed_claims(request, keys.server_key)
    assert claims["sub"] == "mailto:owner@example.com"
    expires = claims["exp"]
    assert isinstance(expires, int)
    assert time.time() < expires <= time.time() + 24 * 60 * 60
    assert b"caf" not in request.content


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (404, PushGoneError),
        (410, PushGoneError),
        (400, PushRefusedError),
        (401, PushRefusedError),
        (403, PushRefusedError),
        (413, PushRefusedError),
        (429, PushLaterError),
        (500, PushLaterError),
        (503, PushLaterError),
    ],
)
async def test_each_refusal_has_its_own_kind(
    keys: VapidKeys, status: int, error: type[PushError]
) -> None:
    service = PushService()
    service.status = status

    with pytest.raises(error, match=f"status {status}") as raised:
        await send(service, Browser(), keys)

    assert "secret" not in str(raised.value)


async def test_the_wait_the_service_asks_for_is_kept(keys: VapidKeys) -> None:
    service = PushService()
    service.status, service.headers = 429, {"Retry-After": "120"}

    with pytest.raises(PushLaterError) as raised:
        await send(service, Browser(), keys)

    assert raised.value.retry_after_seconds == 120


async def test_a_redirect_is_not_followed(keys: VapidKeys) -> None:
    service = PushService()
    service.status, service.headers = 307, {"Location": "http://127.0.0.1/inside"}

    with pytest.raises(PushRefusedError):
        await send(service, Browser(), keys)

    assert len(service.received) == 1


@pytest.mark.parametrize(
    "failure",
    [
        lambda: httpx2.ConnectError(f"no route to {ENDPOINT}"),
        lambda: httpx2.ReadTimeout(f"slow: {ENDPOINT}"),
    ],
)
async def test_a_service_that_is_down_is_tried_later_without_naming_the_address(
    keys: VapidKeys, failure: type[Exception], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    service = PushService()
    service.failure = failure

    with pytest.raises(PushLaterError) as raised:
        await send(service, Browser(), keys)

    assert raised.value.__context__ is None or raised.value.__suppress_context__
    assert "secret-capability" not in str(raised.value) + caplog.text


async def test_a_service_that_never_answers_is_given_up_on(keys: VapidKeys) -> None:
    class Silent(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    with pytest.raises(PushLaterError, match="did not answer in time"):
        await send(Silent(), Browser(), keys, seconds=0.2)


async def test_a_real_connection_sends_no_address_to_the_log(
    keys: VapidKeys, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 201 Created\r\ncontent-length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    class ToTheFakeService(httpx2.AsyncHTTPTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)
            return await super().handle_async_request(request)

    async with server, ToTheFakeService() as transport:
        await send(transport, Browser(), keys)

    assert "secret-capability" not in caplog.text


def authorization(service: PushService) -> list[str]:
    return [request.headers["authorization"] for request in service.received]


async def test_one_signature_is_used_for_an_hour_and_only_for_its_service(
    keys: VapidKeys, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_800_000_000.0
    monkeypatch.setattr(time, "time", lambda: now)
    service, sender = PushService(), PushSender(keys, "owner@example.com", timeout_seconds=5)
    mozilla = Browser(endpoint="https://updates.push.services.mozilla.com/wpush/v2/one")

    async def send_to(browser: Browser) -> None:
        await send_push(service, browser.subscription, MESSAGE, sender, ttl_seconds=60)

    await send_to(Browser())
    await send_to(mozilla)
    now += SIGNATURE_SECONDS - 1
    await send_to(Browser())
    now += 1
    await send_to(Browser())

    first, other, again, renewed = authorization(service)
    assert first == again
    assert len({first, other, renewed}) == 3
