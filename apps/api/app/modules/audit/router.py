import uuid
from datetime import datetime
from typing import Any

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.modules.access.dependencies import AuthPrincipal, require_permissions
from app.modules.audit.service import list_audit_events
from app.modules.identity.models import User
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/audit", tags=["Audit"])


class AuditEventOut(BaseModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    branch_id: uuid.UUID | None
    terminal_id: uuid.UUID | None
    actor_user_id: uuid.UUID | None
    actor_name: str | None = None
    action: str
    entity_type: str | None
    entity_id: uuid.UUID | None
    metadata_json: dict[str, Any]
    occurred_at_utc: datetime


@router.get("/events", response_model=ApiSuccessEnvelope[list[AuditEventOut]])
async def get_audit_events(
    request: Request,
    action: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    principal: AuthPrincipal = Depends(require_permissions("audit:view")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[AuditEventOut]]:
    events = await list_audit_events(
        session, tenant_id=principal.tenant_id, action=action, limit=limit
    )
    actor_ids = {ev.actor_user_id for ev in events if ev.actor_user_id is not None}
    user_map: dict[uuid.UUID, str] = {}
    if actor_ids:
        user_rows = (
            await session.execute(select(User.id, User.full_name).where(User.id.in_(actor_ids)))
        ).all()
        user_map = {uid: full_name for uid, full_name in user_rows}
    items = [
        AuditEventOut(
            id=ev.id,
            tenant_id=ev.tenant_id,
            branch_id=ev.branch_id,
            terminal_id=ev.terminal_id,
            actor_user_id=ev.actor_user_id,
            actor_name=user_map.get(ev.actor_user_id) if ev.actor_user_id else None,
            action=ev.action,
            entity_type=ev.entity_type,
            entity_id=ev.entity_id,
            metadata_json=ev.metadata_json,
            occurred_at_utc=ev.occurred_at_utc,
        )
        for ev in events
    ]
    return success_response(items, request)
