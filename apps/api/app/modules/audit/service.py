import uuid
from typing import Any

from app.core.time import utc_now
from app.modules.audit.models import AuditEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def record_audit_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action: str,
    actor_user_id: uuid.UUID | None = None,
    branch_id: uuid.UUID | None = None,
    terminal_id: uuid.UUID | None = None,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    """Append an immutable audit event inside the caller's transaction."""
    event = AuditEvent(
        tenant_id=tenant_id,
        branch_id=branch_id,
        terminal_id=terminal_id,
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        metadata_json=metadata or {},
        occurred_at_utc=utc_now(),
    )
    session.add(event)
    await session.flush()
    return event


async def list_audit_events(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action: str | None = None,
    limit: int = 100,
) -> list[AuditEvent]:
    stmt = (
        select(AuditEvent)
        .where(AuditEvent.tenant_id == tenant_id)
        .order_by(AuditEvent.occurred_at_utc.desc(), AuditEvent.id.desc())
        .limit(limit)
    )
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    res = await session.execute(stmt)
    return list(res.scalars().all())
