"""Asks hunter.io, which lists addresses that stand on public web pages."""

import asyncio
from http import HTTPStatus
from typing import Final

import httpx2
from pydantic import SecretStr, ValidationError

from applywell.schemas.hunter import HunterAnswer, HunterCompany

_URL: Final = "https://api.hunter.io/v2/domain-search"
# The most that its free plan gives in one answer.
_MOST_ADDRESSES: Final = "10"


class ContactLookupError(Exception):
    pass


class LookupLaterError(ContactLookupError):
    pass


class LookupRefusedError(ContactLookupError):
    """Asking again would change nothing before somebody changes the key or the plan."""


class HunterClient:
    def __init__(
        self, http: httpx2.AsyncClient, api_key: SecretStr, *, timeout_seconds: float
    ) -> None:
        self._http = http
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds

    async def find_hiring_addresses(self, company: str) -> HunterCompany:
        """Only those that were seen on a page, never one put together from a name."""
        try:
            async with asyncio.timeout(self._timeout_seconds):
                response = await self._http.get(
                    _URL,
                    params={
                        "company": company,
                        "department": "hr",
                        "provenance": "found",
                        "limit": _MOST_ADDRESSES,
                    },
                    headers={"X-API-KEY": self._api_key.get_secret_value()},
                    follow_redirects=False,
                    timeout=self._timeout_seconds,
                )
        except (TimeoutError, httpx2.TimeoutException) as error:
            raise LookupLaterError("the lookup service did not answer in time") from error
        except httpx2.HTTPError as error:
            raise LookupLaterError("the connection to the lookup service failed") from error
        _require_success(response.status_code)
        try:
            return HunterAnswer.model_validate_json(response.content).data
        except ValidationError as error:
            raise LookupRefusedError("the lookup service sent an unknown answer") from error


def _require_success(status: int) -> None:
    if status == HTTPStatus.OK:
        return
    problem = f"the lookup service answered with status {status}"
    # It answers 403 to too many requests at once, and 429 when the plan is used up.
    if status == HTTPStatus.FORBIDDEN or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        raise LookupLaterError(problem)
    raise LookupRefusedError(problem)
