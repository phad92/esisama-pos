import uuid
from typing import Annotated, Literal

from app.core.config import get_settings
from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.middleware import rate_limiter
from app.modules.platform.service import (
    PlatformOperatorPrincipal,
    create_assisted_tenant,
    create_platform_operator,
    get_platform_operator_profile,
    get_platform_tenant_detail,
    list_platform_tenants,
    login_platform_operator,
    logout_platform_operator,
    platform_revoke_tenant_terminal,
    reissue_owner_activation_link,
    require_platform_roles,
    set_tenant_suspension,
)
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

EmailAddress = Annotated[
    str,
    Field(min_length=5, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]

router = APIRouter(prefix="/platform", tags=["Platform Administration"])


class PlatformLoginRequest(BaseModel):
    email: EmailAddress
    password: str = Field(min_length=6, max_length=256)


class CreatePlatformOperatorRequest(BaseModel):
    email: EmailAddress
    full_name: str = Field(min_length=2, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    role: Literal["super_admin", "onboarding_operator", "support_readonly"] = "onboarding_operator"


class PlatformCreateTenantRequest(BaseModel):
    business_name: str = Field(min_length=2, max_length=128)
    owner_email: EmailAddress
    owner_full_name: str = Field(min_length=2, max_length=128)
    owner_phone: str | None = Field(default=None, max_length=32)
    business_type: str | None = Field(default="general_retail", max_length=64)
    tin: str | None = Field(default=None, max_length=64)
    slug: str | None = Field(default=None, min_length=2, max_length=72)


@router.post("/auth/login", response_model=ApiSuccessEnvelope[dict[str, object]])
async def platform_auth_login(
    request: Request,
    body: PlatformLoginRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"plat_login:{client_ip}",
        settings.rate_limit_auth_requests,
        settings.rate_limit_auth_window_seconds,
    )
    res = await login_platform_operator(
        session,
        email=str(body.email),
        password=body.password,
    )
    return success_response(res, request)


@router.post("/auth/logout", response_model=ApiSuccessEnvelope[dict[str, bool]])
async def platform_auth_logout(
    request: Request,
    principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles(
            "super_admin",
            "onboarding_operator",
            "support_readonly",
            allow_service_key=False,
        )
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, bool]]:
    res = await logout_platform_operator(session, principal=principal)
    return success_response(res, request)


@router.get("/auth/me", response_model=ApiSuccessEnvelope[dict[str, object]])
async def platform_auth_me(
    request: Request,
    principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles(
            "super_admin",
            "onboarding_operator",
            "support_readonly",
            allow_service_key=False,
        )
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await get_platform_operator_profile(session, principal=principal)
    return success_response(res, request)


@router.post("/operators", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def platform_create_operator(
    request: Request,
    body: CreatePlatformOperatorRequest,
    _principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", allow_service_key=False)
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await create_platform_operator(
        session,
        email=str(body.email),
        full_name=body.full_name,
        password=body.password,
        role=body.role,
    )
    return success_response(res, request)


@router.post("/tenants", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def platform_create_tenant(
    request: Request,
    body: PlatformCreateTenantRequest,
    principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", "onboarding_operator")
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await create_assisted_tenant(
        session,
        operator_id=principal.audit_actor,
        business_name=body.business_name,
        owner_email=str(body.owner_email),
        owner_full_name=body.owner_full_name,
        owner_phone=body.owner_phone,
        business_type=body.business_type,
        tin=body.tin,
        requested_slug=body.slug,
    )
    return success_response(res, request)


@router.get("/tenants", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def platform_list_tenants(
    request: Request,
    _principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", "onboarding_operator", "support_readonly")
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    items = await list_platform_tenants(session)
    return success_response(items, request)


@router.get("/tenants/{tenant_id}", response_model=ApiSuccessEnvelope[dict[str, object]])
async def platform_get_tenant(
    request: Request,
    tenant_id: uuid.UUID,
    _principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", "onboarding_operator", "support_readonly")
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    detail = await get_platform_tenant_detail(session, tenant_id=tenant_id)
    return success_response(detail, request)


@router.post(
    "/tenants/{tenant_id}/activation-link",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def platform_reissue_activation_link(
    request: Request,
    tenant_id: uuid.UUID,
    principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", "onboarding_operator")
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await reissue_owner_activation_link(
        session, tenant_id=tenant_id, operator_id=principal.audit_actor
    )
    return success_response(res, request)


@router.post(
    "/tenants/{tenant_id}/suspend",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def platform_suspend_tenant(
    request: Request,
    tenant_id: uuid.UUID,
    principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", "onboarding_operator")
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await set_tenant_suspension(
        session, tenant_id=tenant_id, operator_id=principal.audit_actor, suspend=True
    )
    return success_response(res, request)


@router.post(
    "/tenants/{tenant_id}/reactivate",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def platform_reactivate_tenant(
    request: Request,
    tenant_id: uuid.UUID,
    principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", "onboarding_operator")
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await set_tenant_suspension(
        session, tenant_id=tenant_id, operator_id=principal.audit_actor, suspend=False
    )
    return success_response(res, request)


@router.post(
    "/tenants/{tenant_id}/terminals/{terminal_id}/revoke",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def platform_revoke_terminal(
    request: Request,
    tenant_id: uuid.UUID,
    terminal_id: uuid.UUID,
    principal: PlatformOperatorPrincipal = Depends(
        require_platform_roles("super_admin", "onboarding_operator")
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await platform_revoke_tenant_terminal(
        session,
        tenant_id=tenant_id,
        terminal_id=terminal_id,
        operator_id=principal.audit_actor,
    )
    return success_response(res, request)
