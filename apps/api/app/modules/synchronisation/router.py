import uuid
from datetime import UTC, datetime
from typing import Any

from app.core.config import get_settings
from app.core.db import get_db_session
from app.core.envelope import (
    ApiSuccessEnvelope,
    CursorPaginationMeta,
    decode_cursor,
    encode_cursor,
    success_response,
)
from app.core.errors import AppError, NotFoundError
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.core.uuidv7 import UUIDv7
from app.modules.access.dependencies import (
    ActorContext,
    AuthPrincipal,
    TerminalPrincipal,
    get_actor_context,
    get_terminal_principal,
    require_permissions,
)
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Branch, Terminal
from app.modules.synchronisation.models import (
    SyncConflict,
    SyncCursor,
    SyncDevice,
    SyncQuarantine,
)
from app.modules.synchronisation.service import (
    acknowledge_sync_cursor,
    build_bootstrap_payload,
    build_changes_payload,
    evaluate_client_compatibility,
    process_sync_push,
    retry_quarantined_operation,
)
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/sync", tags=["Synchronisation"])


class SyncPushOpIn(BaseModel):
    operation_id: UUIDv7
    idempotency_key: str = Field(min_length=8, max_length=128)
    event_type: str = Field(min_length=3, max_length=48)
    event_schema_version: int = Field(default=1, ge=1)
    occurred_at_utc: str
    payload: dict[str, object]


class SyncPushRequest(BaseModel):
    terminal_id: uuid.UUID
    client_time_utc: str
    operations: list[SyncPushOpIn] = Field(max_length=50)


class SyncAckRequest(BaseModel):
    stream: str = "changes"
    stream_name: str | None = None
    cursor: str


class ResolveConflictRequest(BaseModel):
    resolution_notes: str = Field(min_length=2, max_length=500)


@router.get("/bootstrap", response_model=ApiSuccessEnvelope[dict[str, object]])
async def get_sync_bootstrap(
    request: Request,
    response: Response,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=200),
    terminal: TerminalPrincipal = Depends(get_terminal_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    compat = evaluate_client_compatibility(
        terminal.client_version,
        settings.min_supported_client_version,
        settings.latest_client_version,
    )
    response.headers["X-Esisama-Min-Client-Version"] = settings.min_supported_client_version
    response.headers["X-Esisama-Latest-Client-Version"] = settings.latest_client_version
    if compat == "UNSUPPORTED":
        raise AppError(
            "CLIENT_UPGRADE_REQUIRED",
            (
                f"Client version {terminal.client_version} is below minimum supported "
                f"{settings.min_supported_client_version}."
            ),
            status_code=426,
            details={"min_supported_version": settings.min_supported_client_version},
        )

    min_ver = 0
    if cursor:
        decoded = decode_cursor(cursor)
        min_ver = int(decoded.get("cat_version", 0))

    boot = await build_bootstrap_payload(
        session, terminal=terminal, min_version=min_ver, limit=limit
    )
    cursor_state: dict[str, Any] = boot.pop("cursor_state")
    next_cursor = encode_cursor(cursor_state)
    has_more = bool(boot.pop("has_more"))
    boot["pagination"] = CursorPaginationMeta(
        cursor=cursor, next_cursor=next_cursor, has_more=has_more, limit=limit
    ).model_dump()
    return success_response(boot, request)


@router.get("/changes", response_model=ApiSuccessEnvelope[dict[str, object]])
async def get_sync_changes(
    request: Request,
    response: Response,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=200),
    terminal: TerminalPrincipal = Depends(get_terminal_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    compat = evaluate_client_compatibility(
        terminal.client_version,
        settings.min_supported_client_version,
        settings.latest_client_version,
    )
    response.headers["X-Esisama-Min-Client-Version"] = settings.min_supported_client_version
    response.headers["X-Esisama-Latest-Client-Version"] = settings.latest_client_version
    if compat == "UNSUPPORTED":
        raise AppError(
            "CLIENT_UPGRADE_REQUIRED",
            "Desktop client upgrade required before pulling new changes.",
            status_code=426,
        )

    since_utc = datetime(1970, 1, 1, tzinfo=UTC)
    min_cat_ver = 0
    if cursor:
        decoded = decode_cursor(cursor)
        if decoded.get("since_utc"):
            since_utc = ensure_utc(
                datetime.fromisoformat(str(decoded["since_utc"]).replace("Z", "+00:00"))
            )
        min_cat_ver = int(decoded.get("cat_version", 0))

    changes = await build_changes_payload(
        session,
        terminal=terminal,
        since_utc=since_utc,
        min_cat_version=min_cat_ver,
        limit=limit,
    )
    next_state: dict[str, Any] = changes.pop("next_state")
    next_cursor = encode_cursor(next_state)
    changes["pagination"] = CursorPaginationMeta(
        cursor=cursor, next_cursor=next_cursor, has_more=False, limit=limit
    ).model_dump()
    return success_response(changes, request)


@router.post("/push", response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_sync_push(
    request: Request,
    response: Response,
    body: SyncPushRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    terminal: TerminalPrincipal = Depends(get_terminal_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    """
    Push offline outbox operations to cloud.
    Accepts queued sales even when client version is UNSUPPORTED (426 grace per ADR-008)
    and even when subscription expired (non-destructive drain per ADR-007).
    """
    if not idempotency_key:
        raise AppError(
            "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required.", status_code=400
        )
    settings = get_settings()
    response.headers["X-Esisama-Min-Client-Version"] = settings.min_supported_client_version
    response.headers["X-Esisama-Latest-Client-Version"] = settings.latest_client_version

    result = await process_sync_push(
        session,
        terminal=terminal,
        operations=[op.model_dump(mode="json") for op in body.operations],
        batch_idempotency_key=idempotency_key,
    )
    return success_response(result, request)


@router.post("/ack", response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_sync_ack(
    request: Request,
    body: SyncAckRequest,
    terminal: TerminalPrincipal = Depends(get_terminal_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    stream_key = body.stream_name or body.stream
    await acknowledge_sync_cursor(
        session,
        terminal=terminal,
        stream_key=stream_key,
        cursor=body.cursor,
    )
    return success_response({"acknowledged": True, "stream": stream_key}, request)


@router.get("/devices", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_sync_devices(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("sync:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    settings = get_settings()
    device_rows = (
        await session.execute(
            select(SyncDevice, Terminal, Branch)
            .join(Terminal, Terminal.id == SyncDevice.terminal_id)
            .join(Branch, Branch.id == Terminal.branch_id)
            .where(SyncDevice.tenant_id == principal.tenant_id)
            .order_by(SyncDevice.last_sync_at.desc())
        )
    ).all()
    cursor_rows = (
        (
            await session.execute(
                select(SyncCursor).where(SyncCursor.tenant_id == principal.tenant_id)
            )
        )
        .scalars()
        .all()
    )
    cursor_map: dict[uuid.UUID, SyncCursor] = {}
    for cur in cursor_rows:
        existing = cursor_map.get(cur.terminal_id)
        if existing is None or cur.stream == "changes" or cur.last_sync_at > existing.last_sync_at:
            cursor_map[cur.terminal_id] = cur

    items: list[dict[str, object]] = []
    for device, term, branch in device_rows:
        matched_cursor = cursor_map.get(term.id)
        compat = evaluate_client_compatibility(
            device.client_version,
            term.min_supported_version or settings.min_supported_client_version,
            settings.latest_client_version,
        )
        items.append(
            {
                "terminal_id": str(term.id),
                "terminal_code": term.code,
                "branch_code": branch.code,
                "client_version": device.client_version,
                "compatibility_status": compat,
                "last_cursor": matched_cursor.last_cursor if matched_cursor else None,
                "last_sync_at_utc": to_utc_iso(device.last_sync_at),
                "last_sync_status": device.last_sync_status,
                "last_successful_bootstrap_at_utc": (
                    to_utc_iso(device.last_successful_bootstrap_at)
                    if device.last_successful_bootstrap_at
                    else None
                ),
                "last_catalogue_sync_at_utc": (
                    to_utc_iso(device.last_catalogue_sync_at)
                    if device.last_catalogue_sync_at
                    else None
                ),
                "last_cashier_sync_at_utc": (
                    to_utc_iso(device.last_cashier_sync_at) if device.last_cashier_sync_at else None
                ),
                "last_seen_at_utc": (
                    to_utc_iso(device.last_seen_at) if device.last_seen_at else None
                ),
                "pending_outbox_estimate": 0,
            }
        )
    return success_response(items, request)


@router.get("/conflicts", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_sync_conflicts(
    request: Request,
    status: str | None = Query(default=None),
    principal: AuthPrincipal = Depends(require_permissions("sync:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    stmt = (
        select(SyncConflict, Terminal.code)
        .join(Terminal, Terminal.id == SyncConflict.terminal_id)
        .where(SyncConflict.tenant_id == principal.tenant_id)
        .order_by(SyncConflict.created_at.desc())
    )
    if status:
        stmt = stmt.where(SyncConflict.status == status)
    rows = (await session.execute(stmt)).all()
    return success_response(
        [
            {
                "id": str(c.id),
                "terminal_id": str(c.terminal_id),
                "terminal_code": terminal_code,
                "conflict_type": c.conflict_type,
                "entity_type": c.entity_type,
                "entity_id": str(c.entity_id),
                "detail": c.detail_json,
                "status": c.status,
                "created_at_utc": to_utc_iso(c.created_at),
            }
            for c, terminal_code in rows
        ],
        request,
    )


@router.post(
    "/conflicts/{conflict_id}/resolve",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def resolve_sync_conflict(
    request: Request,
    conflict_id: uuid.UUID,
    body: ResolveConflictRequest,
    principal: AuthPrincipal = Depends(require_permissions("sync:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    conflict = (
        await session.execute(
            select(SyncConflict).where(
                SyncConflict.id == conflict_id,
                SyncConflict.tenant_id == principal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not conflict:
        raise NotFoundError("CONFLICT_NOT_FOUND", "Sync conflict not found.")
    conflict.status = "RESOLVED"
    conflict.resolved_by = principal.user_id
    conflict.resolution_notes = body.resolution_notes
    conflict.resolved_at = utc_now()
    await session.flush()
    await record_audit_event(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        action="SYNC_CONFLICT_RESOLVED",
        entity_type="sync_conflict",
        entity_id=conflict.id,
        metadata={"resolution_notes": body.resolution_notes},
    )
    return success_response({"id": str(conflict.id), "status": conflict.status}, request)


@router.get("/quarantine", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_sync_quarantine(
    request: Request,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    rows = (
        await session.execute(
            select(SyncQuarantine, Terminal.code)
            .join(Terminal, Terminal.id == SyncQuarantine.terminal_id)
            .where(SyncQuarantine.tenant_id == actor.tenant_id)
            .order_by(SyncQuarantine.last_attempt_at.desc())
        )
    ).all()
    return success_response(
        [
            {
                "id": str(q.id),
                "terminal_id": str(q.terminal_id),
                "terminal_code": terminal_code,
                "operation_id": str(q.operation_id),
                "event_type": q.event_type,
                "payload_json": q.payload_json,
                "failure_reason": q.failure_reason,
                "attempt_count": q.attempt_count,
                "attempt_history": q.attempt_history_json,
                "status": q.status,
                "last_attempt_at_utc": to_utc_iso(q.last_attempt_at),
            }
            for q, terminal_code in rows
        ],
        request,
    )


@router.post(
    "/quarantine/{operation_id}/retry",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def retry_quarantine(
    request: Request,
    operation_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    q_row = await retry_quarantined_operation(
        session,
        tenant_id=actor.tenant_id,
        operation_id=operation_id,
        actor_user_id=actor.user_id,
    )
    return success_response(
        {
            "operation_id": str(q_row.operation_id),
            "status": q_row.status,
            "attempt_count": q_row.attempt_count,
            "attempt_history": q_row.attempt_history_json,
            "failure_reason": q_row.failure_reason,
        },
        request,
    )
