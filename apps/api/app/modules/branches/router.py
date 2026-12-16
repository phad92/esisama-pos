import uuid

from app.core.config import get_settings
from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.middleware import rate_limiter
from app.core.time import to_utc_iso
from app.modules.access.dependencies import AuthPrincipal, require_permissions
from app.modules.branches.models import Branch, Register, Terminal, TerminalCredential
from app.modules.branches.service import (
    consume_terminal_pairing_code,
    create_branch,
    create_register,
    issue_terminal_pairing_code,
    register_terminal,
    revoke_terminal,
    rotate_terminal_secret,
)
from app.modules.subscriptions.service import issue_entitlement_snapshot_dict
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["Branches & Terminals"])


class CreateBranchRequest(BaseModel):
    code: str = Field(min_length=2, max_length=8)
    name: str = Field(min_length=2, max_length=128)
    address: str | None = None
    phone: str | None = None


class CreateRegisterRequest(BaseModel):
    branch_id: uuid.UUID
    code: str = Field(min_length=2, max_length=16)
    name: str = Field(min_length=2, max_length=128)


class RegisterTerminalRequest(BaseModel):
    branch_id: uuid.UUID
    register_id: uuid.UUID
    terminal_code: str = Field(min_length=2, max_length=8)
    device_name: str | None = None


class PairTerminalRequest(BaseModel):
    pairing_code: str = Field(min_length=8, max_length=32)
    device_name: str | None = Field(default=None, max_length=120)


@router.get("/branches", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_branches(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:read")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    branches = (
        (
            await session.execute(
                select(Branch)
                .where(Branch.tenant_id == principal.tenant_id)
                .order_by(Branch.code.asc())
            )
        )
        .scalars()
        .all()
    )
    return success_response(
        [
            {
                "id": str(b.id),
                "code": b.code,
                "name": b.name,
                "address": b.address,
                "phone": b.phone,
                "is_active": b.is_active,
            }
            for b in branches
        ],
        request,
    )


@router.post("/branches", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def create_branch_endpoint(
    request: Request,
    body: CreateBranchRequest,
    principal: AuthPrincipal = Depends(require_permissions("branches:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    b = await create_branch(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        code=body.code,
        name=body.name,
        address=body.address,
        phone=body.phone,
    )
    return success_response(
        {"id": str(b.id), "code": b.code, "name": b.name, "is_active": b.is_active},
        request,
    )


@router.get("/registers", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_registers(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:read")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    regs = (
        (
            await session.execute(
                select(Register)
                .where(Register.tenant_id == principal.tenant_id)
                .order_by(Register.code.asc())
            )
        )
        .scalars()
        .all()
    )
    return success_response(
        [
            {
                "id": str(r.id),
                "branch_id": str(r.branch_id),
                "code": r.code,
                "name": r.name,
                "is_active": r.is_active,
            }
            for r in regs
        ],
        request,
    )


@router.post("/registers", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def create_register_endpoint(
    request: Request,
    body: CreateRegisterRequest,
    principal: AuthPrincipal = Depends(require_permissions("branches:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    reg = await create_register(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        branch_id=body.branch_id,
        code=body.code,
        name=body.name,
    )
    return success_response(
        {
            "id": str(reg.id),
            "branch_id": str(reg.branch_id),
            "code": reg.code,
            "name": reg.name,
        },
        request,
    )


@router.get("/terminals", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_terminals(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:read")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    settings = get_settings()
    rows = (
        await session.execute(
            select(Terminal, Branch.code, Register.code)
            .join(Branch, Branch.id == Terminal.branch_id)
            .join(Register, Register.id == Terminal.register_id)
            .where(Terminal.tenant_id == principal.tenant_id)
            .order_by(Terminal.code.asc())
        )
    ).all()
    creds = (
        (
            await session.execute(
                select(TerminalCredential).where(
                    TerminalCredential.tenant_id == principal.tenant_id,
                    TerminalCredential.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    key_prefix_map = {c.terminal_id: c.key_prefix for c in creds}
    return success_response(
        [
            {
                "id": str(t.id),
                "branch_id": str(t.branch_id),
                "branch_code": branch_code,
                "register_id": str(t.register_id),
                "register_code": register_code,
                "code": t.code,
                "device_name": t.device_name,
                "status": t.status,
                "min_supported_version": (
                    t.min_supported_version or settings.min_supported_client_version
                ),
                "paired_at_utc": to_utc_iso(t.paired_at) if t.paired_at else None,
                "last_seen_at_utc": to_utc_iso(t.last_seen_at) if t.last_seen_at else None,
                "key_prefix": key_prefix_map.get(t.id),
            }
            for t, branch_code, register_code in rows
        ],
        request,
    )


@router.post(
    "/terminals/register",
    status_code=201,
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def register_terminal_endpoint(
    request: Request,
    body: RegisterTerminalRequest,
    principal: AuthPrincipal = Depends(require_permissions("terminals:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    terminal, branch, raw_secret = await register_terminal(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        branch_id=body.branch_id,
        register_id=body.register_id,
        terminal_code=body.terminal_code,
        device_name=body.device_name,
    )
    register = (
        await session.execute(
            select(Register).where(
                Register.id == terminal.register_id,
                Register.tenant_id == principal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    snapshot = await issue_entitlement_snapshot_dict(
        session,
        tenant_id=principal.tenant_id,
        terminal_id=terminal.id,
    )
    key_prefix = raw_secret[:12]
    return success_response(
        {
            "terminal_id": str(terminal.id),
            "terminal_code": terminal.code,
            "branch_id": str(branch.id),
            "branch_code": branch.code,
            "register_id": str(terminal.register_id),
            "key_prefix": key_prefix,
            "terminal_secret": raw_secret,
            "terminal": {
                "id": str(terminal.id),
                "branch_id": str(terminal.branch_id),
                "branch_code": branch.code,
                "register_id": str(terminal.register_id),
                "register_code": register.code if register else "",
                "code": terminal.code,
                "device_name": terminal.device_name,
                "status": terminal.status,
                "min_supported_version": (
                    terminal.min_supported_version or settings.min_supported_client_version
                ),
                "last_seen_at_utc": None,
                "key_prefix": key_prefix,
            },
            "entitlement_snapshot": snapshot,
        },
        request,
    )


@router.post(
    "/terminals/{terminal_id}/rotate-secret",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def rotate_secret_endpoint(
    request: Request,
    terminal_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require_permissions("terminals:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    await rate_limiter.check(
        f"rotate:{principal.tenant_id}:{terminal_id}",
        settings.rate_limit_auth_requests,
        settings.rate_limit_auth_window_seconds,
    )
    new_secret = await rotate_terminal_secret(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        terminal_id=terminal_id,
    )
    return success_response(
        {"terminal_id": str(terminal_id), "terminal_secret": new_secret},
        request,
    )


@router.post(
    "/terminals/{terminal_id}/revoke",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def revoke_terminal_endpoint(
    request: Request,
    terminal_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require_permissions("terminals:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    terminal = await revoke_terminal(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        terminal_id=terminal_id,
    )
    return success_response(
        {
            "id": str(terminal.id),
            "terminal_id": str(terminal.id),
            "code": terminal.code,
            "status": terminal.status,
        },
        request,
    )


@router.post(
    "/terminals/{terminal_id}/pairing-code",
    status_code=201,
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def issue_pairing_code_endpoint(
    request: Request,
    terminal_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require_permissions("terminals:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    await rate_limiter.check(
        f"pair_issue:{principal.tenant_id}:{terminal_id}",
        settings.rate_limit_auth_requests,
        settings.rate_limit_auth_window_seconds,
    )
    res = await issue_terminal_pairing_code(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        terminal_id=terminal_id,
    )
    return success_response(res, request)


@router.post("/terminals/pair", response_model=ApiSuccessEnvelope[dict[str, object]])
async def pair_terminal_endpoint(
    request: Request,
    body: PairTerminalRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"pair_consume:{client_ip}",
        settings.rate_limit_onboarding_requests,
        settings.rate_limit_onboarding_window_seconds,
    )
    res = await consume_terminal_pairing_code(
        session,
        raw_code=body.pairing_code,
        device_name=body.device_name,
        client_ip=client_ip,
    )
    return success_response(res, request)
