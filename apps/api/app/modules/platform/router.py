import uuid
from typing import Annotated

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.modules.platform.service import (
    create_assisted_tenant,
    get_platform_tenant_detail,
    list_platform_tenants,
    platform_revoke_tenant_terminal,
    reissue_owner_activation_link,
    set_tenant_suspension,
    verify_platform_operator,
)
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

EmailAddress = Annotated[
    str,
    Field(min_length=5, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]

router = APIRouter(prefix="/platform", tags=["Platform Administration"])


class PlatformCreateTenantRequest(BaseModel):
    business_name: str = Field(min_length=2, max_length=128)
    owner_email: EmailAddress
    owner_full_name: str = Field(min_length=2, max_length=128)
    owner_phone: str | None = Field(default=None, max_length=32)
    business_type: str | None = Field(default="general_retail", max_length=64)
    tin: str | None = Field(default=None, max_length=64)
    slug: str | None = Field(default=None, min_length=2, max_length=72)


@router.post("/tenants", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def platform_create_tenant(
    request: Request,
    body: PlatformCreateTenantRequest,
    operator_id: str = Depends(verify_platform_operator),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await create_assisted_tenant(
        session,
        operator_id=operator_id,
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
    _operator_id: str = Depends(verify_platform_operator),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    items = await list_platform_tenants(session)
    return success_response(items, request)


@router.get("/tenants/{tenant_id}", response_model=ApiSuccessEnvelope[dict[str, object]])
async def platform_get_tenant(
    request: Request,
    tenant_id: uuid.UUID,
    _operator_id: str = Depends(verify_platform_operator),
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
    operator_id: str = Depends(verify_platform_operator),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await reissue_owner_activation_link(session, tenant_id=tenant_id, operator_id=operator_id)
    return success_response(res, request)


@router.post(
    "/tenants/{tenant_id}/suspend",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def platform_suspend_tenant(
    request: Request,
    tenant_id: uuid.UUID,
    operator_id: str = Depends(verify_platform_operator),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await set_tenant_suspension(
        session, tenant_id=tenant_id, operator_id=operator_id, suspend=True
    )
    return success_response(res, request)


@router.post(
    "/tenants/{tenant_id}/reactivate",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def platform_reactivate_tenant(
    request: Request,
    tenant_id: uuid.UUID,
    operator_id: str = Depends(verify_platform_operator),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await set_tenant_suspension(
        session, tenant_id=tenant_id, operator_id=operator_id, suspend=False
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
    operator_id: str = Depends(verify_platform_operator),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await platform_revoke_tenant_terminal(
        session, tenant_id=tenant_id, terminal_id=terminal_id, operator_id=operator_id
    )
    return success_response(res, request)
