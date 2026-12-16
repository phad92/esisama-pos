import uuid
from typing import Literal

from app.core.config import get_settings
from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.middleware import rate_limiter
from app.modules.access.dependencies import (
    AuthPrincipal,
    get_current_principal,
    load_user_roles_and_permissions,
    require_permissions,
)
from app.modules.access.models import TenantMembership
from app.modules.branches.models import Branch
from app.modules.identity.models import User
from app.modules.identity.service import (
    authenticate_user,
    create_tenant_user,
    logout_user_tokens,
    rotate_refresh_token,
    update_membership_status_or_pin,
)
from app.modules.tenancy.models import Tenant, TenantSettings
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["Identity & Access"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=6, max_length=256)
    tenant_id: uuid.UUID | None = None


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=16, max_length=256)


class LogoutRequest(BaseModel):
    refresh_token: str | None = None


class CreateUserRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    full_name: str = Field(min_length=2, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    role: Literal["admin", "manager", "supervisor", "cashier"] = "cashier"
    phone: str | None = Field(default=None, max_length=32)
    pin: str | None = Field(default=None, min_length=4, max_length=12)
    branch_id: uuid.UUID | None = None


class UpdateMemberRequest(BaseModel):
    status: Literal["active", "suspended", "revoked"] | None = None
    pin: str | None = Field(default=None, min_length=4, max_length=12)


@router.post("/auth/login", response_model=ApiSuccessEnvelope[dict[str, object]])
async def login(
    request: Request,
    body: LoginRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"login:{client_ip}",
        settings.rate_limit_auth_requests,
        settings.rate_limit_auth_window_seconds,
    )
    result = await authenticate_user(
        session,
        email=body.email,
        password=body.password,
        requested_tenant_id=body.tenant_id,
    )
    return success_response(result, request)


@router.post("/auth/refresh", response_model=ApiSuccessEnvelope[dict[str, object]])
async def refresh(
    request: Request,
    body: RefreshRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"refresh:{client_ip}",
        settings.rate_limit_auth_requests,
        settings.rate_limit_auth_window_seconds,
    )
    result = await rotate_refresh_token(session, raw_refresh_token=body.refresh_token)
    return success_response(result, request)


@router.post("/auth/logout", response_model=ApiSuccessEnvelope[dict[str, bool]])
async def logout(
    request: Request,
    body: LogoutRequest | None = None,
    principal: AuthPrincipal = Depends(get_current_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, bool]]:
    await logout_user_tokens(
        session,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        raw_refresh_token=body.refresh_token if body else None,
    )
    return success_response({"logged_out": True}, request)


@router.get("/auth/me", response_model=ApiSuccessEnvelope[dict[str, object]])
async def me(
    request: Request,
    principal: AuthPrincipal = Depends(get_current_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    user = (
        await session.execute(select(User).where(User.id == principal.user_id))
    ).scalar_one_or_none()
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == principal.tenant_id))
    ).scalar_one()
    t_settings = (
        await session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == principal.tenant_id)
        )
    ).scalar_one_or_none()
    default_branch_id = (
        await session.execute(
            select(Branch.id)
            .where(Branch.tenant_id == principal.tenant_id, Branch.is_active.is_(True))
            .order_by(Branch.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return success_response(
        {
            "user": {
                "id": str(principal.user_id),
                "email": principal.email,
                "full_name": principal.full_name,
                "phone": user.phone if user else None,
                "is_active": user.is_active if user else True,
            },
            "tenant": {
                "id": str(tenant.id),
                "slug": tenant.slug,
                "name": tenant.name,
                "country_code": tenant.country_code,
                "currency_code": tenant.currency_code,
                "tin": tenant.tin,
                "business_type": tenant.business_type,
                "prices_include_tax": t_settings.prices_include_tax if t_settings else True,
                "onboarding_status": t_settings.onboarding_status if t_settings else "completed",
            },
            "role": principal.roles[0] if principal.roles else "cashier",
            "roles": principal.roles,
            "permissions": sorted(principal.permissions),
            "default_branch_id": str(default_branch_id) if default_branch_id else None,
        },
        request,
    )


@router.get("/users", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_tenant_users(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("users:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    rows = (
        await session.execute(
            select(TenantMembership, User)
            .join(User, User.id == TenantMembership.user_id)
            .where(TenantMembership.tenant_id == principal.tenant_id)
            .order_by(TenantMembership.created_at.asc())
        )
    ).all()
    items: list[dict[str, object]] = []
    for membership, user in rows:
        roles, _ = await load_user_roles_and_permissions(session, membership.id)
        items.append(
            {
                "user_id": str(user.id),
                "membership_id": str(membership.id),
                "email": user.email,
                "full_name": user.full_name,
                "phone": user.phone,
                "status": membership.status,
                "roles": roles,
                "has_pin": membership.pin_hash is not None,
                "pin_version": membership.pin_version,
            }
        )
    return success_response(items, request)


@router.post("/users", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def create_user(
    request: Request,
    body: CreateUserRequest,
    principal: AuthPrincipal = Depends(require_permissions("users:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    created = await create_tenant_user(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        email=body.email,
        full_name=body.full_name,
        password=body.password,
        role_code=body.role,
        phone=body.phone,
        pin=body.pin,
        branch_id=body.branch_id,
    )
    return success_response(created, request)


@router.patch("/users/{user_id}", response_model=ApiSuccessEnvelope[dict[str, object]])
async def patch_user_membership(
    request: Request,
    user_id: uuid.UUID,
    body: UpdateMemberRequest,
    principal: AuthPrincipal = Depends(require_permissions("users:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    membership = await update_membership_status_or_pin(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        target_user_id=user_id,
        status=body.status,
        pin=body.pin,
    )
    return success_response(
        {
            "user_id": str(membership.user_id),
            "status": membership.status,
            "pin_version": membership.pin_version,
        },
        request,
    )
