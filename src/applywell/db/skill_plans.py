from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import SkillPlanRecord
from applywell.schemas.skill_demand import PlannedSkill

_PLAN = SkillPlanRecord


async def list_skill_plans(session: AsyncSession, account_id: UUID) -> tuple[PlannedSkill, ...]:
    """The newest first."""
    planned = await session.execute(
        select(_PLAN.name, _PLAN.kind, _PLAN.plan)
        .where(_PLAN.account_id == account_id)
        .order_by(_PLAN.planned_at.desc(), _PLAN.name)
    )
    return tuple(PlannedSkill.model_validate(row) for row in planned.mappings())


async def count_other_skill_plans(session: AsyncSession, account_id: UUID, name: str) -> int:
    query = (
        select(func.count())
        .select_from(_PLAN)
        .where(_PLAN.account_id == account_id, _PLAN.name != name)
    )
    return (await session.execute(query)).scalar_one()


async def keep_skill_plan(session: AsyncSession, account_id: UUID, skill: PlannedSkill) -> None:
    statement = insert(_PLAN).values(account_id=account_id, **skill.model_dump())
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[_PLAN.account_id, _PLAN.name],
            set_={
                "kind": statement.excluded.kind,
                "plan": statement.excluded.plan,
                "planned_at": func.now(),
            },
        )
    )


async def forget_skill_plan(session: AsyncSession, account_id: UUID, name: str) -> None:
    await session.execute(delete(_PLAN).where(_PLAN.account_id == account_id, _PLAN.name == name))
