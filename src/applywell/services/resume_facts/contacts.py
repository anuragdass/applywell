"""Finds every email address, phone number and link that the resume text holds."""

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

from email_validator import EmailNotValidError, validate_email
from phonenumbers import Leniency, PhoneNumberMatcher

from applywell.schemas.resume_facts import LinkKind
from applywell.services.resume_facts.dates import is_only_dates
from applywell.services.resume_facts.text_index import Span
from applywell.services.resume_text.cleaning import comparable_link

# Numbers written without a country code are read as one of these countries writes them.
PHONE_REGIONS = ("US", "IN")
MIN_PHONE_DIGITS = 7
MIN_DOMAIN_ENDING = 2
_EMAIL_WORD = re.compile(r"[^\s<>()\[\]{},;:|\"'•]+")
_WORD = re.compile(r"[^\s<>()\[\]{},;|\"'•]+")
_AROUND_A_LINK = ".,;:-"
_LINK_SITES: dict[str, LinkKind] = {
    "linkedin.com": "linkedin",
    "github.com": "github",
    "github.io": "github",
}


@dataclass(frozen=True)
class Candidate:
    """Something found in the text: how to compare it, and how the resume writes it."""

    key: str
    written: str
    span: Span


def find_emails(text: str) -> tuple[Candidate, ...]:
    found: list[Candidate] = []
    for match in _EMAIL_WORD.finditer(text):
        address = match.group().strip(_AROUND_A_LINK)
        if "@" not in address:
            continue
        try:
            validate_email(address, check_deliverability=False)
        except EmailNotValidError:
            continue
        start = match.start() + match.group().index(address)
        found.append(Candidate(email_key(address), address, _span(start, address)))
    return tuple(found)


def email_key(address: str) -> str:
    return unicodedata.normalize("NFC", address.strip()).casefold()


def find_phones(text: str) -> tuple[Candidate, ...]:
    found: dict[tuple[int, int], Candidate] = {}
    for region in PHONE_REGIONS:
        for match in PhoneNumberMatcher(text, region, leniency=Leniency.POSSIBLE):
            key = phone_key(match.raw_string)
            if len(key) >= MIN_PHONE_DIGITS and not is_only_dates(match.raw_string):
                span = Span(match.start, match.end, line_hyphens_kept=True)
                found[match.start, match.end] = Candidate(key, match.raw_string, span)
    return tuple(found[place] for place in sorted(found))


def phone_key(number: str) -> str:
    return "".join(str(unicodedata.digit(digit)) for digit in number if digit.isdigit())


def find_links(text: str) -> tuple[Candidate, ...]:
    found: list[Candidate] = []
    for match in _WORD.finditer(text):
        address = match.group().strip(_AROUND_A_LINK)
        if _host(address) is None:
            continue
        start = match.start() + match.group().index(address)
        found.append(Candidate(comparable_link(address), address, _span(start, address)))
    return tuple(found)


def link_kind(address: str, claimed: str) -> LinkKind:
    """LinkedIn and GitHub are decided by the address, whatever the model calls it."""
    host = _host(address) or ""
    for site, kind in _LINK_SITES.items():
        if host == site or host.endswith(f".{site}"):
            return kind
    return "portfolio" if claimed.strip().casefold() == "portfolio" else "other"


def is_bare(address: str) -> bool:
    """Whether nothing but its ending says that this is a web address."""
    return not ("://" in address or "/" in address or address.casefold().startswith("www."))


def _host(address: str) -> str | None:
    has_scheme = "://" in address
    try:
        parts = urlsplit(address if has_scheme else f"https://{address}")
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    *names, ending = host.split(".")
    if not names or not all(names) or len(ending) < MIN_DOMAIN_ENDING or not ending.isalpha():
        return None
    # Without a scheme, www or a path, "Node.js" and "B.Tech" are not web addresses.
    is_bare = not (has_scheme or host.startswith("www.") or parts.path)
    if is_bare and address != address.lower():
        return None
    return host.removeprefix("www.")


def _span(start: int, written: str) -> Span:
    return Span(start, start + len(written), line_hyphens_kept=True)
