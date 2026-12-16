import hmac
import uuid
from datetime import timedelta
from typing import Any

from app.core.config import get_settings
from app.core.db import set_tenant_rls
from app.core.email import get_email_sender
from app.core.errors import AppError, AuthError, NotFoundError
from app.core.security import generate_opaque_token, sha256_hex
from app.core.time import to_utc_iso, utc_now
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Terminal
from app.modules.branches.service import revoke_terminal
from app.modules.onboarding.models import OwnerActivationToken
from app.modules.onboarding.service import compute_onboarding_state, provision_tenant_transactional
from app.modules.subscriptions.models import Plan, Subscription
from app.modules.tenancy.models import Tenant
from fastapi import Header
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def verify_platform_operator(
    x_esisama_platform_key: str | None = Header(default=None),
    x_esisama_operator_id: str | None = Header(default=None),
) -> str:
    """
    Authenticate isolated Esisama platform operator requests via constant-time key comparison.
    Fails closed (503) when PLATFORM_ADMIN_API_KEY is not configured.
    """
    settings = get_settings()
    configured = settings.platform_admin_api_key.strip()
    if not configured:
        raise AppError(
            "PLATFORM_ADMIN_DISABLED",
            "Platform administration API key is not configured.",
            status_code=503,
        )
    supplied = (x_esisama_platform_key or "").strip()
    if not supplied or not hmac.compare_digest(supplied, configured):
        raise AuthError("PLATFORM_AUTH_INVALID", "Invalid platform operator credentials.")
    operator = (x_esisama_operator_id or "platform-operator").strip()[:128]
    return operator or "platform-operator"


async def create_assisted_tenant(
    session: AsyncSession,
    *,
    operator_id: str,
    business_name: str,
    owner_email: str,
    owner_full_name: str,
    owner_phone: str | None = None,
    business_type: str | None = None,
    tin: str | None = None,
    requested_slug: str | None = None,
) -> dict[str, Any]:
    res = await provision_tenant_transactional(
        session,
        business_name=business_name,
        owner_email=owner_email,
        owner_full_name=owner_full_name,
        owner_phone=owner_phone,
        business_type=business_type,
        tin=tin,
        requested_slug=requested_slug,
        acquisition_mode="assisted",
        operator_id=operator_id,
    )
    return {
        "tenant_id": res["tenant_id"],
        "slug": res["slug"],
        "name": res["name"],
        "user_id": res["user_id"],
        "owner_email": res["owner_email"],
        "subscription_status": res["subscription_status"],
        "trial_ends_at_utc": res["trial_ends_at_utc"],
        "activation_token": res["raw_token"],
        "activation_url": res["action_url"],
    }


async def reissue_owner_activation_link(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    operator_id: str,
) -> dict[str, Any]:
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalar_one_or_none()
    if not tenant:
        raise NotFoundError("TENANT_NOT_FOUND", "Tenant not found.")
    await set_tenant_rls(session, tenant_id)

    # Locate the earliest membership user (owner)
    from app.modules.access.models import TenantMembership
    from app.modules.identity.models import User

    member = (
        await session.execute(
            select(TenantMembership)
            .where(TenantMembership.tenant_id == tenant_id)
            .order_by(TenantMembership.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not member:
        raise NotFoundError("OWNER_NOT_FOUND", "Tenant owner membership not found.")
    user = (await session.execute(select(User).where(User.id == member.user_id))).scalar_one()

    now = utc_now()
    unused = (
        (
            await session.execute(
                select(OwnerActivationToken).where(
                    OwnerActivationToken.tenant_id == tenant_id,
                    OwnerActivationToken.user_id == user.id,
                    OwnerActivationToken.consumed_at_utc.is_(None),
                    OwnerActivationToken.revoked_at_utc.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in unused:
        row.revoked_at_utc = now

    raw_token = generate_opaque_token(32)
    session.add(
        OwnerActivationToken(
            tenant_id=tenant_id,
            user_id=user.id,
            token_hash=sha256_hex(raw_token),
            expires_at_utc=now + timedelta(hours=72),
            created_by_operator=operator_id,
        )
    )
    settings = get_settings()
    action_url = f"{settings.app_web_base_url.rstrip('/')}/activate?token={raw_token}"
    await get_email_sender().send_email(
        to_email=user.email,
        subject="Your new Esisama POS owner activation link",
        text_body=f"Activate your Esisama POS account ({tenant.name}): {action_url}",
        action_url=action_url,
    )
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        action="OWNER_ACTIVATION_LINK_ISSUED",
        entity_type="user",
        entity_id=user.id,
        metadata={"operator_id": operator_id},
    )
    await session.flush()
    return {
        "tenant_id": str(tenant_id),
        "owner_email": user.email,
        "activation_token": raw_token,
        "activation_url": action_url,
    }


async def list_platform_tenants(session: AsyncSession) -> list[dict[str, Any]]:
    tenants = (
        (await session.execute(select(Tenant).order_by(Tenant.created_at.desc()))).scalars().all()
    )
    items: list[dict[str, Any]] = []
    for t in tenants:
        await set_tenant_rls(session, t.id)
        onb = await compute_onboarding_state(session, tenant_id=t.id)
        sub = (
            await session.execute(
                select(Subscription)
                .where(Subscription.tenant_id == t.id)
                .order_by(Subscription.updated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        items.append(
            {
                "id": str(t.id),
                "slug": t.slug,
                "name": t.name,
                "status": t.status,
                "business_type": t.business_type,
                "tin": t.tin,
                "contact_email": t.contact_email,
                "onboarding_status": onb["onboarding_status"],
                "ready_to_sell": onb["readiness"]["ready_to_sell"],
                "subscription_status": sub.status if sub else None,
                "trial_ends_at_utc": to_utc_iso(sub.current_period_end) if sub else None,
                "created_at_utc": to_utc_iso(t.created_at),
            }
        )
    return items


async def get_platform_tenant_detail(
    session: AsyncSession, *, tenant_id: uuid.UUID
) -> dict[str, Any]:
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalar_one_or_none()
    if not tenant:
        raise NotFoundError("TENANT_NOT_FOUND", "Tenant not found.")
    await set_tenant_rls(session, tenant_id)
    onb = await compute_onboarding_state(session, tenant_id=tenant_id)
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    plan = (
        (await session.execute(select(Plan).where(Plan.id == sub.plan_id))).scalar_one_or_none()
        if sub
        else None
    )
    terms = (
        (
            await session.execute(
                select(Terminal)
                .where(Terminal.tenant_id == tenant_id)
                .order_by(Terminal.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    audits = (
        (
            await session.execute(
                select(AuditEvent)
                .where(AuditEvent.tenant_id == tenant_id)
                .order_by(AuditEvent.occurred_at_utc.desc())
                .limit(25)
            )
        )
        .scalars()
        .all()
    )
    return {
        "tenant": {
            "id": str(tenant.id),
            "slug": tenant.slug,
            "name": tenant.name,
            "status": tenant.status,
            "business_type": tenant.business_type,
            "tin": tenant.tin,
            "contact_email": tenant.contact_email,
            "contact_phone": tenant.contact_phone,
        },
        "onboarding": onb,
        "subscription": {
            "status": sub.status if sub else None,
            "plan_code": plan.code if plan else None,
            "current_period_end_utc": to_utc_iso(sub.current_period_end) if sub else None,
        },
        "terminals": [
            {
                "id": str(tm.id),
                "code": tm.code,
                "device_name": tm.device_name,
                "status": tm.status,
                "paired_at_utc": to_utc_iso(tm.paired_at) if tm.paired_at else None,
                "last_seen_at_utc": to_utc_iso(tm.last_seen_at) if tm.last_seen_at else None,
            }
            for tm in terms
        ],
        "audit_events": [
            {
                "id": str(a.id),
                "action": a.action,
                "entity_type": a.entity_type,
                "metadata": a.metadata_json,
                "occurred_at_utc": to_utc_iso(a.occurred_at_utc),
            }
            for a in audits
        ],
    }


async def set_tenant_suspension(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    operator_id: str,
    suspend: bool,
) -> dict[str, Any]:
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalar_one_or_none()
    if not tenant:
        raise NotFoundError("TENANT_NOT_FOUND", "Tenant not found.")
    await set_tenant_rls(session, tenant_id)
    tenant.status = "suspended" if suspend else "active"
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if sub is not None:
        if suspend:
            sub.status = "suspended"
        elif sub.status == "suspended":
            sub.status = "trialing" if sub.plan_id else "active"
        sub.updated_at = utc_now()
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        action="PLATFORM_TENANT_SUSPENDED" if suspend else "PLATFORM_TENANT_REACTIVATED",
        entity_type="tenant",
        entity_id=tenant_id,
        metadata={"operator_id": operator_id},
    )
    await session.flush()
    return {
        "tenant_id": str(tenant_id),
        "status": tenant.status,
        "subscription_status": sub.status if sub else None,
    }


async def platform_revoke_tenant_terminal(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    terminal_id: uuid.UUID,
    operator_id: str,
) -> dict[str, Any]:
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalar_one_or_none()
    if not tenant:
        raise NotFoundError("TENANT_NOT_FOUND", "Tenant not found.")
    await set_tenant_rls(session, tenant_id)
    term = await revoke_terminal(
        session,
        tenant_id=tenant_id,
        actor_user_id=None,
        terminal_id=terminal_id,
    )
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        terminal_id=term.id,
        action="PLATFORM_TERMINAL_REVOKED",
        entity_type="terminal",
        entity_id=term.id,
        metadata={"operator_id": operator_id},
    )
    return {"tenant_id": str(tenant_id), "terminal_id": str(term.id), "status": term.status}
