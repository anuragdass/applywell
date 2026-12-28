from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Annotated, Final, assert_never
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Form, Query, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.connection import Database
from applywell.db.profile_facts import FactNotFoundError, ShownFactsChangedError
from applywell.schemas.career_facts import CareerCounts
from applywell.schemas.check_page import (
    ALREADY_NAMED_MAX,
    DIGEST_LENGTH,
    CheckQuery,
    NewsQuery,
    Said,
)
from applywell.schemas.stored_resumes import ResumeState, ResumeSummary
from applywell.services.career_facts import (
    confirm_certain_facts,
    count_facts,
    read_career_facts,
)
from applywell.services.profile import (
    RepeatedFactError,
    UnreadableWordError,
    confirm_fact,
    remove_fact,
)
from applywell.web.career_page import ADD_PATH, CHECK_PATH
from applywell.web.check_view import CheckPage, Item, check_page, digest_of
from applywell.web.check_wording import (
    ADD_WORDS,
    ADD_YOUR_FACTS,
    ADDED,
    ALREADY_ON_THE_LIST,
    ALSO_CHANGED,
    BEING_READ,
    CHANGED,
    CHECK_WHAT_WAS_READ,
    CONFIRMED,
    CORRECTED,
    HOW_IT_IS_NOW,
    MAY_BE_OFFERED_AGAIN,
    REMOVED,
    YOUR_FACTS,
    added_sentence,
    check_page_words,
    confirm_all_words,
    doubtful_sentence,
    said_sentence,
    summary_heading,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.journey import Journey
from applywell.web.resume_wording import state_sentence
from applywell.web.setup_steps import RESUME
from applywell.web.templating import templates

NEWS_PATH: Final = f"{CHECK_PATH}/news"
CONFIRM_ALL_PATH: Final = f"{CHECK_PATH}/confirm"
NOTHING_SHOWN: Final = digest_of(())

SAYS_HOW_IT_IS_NOW: Final = (Said.GONE, Said.NOTHING_AT_ONCE, Said.CHANGED_SO_NOTHING)

PageDigest = Annotated[str, Form(max_length=DIGEST_LENGTH)]

router = APIRouter()


@dataclass(frozen=True)
class Message:
    """With a name it reads: lead, the name, a full stop, then the words."""

    said: Said
    words: str
    at: UUID | None = None
    lead: str = ""
    name: str = ""
    already: tuple[Item, ...] = ()
    more_already: bool = False
    # The words and the address of a link to add one more.
    again: tuple[str, str] | None = None


@dataclass(frozen=True)
class Read:
    page: CheckPage
    resume: ResumeSummary | None


async def read_page(account_id: UUID, database: Database) -> Read:
    view = await read_career_facts(account_id, database=database)
    return Read(check_page(view), view.resume)


@dataclass(frozen=True)
class ProfileLink:
    """The way from another screen to the page: the screen's next step while `to_check` is set."""

    words: str
    to_check: int = 0
    path: str = CHECK_PATH


def profile_link(counts: CareerCounts, *, ready: bool) -> ProfileLink | None:
    """Before the basics are given there is only the way to what waits.

    `ready`: what waits can be checked from this screen.
    """
    if counts.waiting and ready:
        return ProfileLink(CHECK_WHAT_WAS_READ, counts.waiting)
    if not counts.has_basics:
        return None
    return ProfileLink(YOUR_FACTS if counts.listed else ADD_YOUR_FACTS)


async def resume_profile_link(
    account_id: UUID, stored: ResumeSummary | None, database: Database
) -> ProfileLink | None:
    counts = await count_facts(account_id, database=database)
    return profile_link(counts, ready=stored is not None and stored.state is ResumeState.READ)


def message(
    said: Said,
    page: CheckPage,
    *,
    item: Item | None = None,
    at: UUID | None = None,
    confirmed: int = 0,
) -> Message:
    there = at if at and page.find(at) else None
    lead, name = "", ""
    words = said_sentence(said, confirmed=confirmed, doubtful=page.doubtful)
    if item and said is Said.CONFIRMED:
        lead, name, words = CONFIRMED, item.spoken_name, ""
    if item and said is Said.CORRECTED:
        lead, name, words = CORRECTED, item.spoken_name, ""
    if item and said is Said.REMOVED:
        lead, name, words = REMOVED, item.spoken_name, MAY_BE_OFFERED_AGAIN
    if said in SAYS_HOW_IT_IS_NOW:
        words = f"{words} {HOW_IT_IS_NOW}"
    return Message(said, words, there, lead, name)


def added_message(
    page: CheckPage, at: UUID, already: Sequence[UUID], more_already: bool
) -> Message | None:
    """Said of all that was added with the fact at `at`, which an address alone cannot claim."""
    group, item = page.group_of(at), page.find(at)
    named = tuple(found for fact_id in already if (found := page.find(fact_id)))
    if not group or not item or not item.stated_at or len(named) < len(already):
        return None
    count = sum(other.stated_at == item.stated_at for other in group.items)
    lead, name, words = (
        (ADDED, item.spoken_name, "") if count == 1 else ("", "", added_sentence(group.kind, count))
    )
    again = (ADD_WORDS[group.kind].again, ADD_PATH.format(kind=group.kind))
    return Message(Said.ADDED, words, at, lead, name, named, more_already, again)


def after_changes(said: Message, changed: bool) -> Message:
    """What the press did stays first; that the list moved under it comes after."""
    if not changed or said.said in SAYS_HOW_IT_IS_NOW:
        return said
    return replace(said, words=f"{said.words} {ALSO_CHANGED}".strip())


def is_supported(said: Said, of: UUID | None, page: CheckPage) -> bool:
    """An address can be made by anyone, so only what is stored is said."""
    item = page.find(of) if of else None
    match said:
        case Said.CONFIRMED | Said.CORRECTED | Said.ADDED:
            return item is not None and item.confirmed
        case Said.REPEATED | Said.UNREADABLE:
            return item is not None and not item.confirmed
        case Said.GONE | Said.REMOVED:
            return of is not None and item is None
        case Said.NOTHING_AT_ONCE:
            return not page.certain
        case Said.CHANGED_SO_NOTHING:
            return bool(page.waiting)
        case Said.CONFIRMED_AT_ONCE:
            return not page.certain and any(item.confirmed for item in page.items)
        case _:
            assert_never(said)


def news_fields(read: Read, shown_seen: str) -> dict[str, object]:
    """The one notice about the reading, made from what is stored now."""
    page, resume = read.page, read.resume
    listed = shown_seen != NOTHING_SHOWN
    reading = page.state in (ResumeState.WAITING, ResumeState.BEING_READ)
    return {
        "told": f"{page.seen}:{page.state}",
        "being_read": BEING_READ if listed and reading else None,
        "failed_words": (
            state_sentence(resume)
            if listed and resume and page.state == ResumeState.FAILED
            else None
        ),
        "changed_words": CHANGED if page.seen != shown_seen else None,
        "check_path": CHECK_PATH,
        "resume_path": Journey.PROFILE.path_of(RESUME),
    }


def page_fields(read: Read, said: Message | None = None) -> dict[str, object]:
    page, resume = read.page, read.resume
    return {
        **news_fields(read, page.seen),
        "page": page,
        "page_words": check_page_words(page.waiting),
        "said": said,
        "summary_heading": summary_heading(page.waiting),
        "doubtful_words": doubtful_sentence(page.doubtful, page.waiting),
        "confirm_all_words": confirm_all_words(page.certain, page.doubtful),
        "resume_words": state_sentence(resume) if resume else None,
        "news_path": NEWS_PATH,
        "confirm_all_path": CONFIRM_ALL_PATH,
        "already_words": ALREADY_ON_THE_LIST,
    }


def looked_at_all(before: CheckPage, after: CheckPage) -> bool:
    return bool(before.doubtful) and not after.doubtful


def is_htmx(request: Request) -> bool:
    return "hx-request" in request.headers


def region(request: Request, read: Read, said: Message | None, announce: str) -> Response:
    return templates.TemplateResponse(
        request,
        "partials/check_region_update.html",
        {**page_fields(read, said), "announce": announce},
        headers={"HX-Retarget": "#check", "HX-Reswap": "outerHTML"},
    )


def answered_region(request: Request, read: Read, said: Message) -> Response:
    named = f"{said.lead} {said.name}." if said.name else ""
    return region(request, read, said, f"{named} {said.words}".strip())


def back_to_page(
    said: Said,
    *,
    of: UUID | None = None,
    at: UUID | None = None,
    already: Sequence[UUID] = (),
) -> Response:
    query = [("said", said.value)]
    if of:
        query.append(("of", str(of)))
    if at:
        query.append(("at", str(at)))
    query.extend(("had", str(fact_id)) for fact_id in already[:ALREADY_NAMED_MAX])
    if len(already) > ALREADY_NAMED_MAX:
        query.append(("more", "true"))
    return RedirectResponse(f"{CHECK_PATH}?{urlencode(query)}#said", status_code=303)


@router.get(CHECK_PATH)
async def show_check(
    request: Request,
    context: Context,
    user: CurrentSession,
    query: Annotated[CheckQuery, Query()],
) -> Response:
    read = await read_page(user.account.id, context.database)
    said, of, page = query.said, query.of, read.page
    shown = None
    if said is Said.ADDED:
        shown = added_message(page, of, query.had, query.more) if of else None
    elif said and is_supported(said, of, page):
        shown = message(said, page, item=page.find(of) if of else None, at=query.at)
    return templates.TemplateResponse(request, "check.html", page_fields(read, shown))


@router.get(NEWS_PATH)
async def show_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    query: Annotated[NewsQuery, Query()],
) -> Response:
    read = await read_page(user.account.id, context.database)
    fields = news_fields(read, query.seen)
    if fields["told"] == (query.told or f"{query.seen}:{query.state}"):
        return Response(status_code=204)
    if query.seen == NOTHING_SHOWN:
        announced = summary_heading(read.page.waiting) if read.page.items else ""
        if not announced and read.resume:
            announced = state_sentence(read.resume)
        return region(request, read, None, announced)
    return templates.TemplateResponse(request, "partials/check_news.html", fields)


@router.post(CONFIRM_ALL_PATH)
async def confirm_all(
    request: Request,
    context: Context,
    user: CurrentSession,
    shown: PageDigest,
    seen: PageDigest = "",
) -> Response:
    account_id = user.account.id
    view = await read_career_facts(account_id, database=context.database)
    confirmed = 0
    if not view.certain_ids:
        said = Said.NOTHING_AT_ONCE
    elif digest_of(view.certain_ids) != shown:
        said = Said.CHANGED_SO_NOTHING
    else:
        try:
            confirmed = await confirm_certain_facts(
                account_id, view.certain_ids, database=context.database
            )
            said = Said.CONFIRMED_AT_ONCE
        except ShownFactsChangedError:
            said = Said.CHANGED_SO_NOTHING
    if not is_htmx(request):
        return back_to_page(said)
    read = await read_page(account_id, context.database)
    outcome = message(said, read.page, confirmed=confirmed)
    return answered_region(request, read, after_changes(outcome, seen != read.page.seen))


@router.post(CHECK_PATH + "/{fact_id}/confirm")
async def confirm_one(
    request: Request,
    context: Context,
    user: CurrentSession,
    fact_id: UUID,
    seen: PageDigest = "",
) -> Response:
    account_id = user.account.id
    before = (await read_page(account_id, context.database)).page
    said = Said.GONE
    if before.find(fact_id):
        try:
            await confirm_fact(account_id, fact_id, database=context.database)
            said = Said.CONFIRMED
        except FactNotFoundError:
            said = Said.GONE
        except RepeatedFactError:
            said = Said.REPEATED
        except UnreadableWordError:
            said = Said.UNREADABLE
    if not is_htmx(request):
        # One that needed a look moves down the page, so the person stays where they were.
        moved = said is Said.CONFIRMED and any(item.id == fact_id for item in before.look_first)
        stayed = None if said is Said.GONE else fact_id
        at = before.neighbour_of(fact_id) if moved else stayed
        return back_to_page(said, of=fact_id, at=at)
    read = await read_page(account_id, context.database)
    item = read.page.find(fact_id)
    if item is None or seen != read.page.seen:
        outcome = message(said, read.page, item=item, at=fact_id)
        return answered_region(request, read, after_changes(outcome, seen != read.page.seen))
    return templates.TemplateResponse(
        request,
        "partials/check_fact_update.html",
        {
            **page_fields(read),
            "item": item,
            "looked_at_all": looked_at_all(before, read.page),
            "look_first_ids": [item.id for item in before.look_first],
            "problem": None if said is Said.CONFIRMED else said_sentence(said),
            "announce": (
                f"{item.spoken_name}: confirmed. {summary_heading(read.page.waiting)}."
                if said is Said.CONFIRMED
                else said_sentence(said)
            ),
        },
    )


@router.post(CHECK_PATH + "/{fact_id}/remove")
async def remove_one(
    request: Request,
    context: Context,
    user: CurrentSession,
    fact_id: UUID,
    seen: PageDigest = "",
) -> Response:
    account_id = user.account.id
    before = (await read_page(account_id, context.database)).page
    item = before.find(fact_id)
    said = Said.GONE
    if item:
        try:
            await remove_fact(account_id, fact_id, database=context.database)
            said = Said.REMOVED
        except FactNotFoundError:
            said = Said.GONE
    neighbour = before.neighbour_of(fact_id)
    if not is_htmx(request):
        return back_to_page(said, of=fact_id, at=neighbour)
    read = await read_page(account_id, context.database)
    changed = seen != digest_of([*(left.id for left in read.page.items), fact_id])
    # With nothing left, the page is what a reload would show.
    if item is None or said is Said.GONE or changed or not read.page.items:
        outcome = message(said, read.page, item=item, at=neighbour)
        return answered_region(request, read, after_changes(outcome, changed))
    return templates.TemplateResponse(
        request,
        "partials/check_removed.html",
        {
            **page_fields(read),
            "item": item,
            "looked_at_all": looked_at_all(before, read.page),
            "announce": f"{item.spoken_name}: removed. {summary_heading(read.page.waiting)}.",
        },
    )
