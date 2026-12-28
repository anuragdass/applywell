"""Finds the address that a job post offers to people who want the job.

Most addresses in posts are for something else, so a model sorts them by what the post says they
are for. It answers with numbers: the address and the words around it are taken from the post.
"""

import re
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from pydantic import TypeAdapter, ValidationError

from applywell.chains.post_contacts import sort_addresses_chain
from applywell.config import Settings
from applywell.schemas.mail import EmailAddress
from applywell.schemas.post_contacts import AddressPurpose, SortedAddress
from applywell.schemas.recruiter_contact import SHOWN_WORDS_MAX_LENGTH, RecruiterContact
from applywell.services.quoting.instructions import POSTING_ORDERS, find_orders
from applywell.services.quoting.word_proof import words_of

_ADDRESS: Final = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_VALID: Final[TypeAdapter[str]] = TypeAdapter(EmailAddress)
_MOST_ADDRESSES: Final = 8
_WORDS_BEFORE: Final = 200
_USEFUL: Final[tuple[AddressPurpose, ...]] = ("applying", "questions")
_ANSWERS_NOBODY: Final = re.compile(r"(?:do[-_.]?not|no)[-_.]?reply", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _Mention:
    address: str
    words: str


async def find_contact_in_post(
    title: str, description: str, *, settings: Settings
) -> RecruiterContact | None:
    """None when the post offers none. Without an address in it, the model is not asked."""
    mentions = tuple(_mentions(description))[:_MOST_ADDRESSES]
    if not mentions or find_orders(title, POSTING_ORDERS):
        return None
    answer = await sort_addresses_chain(settings).ainvoke(
        {
            "title": title,
            "addresses": "\n".join(
                f"{number}| {one.words}" for number, one in enumerate(mentions, 1)
            ),
            "nonce": secrets.token_hex(8),
        }
    )
    given = [one.address for one in answer.addresses]
    # An address sorted twice was not understood.
    clear = [
        one
        for one in answer.addresses
        if given.count(one.address) == 1 and 1 <= one.address <= len(mentions)
    ]
    for purpose in _USEFUL:
        for one in clear:
            if one.purpose == purpose:
                return _contact(mentions[one.address - 1], one)
    return None


def _mentions(description: str) -> Iterator[_Mention]:
    seen: set[str] = set()
    for found in _ADDRESS.finditer(description):
        address = found.group().rstrip(".").lower()
        if address in seen or _ANSWERS_NOBODY.match(address) or not _is_valid(address):
            continue
        seen.add(address)
        words = _words_around(description, found)
        if not find_orders(words, POSTING_ORDERS):
            yield _Mention(address, words)


def _is_valid(address: str) -> bool:
    try:
        _VALID.validate_python(address)
    except ValidationError:
        return False
    return True


def _words_around(text: str, found: re.Match[str]) -> str:
    """Its line, with the line before when that one leads to it."""
    start = text.rfind("\n", 0, found.start()) + 1
    before = text[:start].rstrip()
    if before.endswith(":"):
        start = before.rfind("\n") + 1
    start = max(start, found.start() - _WORDS_BEFORE)
    end = text.find("\n", found.end())
    line = text[start : end if end >= 0 else len(text)]
    return " ".join(line.split())[:SHOWN_WORDS_MAX_LENGTH]


def _contact(mention: _Mention, sorted_as: SortedAddress) -> RecruiterContact:
    name = words_of(sorted_as.first_name)
    is_named = len(name) == 1 and name[0] in words_of(_ADDRESS.sub(" ", mention.words))
    return RecruiterContact(
        address=mention.address,
        source="post",
        first_name=sorted_as.first_name if is_named else None,
        shown=mention.words,
    )
