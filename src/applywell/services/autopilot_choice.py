"""Which jobs autopilot applies to: those where nothing speaks against the person."""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from uuid import UUID

from applywell.config import Settings
from applywell.db import autopilot
from applywell.db.accounts import require_account
from applywell.db.connection import Database
from applywell.db.job_decisions import JobNotFoundError, choose_for_the_person
from applywell.schemas.autopilot import JobOffer
from applywell.schemas.job_fit import JobFit
from applywell.schemas.job_traits import PreferenceMismatch
from applywell.schemas.open_jobs import ShownJob
from applywell.services.open_jobs import NoMarketsChosenError, read_best_fits


async def choose_jobs(
    account_id: UUID, *, today: date, database: Database, settings: Settings
) -> int:
    """Says "Apply for me" to the best of them, as far as the limits allow. How many it chose."""
    async with database.unit_of_work() as session:
        rules = await autopilot.read_autopilot(session, account_id)
        room = await autopilot.room_for_jobs(session, account_id)
    if rules is None or room == 0:
        return 0
    try:
        best = await read_best_fits(
            account_id,
            today=today,
            # The AI reads no others for this person.
            limit=settings.posting_reading_jobs_per_account,
            database=database,
        )
    except NoMarketsChosenError:
        return 0
    suitable = [one.job.id for one in best if suits_for_certain(one, may_miss=rules.may_miss)]
    if not suitable:
        return 0
    chosen = 0
    async with database.unit_of_work() as session:
        # One run at a time, or two would each use up the same room.
        await require_account(session, account_id, one_at_a_time=True)
        room = await autopilot.room_for_jobs(session, account_id)
        offers = await autopilot.read_offers(session, account_id, suitable, settings.company_limit)
        for posting_id in within_limits(suitable, offers, room):
            try:
                chosen += await choose_for_the_person(session, account_id, posting_id)
            except JobNotFoundError:
                continue
    return chosen


def suits_for_certain(found: ShownJob, *, may_miss: int) -> bool:
    fit = found.fit
    return (
        not found.job.by_hand_only
        and not found.job.place_unclear
        and fit.mismatch == PreferenceMismatch()
        and not fit.years_unclear
        and (fit.years is None or fit.years.comparison == "met")
        and _meets_what_is_asked(fit, may_miss)
    )


def _meets_what_is_asked(fit: JobFit, may_miss: int) -> bool:
    """A posting that asks for nothing the profile shows gives no reason to apply."""
    if fit.requirements is None or fit.requirements.partly_read:
        return False
    asked = [one.answered for one in fit.requirements.compared]
    demanded = Counter(one.standing for one in asked if one.requirement.strength == "must")
    return (
        any(one.standing == "met" for one in asked)
        and demanded["short"] == 0
        and demanded["not_found"] + demanded["unclear"] <= may_miss
    )


def within_limits(
    suitable: Sequence[UUID], offers: Mapping[UUID, JobOffer], room: int
) -> tuple[UUID, ...]:
    """In the same order. A job without an offer is gone."""
    chosen: list[UUID] = []
    of_company: Counter[str] = Counter()
    for posting_id in suitable:
        if len(chosen) == room:
            break
        offer = offers.get(posting_id)
        if offer is None or of_company[offer.company] >= offer.room:
            continue
        of_company[offer.company] += 1
        chosen.append(posting_id)
    return tuple(chosen)
