from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.clock import from_now, lease_until
from applywell.db.job_decisions import wants_to_apply
from applywell.db.models import (
    ApplicationFormRecord,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
)
from applywell.schemas.application_forms import (
    PLATFORMS_TO_APPLY_ON,
    ApplicationForm,
    FormClaim,
)
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import FeedFailure

_FORM = ApplicationFormRecord


async def postings_with_a_form_to_read(session: AsyncSession, limit: int) -> Sequence[UUID]:
    """Those someone wants to apply to, whose form can be read."""
    due = await session.scalars(
        select(JobPostingRecord.id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .join(JobDecisionRecord, JobDecisionRecord.posting_id == JobPostingRecord.id)
        .outerjoin(_FORM, _FORM.posting_id == JobPostingRecord.id)
        .where(
            JobBoardRecord.platform.in_(PLATFORMS_TO_APPLY_ON),
            wants_to_apply(),
            or_(_FORM.posting_id.is_(None), _FORM.next_reading_at <= func.now()),
        )
        .group_by(JobPostingRecord.id)
        .order_by(func.min(JobDecisionRecord.decided_at), JobPostingRecord.id)
        .limit(limit)
    )
    return due.all()


async def claim_form_reading(
    session: AsyncSession, posting_id: UUID, lease_seconds: float
) -> FormClaim | None:
    lease_end = lease_until(lease_seconds)
    claimed = await session.execute(
        insert(_FORM)
        .values(posting_id=posting_id, next_reading_at=lease_end, unfinished_claims=1)
        .on_conflict_do_update(
            index_elements=[_FORM.posting_id],
            set_={
                "next_reading_at": lease_end,
                "unfinished_claims": _FORM.unfinished_claims + 1,
            },
            where=_FORM.next_reading_at <= func.clock_timestamp(),
        )
        .returning(_FORM.next_reading_at, _FORM.unfinished_claims)
    )
    row = claimed.one_or_none()
    if row is None:
        return None
    leased_until, attempt = row
    found = await session.execute(
        select(
            JobBoardRecord.platform,
            JobBoardRecord.name,
            JobBoardRecord.region,
            JobPostingRecord.external_id,
        )
        .join(JobPostingRecord, JobPostingRecord.board_id == JobBoardRecord.id)
        .where(JobPostingRecord.id == posting_id)
    )
    platform, name, region, job_id = found.one()
    return FormClaim(
        posting_id=posting_id,
        board=JobBoardAddress(platform=platform, name=name, region=region),
        job_id=job_id,
        leased_until=leased_until,
        attempt=attempt,
    )


async def keep_form(session: AsyncSession, claim: FormClaim, form: ApplicationForm) -> None:
    await _end_claim(
        session,
        claim,
        next_reading_at=None,
        read_at=func.clock_timestamp(),
        failure=None,
        form=form.model_dump(mode="json"),
    )


async def record_form_failure(
    session: AsyncSession, claim: FormClaim, failure: FeedFailure, retry_seconds: float
) -> None:
    await _end_claim(session, claim, next_reading_at=from_now(retry_seconds), failure=failure)


async def _end_claim(session: AsyncSession, claim: FormClaim, **outcome: object) -> None:
    # The lease end identifies the claim: a newer claim has replaced it.
    await session.execute(
        update(_FORM)
        .where(_FORM.posting_id == claim.posting_id, _FORM.next_reading_at == claim.leased_until)
        .values(unfinished_claims=0, **outcome)
    )


async def find_form(session: AsyncSession, posting_id: UUID) -> ApplicationForm | None:
    stored = await session.scalar(select(_FORM.form).where(_FORM.posting_id == posting_id))
    return None if stored is None else ApplicationForm.model_validate(stored)


async def replace_form(session: AsyncSession, posting_id: UUID, form: ApplicationForm) -> None:
    """With what the employer asks now, after it was read before."""
    await session.execute(
        update(_FORM)
        .where(_FORM.posting_id == posting_id, _FORM.read_at.is_not(None))
        .values(form=form.model_dump(mode="json"), read_at=func.clock_timestamp())
    )
