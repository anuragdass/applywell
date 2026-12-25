import base64
import logging

import pytest

from tests.web.conftest import EMAIL, RunningApp, submit

WRONG_PASSWORD = "not the password"
ELSEWHERE = "127.0.0.2"


async def request_a_websocket(app: RunningApp, address: str) -> str:
    async with app.client(address) as client:
        response = await client.get(
            "/events",
            headers={
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": base64.b64encode(b"the sample nonce").decode(),
            },
        )
    return f"{response.status_code} {response.headers['location']}"


async def test_no_address_of_a_client_or_an_account_reaches_the_logs(
    app: RunningApp, caplog: pytest.LogCaptureFixture
) -> None:
    await app.create_account()

    with caplog.at_level(logging.DEBUG):
        await submit(app, password=WRONG_PASSWORD, address=ELSEWHERE)
        upgrade = await request_a_websocket(app, ELSEWHERE)

    assert upgrade == "303 /login"
    # The HTTP client of this test logs its own address, which no server does.
    served = [
        record.getMessage()
        for record in caplog.records
        if not record.name.startswith(("httpx", "httpcore"))
    ]
    assert '- - "POST /login HTTP/1.1" 422' in served
    for private in (EMAIL, ELSEWHERE):
        assert not [message for message in served if private in message]
