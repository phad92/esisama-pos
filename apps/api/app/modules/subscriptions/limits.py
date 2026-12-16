import uuid

from app.core.errors import ForbiddenError
from app.modules.subscriptions.models import Plan, Subscription
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def check_entitlement_limit(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    limit_key: str,
    current_count: int,
) -> None:
    """Enforce data-driven plan quantitative limit (e.g. max_branches, max_terminals, max_users)."""
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not sub:
        return
    plan = (await session.execute(select(Plan).where(Plan.id == sub.plan_id))).scalar_one_or_none()
    if not plan:
        return
    limit_val = plan.limits_json.get(limit_key)
    if limit_val is not None and current_count >= int(limit_val):
        raise ForbiddenError(
            "ENTITLEMENT_LIMIT_EXCEEDED",
            f"Plan limit reached for {limit_key} ({limit_val}).",
            details={"limit_key": limit_key, "limit": int(limit_val), "current": current_count},
        )
