from collections.abc import Callable, Collection, Sequence
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import Select, and_, delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.models import ProfileFactRecord
from applywell.db.skill_matches import mark_skills_changed
from applywell.schemas.career import CAREER_KINDS, Education, Job
from applywell.schemas.career_facts import CareerCounts
from applywell.schemas.profile import (
    SINGLE_VALUE_KINDS,
    BasicFact,
    ConfirmedFact,
    Fact,
    FactValue,
    ProposedFact,
    SettledFact,
)

_SKILL: Final = "skill"
_REPLACED = (
    ProfileFactRecord.id,
    ProfileFactRecord.value,
    ProfileFactRecord.source,
    ProfileFactRecord.evidence,
    ProfileFactRecord.doubts,
    ProfileFactRecord.confirmed_at,
    ProfileFactRecord.updated_at,
)


class ShownFactsChangedError(Exception):
    def __init__(self) -> None:
        super().__init__("what was to be confirmed at once is no longer as it was shown")


class FactNotFoundError(Exception):
    def __init__(self) -> None:
        super().__init__("there is no such fact")


class FactKindMismatchError(Exception):
    def __init__(self) -> None:
        super().__init__("a correction must be of the same kind as the fact")


class UnreadableFactError(Exception):
    def __init__(self, fact_id: UUID, kind: str) -> None:
        super().__init__(f"the stored fact {fact_id} of kind {kind!r} does not fit its model")


async def list_facts_including_unconfirmed(
    session: AsyncSession, account_id: UUID, *, kind: str | None = None
) -> tuple[Fact, ...]:
    facts = (
        select(ProfileFactRecord)
        .where(ProfileFactRecord.account_id == account_id)
        .order_by(ProfileFactRecord.kind, ProfileFactRecord.id)
    )
    if kind is not None:
        facts = facts.where(ProfileFactRecord.kind == kind)
    return tuple(_read(Fact, record) for record in await session.scalars(facts))


async def find_newest_fact_id(session: AsyncSession, account_id: UUID, kind: str) -> UUID | None:
    return await session.scalar(
        select(ProfileFactRecord.id)
        .where(ProfileFactRecord.account_id == account_id, ProfileFactRecord.kind == kind)
        .order_by(ProfileFactRecord.id.desc())
        .limit(1)
    )


async def count_facts_of_kind(session: AsyncSession, account_id: UUID, kind: str) -> int:
    counted = await session.execute(
        select(func.count())
        .select_from(ProfileFactRecord)
        .where(ProfileFactRecord.account_id == account_id, ProfileFactRecord.kind == kind)
    )
    return counted.scalar_one()


async def find_equal_fact(
    session: AsyncSession, account_id: UUID, value: Job | Education
) -> Fact | None:
    """The newest fact whose value the model reads as equal to this one.

    A stored value may leave out what its model fills in by default.
    """
    defaults = _stored_value(type(value).model_construct())
    stored = literal(defaults, JSONB).concat(ProfileFactRecord.value)
    record = await session.scalar(
        select(ProfileFactRecord)
        .where(
            ProfileFactRecord.account_id == account_id,
            ProfileFactRecord.kind == value.kind,
            func.jsonb_strip_nulls(stored, type_=JSONB)
            == func.jsonb_strip_nulls(literal(_stored_value(value), JSONB), type_=JSONB),
        )
        .order_by(ProfileFactRecord.id.desc())
        .limit(1)
    )
    return None if record is None else _read(Fact, record)


async def list_confirmed_facts(
    session: AsyncSession, account_id: UUID, *, kinds: Collection[str] | None = None
) -> tuple[ConfirmedFact, ...]:
    """Those of every kind, unless only some kinds are asked for."""
    facts = _confirmed_facts(account_id)
    if kinds is not None:
        facts = facts.where(ProfileFactRecord.kind.in_(kinds))
    records = await session.scalars(facts)
    return tuple(_read(ConfirmedFact, record) for record in records)


async def list_settled_facts(session: AsyncSession, account_id: UUID) -> tuple[SettledFact, ...]:
    records = await session.scalars(_confirmed_facts(account_id))
    return tuple(_settled(record) for record in records)


async def list_confirmed_skills(
    session: AsyncSession, account_id: UUID
) -> tuple[ConfirmedFact, ...]:
    """In the order the person confirmed them."""
    records = await session.scalars(
        select(ProfileFactRecord)
        .where(
            ProfileFactRecord.account_id == account_id,
            ProfileFactRecord.kind == _SKILL,
            ProfileFactRecord.confirmed_at.is_not(None),
        )
        .order_by(ProfileFactRecord.confirmed_at, ProfileFactRecord.id)
    )
    return tuple(_read(ConfirmedFact, record) for record in records)


async def save_user_fact(
    session: AsyncSession, account_id: UUID, value: FactValue
) -> ConfirmedFact:
    await require_account(session, account_id)
    await _mark_if_skills(session, account_id, value.kind)
    written = await _write(session, account_id, value, proposal=None)
    if written is not None:
        return _read(ConfirmedFact, written)
    stored = await session.scalars(_single_fact(account_id, value.kind))
    return await _confirm_as_stored(session, stored.one())


async def save_user_facts(
    session: AsyncSession, account_id: UUID, values: Sequence[FactValue]
) -> None:
    # The order proposals are written in, so that a save and a proposal cannot deadlock.
    for value in sorted(values, key=lambda value: value.kind):
        await save_user_fact(session, account_id, value)


async def add_user_facts(
    session: AsyncSession, account_id: UUID, values: Sequence[FactValue]
) -> tuple[ConfirmedFact, ...]:
    """Each is stored as a fact of its own, so none may be of a kind that is kept once."""
    await require_account(session, account_id)
    await _mark_if_skills(session, account_id, *(value.kind for value in values))
    records = await session.scalars(
        insert(ProfileFactRecord).values(confirmed_at=func.now()).returning(ProfileFactRecord),
        [_columns(account_id, value, None) for value in values],
    )
    return tuple(_read(ConfirmedFact, record) for record in records)


async def add_proposed_facts(
    session: AsyncSession, account_id: UUID, proposals: Sequence[ProposedFact]
) -> tuple[Fact, ...]:
    await require_account(session, account_id)
    single = [proposal for proposal in proposals if proposal.value.kind in SINGLE_VALUE_KINDS]
    many = [proposal for proposal in proposals if proposal.value.kind not in SINGLE_VALUE_KINDS]
    stored: list[Fact] = []
    taken: set[str] = set()
    # One order for every batch, so two of them cannot each hold the row the other waits for.
    for proposal in sorted(single, key=lambda proposal: proposal.value.kind):
        kind = proposal.value.kind
        if kind in taken:
            continue
        taken.add(kind)
        written = await _write(session, account_id, proposal.value, proposal)
        if written is None:
            unconfirmed = _single_fact(account_id, kind).where(
                ProfileFactRecord.confirmed_at.is_(None)
            )
            written = await session.scalar(unconfirmed)
        if written is not None:
            stored.append(_read(Fact, written))
    return (*stored, *await _add_all(session, account_id, many))


async def replace_resume_facts(
    session: AsyncSession,
    account_id: UUID,
    new_facts: Callable[[Sequence[SettledFact]], Sequence[ProposedFact]],
) -> None:
    """`new_facts` is given what the person settled, so that it can tell what repeats it."""
    await discard_unconfirmed_resume_facts(session, account_id)
    settled = await list_settled_facts(session, account_id)
    await add_proposed_facts(session, account_id, new_facts(settled))


async def discard_unconfirmed_resume_facts(session: AsyncSession, account_id: UUID) -> None:
    await require_account(session, account_id)
    # Locked in the order facts are written in, so that a save and this cannot deadlock.
    unconfirmed = await session.scalars(
        select(ProfileFactRecord.id)
        .where(
            ProfileFactRecord.account_id == account_id,
            ProfileFactRecord.source == "resume",
            ProfileFactRecord.confirmed_at.is_(None),
        )
        .order_by(ProfileFactRecord.kind, ProfileFactRecord.id)
        .with_for_update()
    )
    await session.execute(
        delete(ProfileFactRecord).where(ProfileFactRecord.id.in_(unconfirmed.all()))
    )


async def confirm_fact(
    session: AsyncSession,
    account_id: UUID,
    fact_id: UUID,
    correction: FactValue | None,
    *,
    kept_of: Callable[[Sequence[FactValue]], Sequence[FactValue]],
) -> ConfirmedFact:
    """`kept_of` is given every value the corrected fact has had, oldest first."""
    await require_account(session, account_id)
    record = await session.scalar(
        select(ProfileFactRecord)
        .where(ProfileFactRecord.id == fact_id, ProfileFactRecord.account_id == account_id)
        .with_for_update()
    )
    if record is None:
        raise FactNotFoundError
    if correction is not None and correction.kind != record.kind:
        raise FactKindMismatchError
    await _mark_if_skills(session, account_id, record.kind)
    if correction is None or correction == _read(Fact, record).value:
        return await _confirm_as_stored(session, record)
    settled = _settled(record)
    former_values = kept_of((*settled.former_values, settled.value))
    return await _confirm(
        session,
        fact_id,
        {
            "id": func.uuidv7(),
            "value": _stored_value(correction),
            "source": "user",
            "evidence": None,
            "former_values": [_stored_value(value) for value in former_values],
        },
    )


async def confirm_certain_facts(
    session: AsyncSession, account_id: UUID, fact_ids: Collection[UUID]
) -> int:
    await require_account(session, account_id)
    # Locked in the order facts are written in, so that a new reading and this cannot deadlock.
    result = await session.execute(
        select(
            ProfileFactRecord.id,
            ProfileFactRecord.confirmed_at.is_not(None),
            func.cardinality(ProfileFactRecord.doubts) > 0,
            ProfileFactRecord.kind,
        )
        .where(
            ProfileFactRecord.account_id == account_id,
            ProfileFactRecord.id.in_(fact_ids),
            ProfileFactRecord.kind.in_(CAREER_KINDS),
        )
        .order_by(ProfileFactRecord.kind, ProfileFactRecord.id)
        .with_for_update()
    )
    found = result.all()
    if len(found) < len(set(fact_ids)) or any(doubted for _, _, doubted, _ in found):
        raise ShownFactsChangedError
    waiting = [fact_id for fact_id, confirmed, _, _ in found if not confirmed]
    await _mark_if_skills(
        session, account_id, *(kind for _, confirmed, _, kind in found if not confirmed)
    )
    await session.execute(
        update(ProfileFactRecord)
        .where(ProfileFactRecord.id.in_(waiting))
        .values(confirmed_at=func.now(), updated_at=func.now()),
        execution_options={"synchronize_session": False},
    )
    return len(waiting)


async def count_career_facts(session: AsyncSession, account_id: UUID) -> CareerCounts:
    kind = ProfileFactRecord.kind
    result = await session.execute(
        select(kind, func.count(), func.count(ProfileFactRecord.confirmed_at))
        .where(ProfileFactRecord.account_id == account_id, kind.in_((*CAREER_KINDS, *BasicFact)))
        .group_by(kind)
    )
    counted = {row[0]: (row[1], row[2]) for row in result}
    career = {one: counted[one] for one in CAREER_KINDS if one in counted}
    listed = sum(every for every, _ in career.values())
    confirmed = {one: sure for one, (_, sure) in career.items() if sure}
    return CareerCounts(
        listed=listed,
        waiting=listed - sum(confirmed.values()),
        confirmed=confirmed,
        has_basics=all(counted.get(basic, (0, 0))[1] for basic in BasicFact),
    )


async def delete_fact(session: AsyncSession, account_id: UUID, fact_id: UUID) -> None:
    await require_account(session, account_id)
    deleted = await session.scalar(
        delete(ProfileFactRecord)
        .where(ProfileFactRecord.id == fact_id, ProfileFactRecord.account_id == account_id)
        .returning(ProfileFactRecord.kind)
    )
    if deleted is None:
        raise FactNotFoundError
    await _mark_if_skills(session, account_id, deleted)


async def _mark_if_skills(session: AsyncSession, account_id: UUID, *kinds: str) -> None:
    if _SKILL in kinds:
        await mark_skills_changed(session, account_id)


def _confirmed_facts(account_id: UUID) -> Select[ProfileFactRecord]:
    return (
        select(ProfileFactRecord)
        .where(
            ProfileFactRecord.account_id == account_id,
            ProfileFactRecord.confirmed_at.is_not(None),
        )
        .order_by(ProfileFactRecord.kind, ProfileFactRecord.id)
    )


def _single_fact(account_id: UUID, kind: str) -> Select[ProfileFactRecord]:
    return select(ProfileFactRecord).where(
        ProfileFactRecord.account_id == account_id, ProfileFactRecord.kind == kind
    )


async def _confirm_as_stored(session: AsyncSession, record: ProfileFactRecord) -> ConfirmedFact:
    if record.confirmed_at is not None:
        return _read(ConfirmedFact, record)
    return await _confirm(session, record.id, {})


async def _confirm(
    session: AsyncSession, fact_id: UUID, changes: dict[str, object]
) -> ConfirmedFact:
    changed = await session.scalars(
        update(ProfileFactRecord)
        .where(ProfileFactRecord.id == fact_id)
        .values(**changes, doubts=[], confirmed_at=func.now(), updated_at=func.now())
        .returning(ProfileFactRecord),
        execution_options={"populate_existing": True, "synchronize_session": False},
    )
    return _read(ConfirmedFact, changed.one())


async def _add_all(
    session: AsyncSession, account_id: UUID, proposals: Sequence[ProposedFact]
) -> list[Fact]:
    if not proposals:
        return []
    records = await session.scalars(
        insert(ProfileFactRecord).returning(ProfileFactRecord),
        [_columns(account_id, proposal.value, proposal) for proposal in proposals],
    )
    # One statement returns rows in any order, but their ids increase in the order given.
    return [_read(Fact, record) for record in sorted(records, key=lambda record: record.id)]


async def _write(
    session: AsyncSession, account_id: UUID, value: FactValue, proposal: ProposedFact | None
) -> ProfileFactRecord | None:
    """Without a proposal the value is what the person typed, and so confirmed."""
    typed_by_the_person = proposal is None
    statement = insert(ProfileFactRecord).values(
        **_columns(account_id, value, proposal),
        confirmed_at=func.now() if typed_by_the_person else None,
    )
    if value.kind in SINGLE_VALUE_KINDS:
        offered = statement.excluded
        other_value = ProfileFactRecord.value.is_distinct_from(offered["value"])
        other_proposal = and_(
            ProfileFactRecord.confirmed_at.is_(None),
            or_(
                other_value,
                ProfileFactRecord.evidence.is_distinct_from(offered["evidence"]),
                ProfileFactRecord.doubts.is_distinct_from(offered["doubts"]),
            ),
        )
        # A row that is not updated is still locked, so it can be read back as it is.
        statement = statement.on_conflict_do_update(
            index_elements=[ProfileFactRecord.account_id],
            # Postgres matches the partial index only against a constant, not a parameter.
            index_where=ProfileFactRecord.kind == literal(value.kind, literal_execute=True),
            # A new id, so that nobody can confirm or cite a value they have not seen.
            set_={column.key: offered[column.key] for column in _REPLACED},
            where=other_value if typed_by_the_person else other_proposal,
        )
    return await session.scalar(statement.returning(ProfileFactRecord))


def _columns(
    account_id: UUID, value: FactValue, proposal: ProposedFact | None
) -> dict[str, object]:
    return {
        "account_id": account_id,
        "kind": value.kind,
        "value": _stored_value(value),
        "source": "user" if proposal is None else "resume",
        "evidence": None if proposal is None else proposal.evidence,
        "doubts": [] if proposal is None else [doubt.value for doubt in proposal.doubts],
    }


def _stored_value(value: FactValue) -> dict[str, object]:
    return value.model_dump(mode="json", exclude={"kind"})


def _read[FactT: Fact](model: type[FactT], record: ProfileFactRecord) -> FactT:
    return _validated(
        model,
        record,
        {
            "id": record.id,
            "value": _with_kind(record, record.value),
            "source": record.source,
            "evidence": record.evidence,
            "doubts": record.doubts,
            "confirmed_at": record.confirmed_at,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
        },
    )


def _settled(record: ProfileFactRecord) -> SettledFact:
    former_values = [_with_kind(record, value) for value in record.former_values]
    return _validated(
        SettledFact,
        record,
        {"value": _with_kind(record, record.value), "former_values": former_values},
    )


def _with_kind(record: ProfileFactRecord, stored: dict[str, object]) -> dict[str, object]:
    return {**stored, "kind": record.kind}


def _validated[ModelT: BaseModel](
    model: type[ModelT], record: ProfileFactRecord, stored: dict[str, object]
) -> ModelT:
    try:
        return model.model_validate(stored)
    except ValidationError:
        raise UnreadableFactError(record.id, record.kind) from None
