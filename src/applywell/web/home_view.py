"""What the first page shows: the one thing the person does next, and what is done for them."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from applywell import PRODUCT_NAME
from applywell.schemas.applications import WantedApplication
from applywell.schemas.recruiter_emails import WAITING_STATES, ListedEmail
from applywell.services.application_standing import Standing, standing_of
from applywell.services.waiting_alerts import email_path
from applywell.web.application_form import QuestionField
from applywell.web.application_paths import APPLICATIONS_PATH, application_path
from applywell.web.application_standing import GROUPS, Surroundings
from applywell.web.application_view import ApplicationPage
from applywell.web.hidden_characters import clean_text
from applywell.web.job_paths import JOBS_PATH
from applywell.web.sending_view import day_of

STEPS: Final = 4
"""Chosen, answered, sent, arrived."""
_PREPARING_STEP: Final = 2
_SENDING_STEP: Final = 3
SENT_IN_VIEW: Final = 3
LATER_IN_VIEW: Final = 3
NOTHING_WAITS: Final = "Nothing needs you now"
_UNDER_WAY_WORDS: Final[Mapping[tuple[bool, bool], str]] = {
    (True, False): "Approved, and being sent",
    (True, True): "Approved, and sent once you resume",
    (False, False): "Getting the answers ready",
    (False, True): "The answers are looked at once you resume",
}
"""By whether it is being sent, and whether that waits for the person."""


@dataclass(frozen=True)
class OpenQuestion:
    """What the person may be answering on the open page."""

    job_id: UUID
    question_id: str


@dataclass(frozen=True)
class Beside:
    """What decides besides the work itself about what comes next."""

    paused: bool
    being_answered: OpenQuestion | None = None


@dataclass(frozen=True)
class NextThing:
    headline: str
    title: str
    button: str
    path: str
    about: str | None = None
    lead: str | None = None
    field: QuestionField | None = field(default=None, repr=False)
    """A question that can be answered right there."""
    seen: str = ""
    """What was asked, or what the application was."""
    asked_for: UUID | None = None
    """The job whose application asks the question."""
    profile_version: str = ""
    icon: str = "user-round"

    @property
    def suggestion_version(self) -> str:
        """Empty while the AI suggests nothing."""
        suggested = self.field.suggested if self.field else ""
        return _digest(suggested) if suggested else ""


@dataclass(frozen=True)
class LaterThing:
    title: str
    path: str
    company: str | None = None
    note: str | None = None
    icon: str = "building-2"


@dataclass(frozen=True)
class NextPart:
    headline: str
    thing: NextThing | None
    after: tuple[LaterThing, ...]
    """The first of those that come after it."""
    more_applications: bool
    thing_version: str
    version: str


@dataclass(frozen=True)
class UnderWay:
    about: str
    step: int
    words: str
    path: str
    others: int
    waits: bool
    """Whether nothing happens before the person lets the agent go on."""


@dataclass(frozen=True)
class SentOut:
    title: str
    company: str | None
    day: str | None
    path: str


@dataclass(frozen=True)
class Activity:
    under_way: UnderWay | None
    sent: tuple[SentOut, ...]


@dataclass(frozen=True)
class _Asking:
    headline: str
    button: str
    note: str
    """What is said of it while something else comes first."""


_ASKING: Final[Mapping[Standing, _Asking]] = {
    Standing.NEEDS_YOU: _Asking("One question for you", "Answer now", "Needs your answers"),
    Standing.STOPPED: _Asking("One application to look at", "See what happened", "Not sent"),
    Standing.UNCONFIRMED: _Asking(
        "One application to check", "Check now", "Check whether it arrived"
    ),
    Standing.READY: _Asking("One application to approve", "Read and approve", "To approve"),
    Standing.STUCK: _Asking("One job to apply for yourself", "See what to do", "Apply yourself"),
}
_FIRST_JOB: Final = NextThing(
    headline="Choose your first job",
    title="Jobs that fit you are waiting",
    lead=f"Say which ones you want, and {PRODUCT_NAME} prepares the applications.",
    button="Look at jobs",
    path=JOBS_PATH,
)


def details_first(path: str) -> NextThing:
    return NextThing(
        headline=f"Tell {PRODUCT_NAME} who you are",
        title="Your details",
        lead="It needs your name, where you live, your phone number and where to look "
        "before it can apply for jobs.",
        button="Add your details",
        path=path,
    )


def resume_missing(path: str) -> NextThing:
    return NextThing(
        headline="Add your resume",
        title=f"{PRODUCT_NAME} does not have your resume yet",
        lead="It answers employers from what your resume says.",
        button="Add your resume",
        path=path,
        icon="file-text",
    )


def preferences_missing(path: str) -> NextThing:
    return NextThing(
        headline="Say which jobs you want",
        title=f"{PRODUCT_NAME} does not know which jobs to look for yet",
        button="Say which jobs you want",
        path=path,
        icon="briefcase",
    )


def waiting_in_order(
    applications: Sequence[WantedApplication], being_answered: OpenQuestion | None = None
) -> list[WantedApplication]:
    """An application whose question is being answered stays first as long as it asks."""
    order = list(_ASKING)
    kept = being_answered.job_id if being_answered else None

    def place(one: WantedApplication) -> tuple[int, bool]:
        return order.index(standing_of(one)), one.posting_id != kept

    return sorted((one for one in applications if standing_of(one) in _ASKING), key=place)


def is_being_prepared(job_id: UUID | None, applications: Sequence[WantedApplication]) -> bool:
    return any(
        one.posting_id == job_id and standing_of(one) is Standing.PREPARING for one in applications
    )


def next_part(
    setup: Sequence[NextThing],
    applications: Sequence[WantedApplication],
    emails: Sequence[ListedEmail],
    asked: ApplicationPage | None,
    beside: Beside,
) -> NextPart:
    """One thing at a time. The page of the first waiting application carries its question."""
    waiting = waiting_in_order(applications, beside.being_answered)
    waiting_emails = [one for one in emails if one.state in WAITING_STATES]
    things = [
        *([_about_application(asked, beside.being_answered)] if asked else []),
        *([_about_email(waiting_emails[0])] if waiting_emails else []),
        *setup,
    ]
    if not things and not applications:
        things = [_FIRST_JOB]
    under_way = _under_way(applications, paused=beside.paused)
    if not things and under_way and under_way.waits:
        things = [_waiting_for_the_agent(under_way)]
    thing = things[0] if things else None
    to_applications = [*map(_later_application, waiting), *map(_later_email, waiting_emails)]
    in_profile = [LaterThing(one.headline, one.path, icon=one.icon) for one in setup]
    if to_applications:
        to_applications = to_applications[1:]
    else:
        in_profile = in_profile[1:]
    later = len(to_applications) + len(in_profile)
    headline = _with_others(thing.headline, later) if thing else NOTHING_WAITS
    thing_version = _digest(thing.path, thing.title, thing.seen) if thing else ""
    after = (*to_applications[:LATER_IN_VIEW], *in_profile)
    shown = (f"{one.path} {one.note}" for one in after)
    return NextPart(
        headline=headline,
        thing=thing,
        after=after,
        more_applications=len(to_applications) > LATER_IN_VIEW,
        thing_version=thing_version,
        version=_digest(
            headline,
            thing_version,
            thing.profile_version if thing else "",
            thing.suggestion_version if thing else "",
            *shown,
        ),
    )


def _later_application(application: WantedApplication) -> LaterThing:
    return LaterThing(
        title=clean_text(application.title),
        path=application_path(application),
        company=application.company and clean_text(application.company),
        note=_ASKING[standing_of(application)].note,
    )


def _later_email(email: ListedEmail) -> LaterThing:
    return LaterThing(
        title=clean_text(email.title),
        path=email_path(email.posting_id),
        company=email.company and clean_text(email.company),
        note="Email to read" if email.state == "to_check" else "Email to look at",
    )


def activity(
    applications: Sequence[WantedApplication], surroundings: Surroundings, *, paused: bool
) -> Activity:
    sent = sorted(
        (one for one in applications if standing_of(one) is Standing.SENT),
        key=lambda one: one.ended_at or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    return Activity(
        under_way=_under_way(applications, paused=paused),
        sent=tuple(
            SentOut(
                title=clean_text(one.title),
                company=one.company and clean_text(one.company),
                day=day_of(one.ended_at, surroundings),
                path=application_path(one),
            )
            for one in sent[:SENT_IN_VIEW]
        ),
    )


def _with_others(headline: str, others: int) -> str:
    if not others:
        return headline
    return f"{headline}, then {others} more {'thing' if others == 1 else 'things'}"


def _digest(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _about(title: str, company: str | None) -> str:
    return " at ".join(filter(None, (clean_text(title), company and clean_text(company))))


def _about_application(page: ApplicationPage, being_answered: OpenQuestion | None) -> NextThing:
    asking = _ASKING[page.standing]
    kept = being_answered.question_id if being_answered else None
    question = min(page.fields, key=lambda one: one.question.id != kept, default=None)
    missing = page.missing[0] if page.missing and not question else None
    return NextThing(
        headline="One thing for you" if missing else asking.headline,
        title=missing.title if missing else GROUPS[page.standing].heading,
        about=_about(page.title, page.company),
        lead=None if missing or question else page.lead,
        button=missing.words if missing else asking.button,
        path=missing.path if missing else page.path,
        field=question,
        seen=question.question.model_dump_json() if question else page.version,
        asked_for=page.job_id if question else None,
        profile_version=page.profile_version if question else "",
    )


def _about_email(email: ListedEmail) -> NextThing:
    written = email.state == "to_check"
    return NextThing(
        headline="One email to read" if written else "One email to look at",
        title="An email to the recruiter is ready" if written else "An email needs a look",
        about=_about(email.title, email.company),
        lead="Nothing is sent before you say so." if written else None,
        button="Read the email" if written else "See what happened",
        path=email_path(email.posting_id),
        seen=email.state,
    )


def _waiting_for_the_agent(under_way: UnderWay) -> NextThing:
    waiting = under_way.others + 1
    return NextThing(
        headline="The agent is paused",
        title="1 application waits for it"
        if waiting == 1
        else f"{waiting} applications wait for it",
        lead="Nothing happens to them until you resume the agent on this page."
        if waiting > 1
        else "Nothing happens to it until you resume the agent on this page.",
        button="See your applications",
        path=APPLICATIONS_PATH,
    )


def _under_way(applications: Sequence[WantedApplication], *, paused: bool) -> UnderWay | None:
    by_standing = {
        standing: [one for one in applications if standing_of(one) is standing]
        for standing in (Standing.SENDING, Standing.PREPARING)
    }
    # What is on its way to the employer is not stopped.
    moving = sorted(
        (one for found in by_standing.values() for one in found),
        key=lambda one: one.submission != "sending",
    )
    if not moving:
        return None
    first = moving[0]
    sending = standing_of(first) is Standing.SENDING
    waits = paused and first.submission != "sending"
    return UnderWay(
        about=_about(first.title, first.company),
        step=_SENDING_STEP if sending else _PREPARING_STEP,
        words=_UNDER_WAY_WORDS[sending, waits],
        path=application_path(first),
        others=len(moving) - 1,
        waits=waits,
    )
