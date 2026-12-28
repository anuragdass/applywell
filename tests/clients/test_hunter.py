from collections.abc import Callable

import httpx2
import pytest
from pydantic import SecretStr

from applywell.clients.hunter import (
    ContactLookupError,
    HunterClient,
    LookupLaterError,
    LookupRefusedError,
)
from applywell.schemas.hunter import HunterCompany

KEY = "a-key-of-the-lookup-service"
NOTHING: dict[str, object] = {"domain": None, "organization": None, "emails": []}

type Handler = Callable[[httpx2.Request], httpx2.Response]


async def asked(handler: Handler) -> HunterCompany:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        client = HunterClient(http, SecretStr(KEY), timeout_seconds=5)
        return await client.find_hiring_addresses("Example Orchard")


async def test_it_asks_for_published_addresses_of_the_people_who_hire() -> None:
    requests: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        email = {"value": "careers@orchard.example", "type": "generic", "new_field": 1}
        return httpx2.Response(
            200, json={"data": {"organization": "Example Orchard", "emails": [email]}, "meta": {}}
        )

    company = await asked(answer)

    [request] = requests
    assert request.url.host == "api.hunter.io"
    assert dict(request.url.params) == {
        "company": "Example Orchard",
        "department": "hr",
        "provenance": "found",
        "limit": "10",
    }
    assert request.headers["x-api-key"] == KEY
    assert KEY not in str(request.url)
    assert [one.value for one in company.emails] == ["careers@orchard.example"]


async def test_an_unknown_company_has_no_addresses() -> None:
    company = await asked(lambda _: httpx2.Response(200, json={"data": NOTHING}))

    assert (company.organization, company.emails) == (None, ())


@pytest.mark.parametrize(
    ("status", "problem"),
    [
        (401, LookupRefusedError),
        (400, LookupRefusedError),
        (302, LookupRefusedError),
        (429, LookupRefusedError),
        (403, LookupLaterError),
        (500, LookupLaterError),
    ],
)
async def test_a_refusal_says_whether_to_ask_again(
    status: int, problem: type[ContactLookupError]
) -> None:
    with pytest.raises(problem) as raised:
        await asked(lambda _: httpx2.Response(status, json={"errors": []}))

    assert KEY not in str(raised.value)


async def test_a_lost_connection_is_worth_another_try() -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("too slow", request=request)

    with pytest.raises(LookupLaterError):
        await asked(fail)


async def test_an_unknown_answer_is_refused() -> None:
    with pytest.raises(LookupRefusedError):
        await asked(lambda _: httpx2.Response(200, json={"data": {"emails": [{"value": 1}]}}))
