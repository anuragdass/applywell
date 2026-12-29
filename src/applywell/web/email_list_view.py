"""What the list of emails to recruiters shows, in words."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from applywell.schemas.recruiter_emails import WAITING_STATES, EmailState, ListedEmail
from applywell.services.waiting_alerts import email_path
from applywell.web.application_standing import Surroundings
from applywell.web.hidden_characters import clean_text
from applywell.web.sending_view import day_of


@dataclass(frozen=True)
class ShownEmail:
    title: str
    company: str | None
    address: str | None = field(repr=False)
    path: str
    note: str | None
    tone: str


@dataclass(frozen=True)
class _Group:
    key: str
    heading: str
    lead: str
    states: tuple[EmailState, ...]


@dataclass(frozen=True)
class EmailGroup:
    key: str
    heading: str
    lead: str
    items: tuple[ShownEmail, ...]


_GROUPS: Final = (
    _Group(
        "waiting",
        "Waiting for you",
        "Nothing happens with these before you say so.",
        WAITING_STATES,
    ),
    _Group(
        "under-way",
        "On their way",
        "There is nothing for you to do.",
        ("preparing", "approved", "sending"),
    ),
    _Group("sent", "Sent", "The answers go to your own mailbox.", ("sent",)),
    _Group(
        "none",
        "No email",
        "Nobody was written to about these jobs.",
        ("no_contact", "not_written", "not_wanted"),
    ),
)
_NOTES: Final[dict[EmailState, str]] = {
    "to_check": "Read and send",
    "not_sent": "Not sent",
    "unconfirmed": "Check whether it was sent",
    "preparing": "Being written",
    "approved": "Being sent",
    "sending": "Being sent",
    "no_contact": "No address found",
    "not_written": "Could not be written",
}


def grouped_emails(
    emails: Sequence[ListedEmail], surroundings: Surroundings
) -> tuple[EmailGroup, ...]:
    """What waits for the person comes first. A group with nothing in it is left out."""
    groups = (
        EmailGroup(
            group.key,
            group.heading,
            group.lead,
            tuple(_shown(one, surroundings) for one in emails if one.state in group.states),
        )
        for group in _GROUPS
    )
    return tuple(group for group in groups if group.items)


def waiting_emails(emails: Sequence[ListedEmail]) -> int:
    return sum(one.state in WAITING_STATES for one in emails)


def _shown(email: ListedEmail, surroundings: Surroundings) -> ShownEmail:
    note = day_of(email.ended_at, surroundings) if email.state == "sent" else None
    return ShownEmail(
        title=clean_text(email.title),
        company=email.company and clean_text(email.company),
        address=email.address,
        path=email_path(email.posting_id),
        note=note or _NOTES.get(email.state),
        tone="warning" if email.state in WAITING_STATES else "neutral",
    )
