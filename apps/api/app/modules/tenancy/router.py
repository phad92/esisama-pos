import uuid

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.modules.access.dependencies import (
    AuthPrincipal,
    assert_subscription_allows_write,
    require_permissions,
)
from app.modules.audit.service import record_audit_event
from app.modules.tenancy.models import Tenant, TenantSettings
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/tenant", tags=["Tenancy"])


class TenantSettingsUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    tin: str | None = Field(default=None, max_length=64)
    business_type: str | None = Field(default=None, max_length=64)
    contact_email: str | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, max_length=32)
    prices_include_tax: bool | None = None
    default_tax_config_id: uuid.UUID | None = None
    receipt_footer: str | None = Field(default=None, max_length=500)
    allow_momo_supervisor_override: bool | None = None
    inventory_tracking_enabled: bool | None = None


@router.get("/settings", response_model=ApiSuccessEnvelope[dict[str, object]])
async def get_tenant_settings(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:read")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == principal.tenant_id))
    ).scalar_one()
    settings = (
        await session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == principal.tenant_id)
        )
    ).scalar_one_or_none()
    return success_response(
        {
            "tenant_id": str(tenant.id),
            "slug": tenant.slug,
            "name": tenant.name,
            "country_code": tenant.country_code,
            "currency_code": tenant.currency_code,
            "tin": tenant.tin,
            "business_type": tenant.business_type,
            "contact_email": tenant.contact_email,
            "contact_phone": tenant.contact_phone,
            "prices_include_tax": settings.prices_include_tax if settings else True,
            "default_tax_config_id": (
                str(settings.default_tax_config_id)
                if settings and settings.default_tax_config_id
                else None
            ),
            "receipt_footer": settings.receipt_footer if settings else None,
            "allow_momo_supervisor_override": (
                settings.allow_momo_supervisor_override if settings else True
            ),
            "inventory_tracking_enabled": (
                settings.inventory_tracking_enabled if settings else True
            ),
            "onboarding_status": settings.onboarding_status if settings else "completed",
        },
        request,
    )


@router.patch("/settings", response_model=ApiSuccessEnvelope[dict[str, object]])
async def update_tenant_settings(
    request: Request,
    body: TenantSettingsUpdate,
    principal: AuthPrincipal = Depends(require_permissions("settings:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    await assert_subscription_allows_write(session, principal.tenant_id)
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == principal.tenant_id))
    ).scalar_one()
    settings = (
        await session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == principal.tenant_id)
        )
    ).scalar_one_or_none()
    if settings is None:
        settings = TenantSettings(tenant_id=principal.tenant_id)
        session.add(settings)

    if body.name is not None:
        tenant.name = body.name.strip()
    if body.tin is not None:
        tenant.tin = body.tin.strip() or None
    if body.business_type is not None:
        tenant.business_type = body.business_type.strip() or None
    if body.contact_email is not None:
        tenant.contact_email = body.contact_email.strip() or None
    if body.contact_phone is not None:
        tenant.contact_phone = body.contact_phone.strip() or None
    if body.prices_include_tax is not None:
        settings.prices_include_tax = body.prices_include_tax
    if body.default_tax_config_id is not None:
        settings.default_tax_config_id = body.default_tax_config_id
    if body.receipt_footer is not None:
        settings.receipt_footer = body.receipt_footer
    if body.allow_momo_supervisor_override is not None:
        settings.allow_momo_supervisor_override = body.allow_momo_supervisor_override
    if body.inventory_tracking_enabled is not None:
        settings.inventory_tracking_enabled = body.inventory_tracking_enabled

    await session.flush()
    await record_audit_event(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        action="TENANT_SETTINGS_UPDATED",
        entity_type="tenant",
        entity_id=tenant.id,
    )
    return success_response(
        {
            "tenant_id": str(tenant.id),
            "name": tenant.name,
            "tin": tenant.tin,
            "business_type": tenant.business_type,
            "contact_email": tenant.contact_email,
            "contact_phone": tenant.contact_phone,
            "prices_include_tax": settings.prices_include_tax,
            "receipt_footer": settings.receipt_footer,
            "allow_momo_supervisor_override": settings.allow_momo_supervisor_override,
            "inventory_tracking_enabled": settings.inventory_tracking_enabled,
        },
        request,
    )
