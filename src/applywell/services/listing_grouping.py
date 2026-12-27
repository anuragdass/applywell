"""Which postings of a board's listing are one job, held against what is stored of the board."""

import asyncio
import hashlib
from collections import Counter
from collections.abc import Callable, Mapping
from functools import partial
from itertools import batched
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.job_postings import read_descriptions, read_group_founders, read_stored_postings
from applywell.schemas.job_boards import ReadListing, ReadPosting
from applywell.schemas.same_job import GroupFounder, StoredPosting
from applywell.services.listing_reading import read_once_each
from applywell.services.same_job import (
    Founder,
    Member,
    Sketch,
    group_same_jobs,
    text_sketch,
    title_key,
)

_SKETCHES_PER_THREAD_CALL = 100
_TITLES_PER_THREAD_CALL = 100


async def sketch_listing(listing: ReadListing) -> dict[str, Sketch]:
    """The sketches of the descriptions that are sure to be compared, made before any lock."""
    titled = Counter(title_key(it.posting.title) for it in listing.postings)
    return await read_once_each(
        (
            it.posting.description
            for it in listing.postings
            if titled[title_key(it.posting.title)] > 1
        ),
        text_sketch,
        _SKETCHES_PER_THREAD_CALL,
    )


async def find_same_jobs(
    session: AsyncSession, board_id: UUID, listing: ReadListing, sketches: Mapping[str, Sketch]
) -> dict[str, UUID]:
    """The ids the listed postings are to have where they differ from the stored ones."""
    listed = {it.posting.external_id: it for it in listing.postings}
    stored = await read_stored_postings(session, board_id, tuple(listed))
    founders = await read_group_founders(
        session, board_id, tuple({it.same_job_id for it in stored})
    )
    unlisted = {it.id for it in stored if it.external_id not in listed}
    unlisted.update(it.id for it in founders if it.size > 1 and it.external_id not in listed)
    texts = await read_descriptions(session, tuple(unlisted))
    by_external_id = {it.external_id: it for it in stored}
    members = [
        _listed_member(posting, by_external_id.get(external_id), sketches)
        for external_id, posting in listed.items()
    ]
    members.extend(
        _unlisted_member(it, texts[it.id]) for it in stored if it.external_id not in listed
    )
    by_key = {member.key: member for member in members}
    grouped = group_same_jobs(
        members,
        {
            it.same_job_id: Founder(
                by_key.get(it.external_id) or _unlisted_member(it, texts.get(it.id, "")), it.size
            )
            for it in founders
        },
    )
    changed: dict[str, UUID] = {}
    pieces = batched(grouped, _TITLES_PER_THREAD_CALL, strict=False)
    while piece := await asyncio.to_thread(next, pieces, None):
        for ids in piece:
            changed.update(ids)
    return changed


def _listed_member(
    read: ReadPosting, stored: StoredPosting | None, sketches: Mapping[str, Sketch]
) -> Member:
    posting = read.posting
    description = posting.description
    ready = sketches.get(description)
    return Member(
        key=posting.external_id,
        title=posting.title,
        minimum_years=read.experience.minimum_years,
        stored=None if stored is None else stored.same_job_id,
        age=posting.external_id if stored is None else str(stored.id),
        listed=True,
        changed=stored is None
        or stored.title != posting.title
        or stored.description_digest != _digest(description),
        description=_sketching(description) if ready is None else lambda: ready,
    )


def _unlisted_member(stored: StoredPosting | GroupFounder, description: str) -> Member:
    return Member(
        key=stored.external_id,
        title=stored.title,
        minimum_years=stored.minimum_years,
        stored=stored.same_job_id,
        age=str(stored.id),
        listed=False,
        changed=False,
        description=_sketching(description),
    )


def _sketching(description: str) -> Callable[[], Sketch]:
    return partial(text_sketch, description)


def _digest(text: str) -> str:
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()
