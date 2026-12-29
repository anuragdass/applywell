"""What the page about an email to a recruiter shows, in words."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Final, Literal

from applywell import PRODUCT_NAME
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import (
    LEFT_STATES,
    EmailContent,
    EmailProblem,
    EmailState,
    EmailText,
    MissingPart,
)
from applywell.services.recruiter_emails import EmailView, may_write_about
from applywell.services.waiting_alerts import email_path
from applywell.web.application_paths import application_path
from applywell.web.application_standing import Surroundings
from applywell.web.email_form import EmailAction, EmailForm
from applywell.web.hidden_characters import clean_text
from applywell.web.journey import Journey
from applywell.web.reason import ReasonLink
from applywell.web.sending_view import day_of
from applywell.web.settings_answers import MAILBOX_PATH
from applywell.web.setup_steps import BASICS, RESUME


@dataclass(frozen=True)
class EmailChoice:
    action: EmailAction
    label: str
    main: bool = False


@dataclass(frozen=True)
class Recipient:
    address: str = field(repr=False)
    name: str = field(repr=False)
    source: str
    quote: str = field(repr=False)
    """The words of the job post around the address."""
    page: str | None = field(repr=False)


@dataclass(frozen=True)
class EmailPage:
    title: str
    company: str | None
    application_path: str
    path: str
    version: str
    heading: str
    lead: str
    is_being_written: bool
    link: ReasonLink | None
    choices: tuple[EmailChoice, ...]
    written_to_before: bool
    recipient: Recipient | None = field(repr=False)
    draft: EmailForm | None = field(repr=False)
    """What the person can still change and send."""
    text: EmailText | None = field(repr=False)
    """What can no longer be changed."""
    content: EmailContent | None = field(repr=False)
    asks_for_address: Literal["first", "beside"] | None

    @property
    def can_be_typed_into(self) -> bool:
        return self.draft is not None or self.asks_for_address is not None


@dataclass(frozen=True)
class _Words:
    heading: str
    lead: str
    choices: tuple[EmailChoice, ...] = ()
    link: ReasonLink | None = None


_CONNECT: Final = ReasonLink(words="Connect your mailbox", path=MAILBOX_PATH)
_DECLINE: Final = EmailChoice("decline", "No email for this job")
_WRITE: Final = EmailChoice("write", "Write an email", main=True)
_TRY_AGAIN: Final = EmailChoice("write", "Try again", main=True)
_NOT_ASKED: Final = _Words(
    "No email yet",
    f"{PRODUCT_NAME} looks for an address that the employer has made public, and writes a short "
    "email from your profile. You can read and change it before it is sent.",
    (_WRITE,),
)
_NO_MAILBOX: Final = _Words(
    "Your mailbox is not connected",
    "Emails to recruiters are sent from your own address, so that the answers go to you.",
    link=_CONNECT,
)
_MISSING: Final[Mapping[MissingPart, _Words]] = {
    "mailbox": _NO_MAILBOX,
    "no_name": _Words(
        "Your name is missing",
        "Your profile has no name to sign the email with.",
        (_DECLINE,),
        ReasonLink(words="Add your name", path=Journey.PROFILE.path_of(BASICS)),
    ),
    "no_resume": _Words(
        "Your resume is missing",
        "There is no resume to send with the email.",
        (_DECLINE,),
        ReasonLink(words="Add your resume", path=Journey.PROFILE.path_of(RESUME)),
    ),
}
_WITHOUT_TEXT: Final[Mapping[EmailState, _Words]] = {
    "preparing": _Words(
        "Your email is being written",
        "This usually takes about a minute. It can take longer when the AI is busy. It appears "
        "here by itself.",
    ),
    "no_contact": _Words(
        "No address found",
        "No public address for this job was found. If you know one, enter it below.",
        (EmailChoice("write", "Look again"), _DECLINE),
    ),
    "not_wanted": _Words(
        "No email for this job",
        "You decided not to write to them.",
        (EmailChoice("write", "Write one after all"),),
    ),
}
_AI_FAILED: Final = _Words(
    "The email could not be written",
    "The AI gave no usable answer. Nothing was sent.",
    (_TRY_AGAIN, _DECLINE),
)
_NOT_WRITTEN: Final[Mapping[EmailProblem | None, _Words]] = {
    "lookup_failed": _Words(
        "The search for an address did not work",
        "The service that lists public addresses gave no answer, so it is not known whether there "
        "is one for this job. You can try again later, or enter an address below.",
        (_TRY_AGAIN, _DECLINE),
    ),
    "no_name": replace(_MISSING["no_name"], choices=(_TRY_AGAIN, _DECLINE)),
    "no_resume": replace(_MISSING["no_resume"], choices=(_TRY_AGAIN, _DECLINE)),
}
_NOT_SENT: Final[Mapping[EmailProblem, str]] = {
    "mailbox": "Your mail server did not accept the app password that is saved. Connect your "
    "mailbox again before you send it.",
    "no_answer": "Your mail server did not answer. You can send it again.",
    "address_refused": "Your mail server says that this address takes no emails. You can write to "
    "another one.",
    "refused": "Your mail server did not take the email. You can change it, or send it again.",
}
_SOURCES: Final[Mapping[str, str]] = {
    "post": "The address is in the job post",
    "lookup": "The address is on a public web page",
    "person": "You entered this address",
}


def email_page(view: EmailView, surroundings: Surroundings) -> EmailPage | None:
    """None when there is nothing to show and nothing to write about."""
    email, wanted = view.email, view.application.wanted
    state = email.state if email else None
    if state not in LEFT_STATES and not may_write_about(view.application):
        return None
    words = _words(view, surroundings)
    editable = state in ("to_check", "not_sent") and view.content is not None
    text = email.text if email else None
    return EmailPage(
        title=clean_text(wanted.title),
        company=wanted.company and clean_text(wanted.company),
        application_path=application_path(wanted),
        path=email_path(wanted.posting_id),
        version=_version(view),
        heading=words.heading,
        lead=words.lead,
        is_being_written=words is _WITHOUT_TEXT["preparing"],
        link=words.link,
        choices=words.choices,
        written_to_before=editable and view.written_to_before,
        recipient=_recipient(email.contact) if email and email.contact and text else None,
        draft=EmailForm(subject=text.subject, body=text.body, seen=view.content.key)
        if editable and text and view.content
        else None,
        text=None if editable or state == "not_wanted" else text,
        content=view.content,
        asks_for_address=_place_of_address_form(state) if view.can_ask else None,
    )


def _place_of_address_form(state: EmailState | None) -> Literal["first", "beside"] | None:
    if state == "no_contact":
        return "first"
    return "beside" if state in (None, "to_check", "not_sent", "not_written") else None


def _words(view: EmailView, surroundings: Surroundings) -> _Words:
    email = view.email
    if email is not None and email.state in ("approved", *LEFT_STATES):
        return _on_its_way(view, email.state, surroundings)
    if view.mailbox is None:
        return _NO_MAILBOX
    if email is None:
        return _NOT_ASKED
    if email.state == "not_written":
        return _NOT_WRITTEN.get(email.problem, _AI_FAILED)
    return _WITHOUT_TEXT.get(email.state) or _to_check(view)


def _to_check(view: EmailView) -> _Words:
    if view.missing:
        return _MISSING[view.missing]
    problem = view.email.problem if view.email else None
    if problem:
        link = _CONNECT if problem == "mailbox" else None
        return _Words("This email was not sent", _NOT_SENT[problem], (_DECLINE,), link)
    return _Words(
        "Read it before it is sent",
        "Change whatever you like. Nothing is sent before you say so.",
        (_DECLINE,),
    )


def _on_its_way(view: EmailView, state: EmailState, surroundings: Surroundings) -> _Words:
    match state:
        case "approved":
            by_whom = (
                "You let emails to recruiters go out without asking"
                if view.email and view.email.by_agent
                else "You approved this email"
            )
            return _Words(
                "Being sent",
                f"{by_whom}, and it is sent when its turn comes. None are sent while the agent is "
                "paused.",
                (EmailChoice("take_back", "Do not send it yet"),),
            )
        case "sending":
            return _Words("Being sent", "It is being sent right now.")
        case "unconfirmed":
            return _Words(
                "Check whether it was sent",
                "The connection to your mail server broke off while the email was being sent. "
                "Look among the sent emails of your mailbox. It is not sent again unless you say "
                "that it is not there.",
                (
                    EmailChoice("left", "It was sent"),
                    EmailChoice("not_left", "It was not sent"),
                ),
            )
        case _:
            day = day_of(view.email.ended_at if view.email else None, surroundings)
            return _Words(
                "Sent",
                f"This email was sent{f' on {day}' if day else ''}. An answer goes to your own "
                "mailbox.",
            )


def _recipient(contact: RecruiterContact) -> Recipient:
    return Recipient(
        address=contact.address,
        name=clean_text(contact.first_name or ""),
        source=_SOURCES[contact.source],
        quote=clean_text(contact.shown) if contact.source == "post" else "",
        page=contact.page,
    )


def _version(view: EmailView) -> str:
    """Another one as soon as the page would show something else."""
    parts = (
        view.email.model_dump_json() if view.email else "",
        view.content.key if view.content else "",
        str((view.missing, view.can_ask, view.written_to_before)),
    )
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()
