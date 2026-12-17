import hmac
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

import jwt
from app.core.config import get_settings
from app.core.db import get_db_session, set_tenant_rls
from app.core.errors import AppError, AuthError, ConflictError, ForbiddenError, NotFoundError
from app.core.security import generate_opaque_token, hash_password, sha256_hex, verify_password
from app.core.time import to_utc_iso, utc_now
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Terminal
from app.modules.branches.service import revoke_terminal
from app.modules.onboarding.email_outbox import enqueue_email
from app.modules.onboarding.models import OwnerActivationToken
from app.modules.onboarding.service import compute_onboarding_state, provision_tenant_transactional
from app.modules.platform.models import PlatformOperator, PlatformOperatorSession
from app.modules.subscriptions.models import Plan, Subscription
from app.modules.tenancy.models import Tenant
from fastapi import Depends, Header
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

VALID_PLATFORM_ROLES = ("super_admin", "onboarding_operator", "support_readonly")
_OPERATOR_SESSION_TTL_HOURS = 8


@dataclass(slots=True)
class PlatformOperatorPrincipal:
    operator_id: str
    email: str | None
    full_name: str
    role: str
    auth_method: Literal["jwt", "service_key"]
    session_id: uuid.UUID | None = None
    audit_actor: str = ""


def _serialize_operator(op: PlatformOperator) -> dict[str, Any]:
    return {
        "id": str(op.id),
        "email": op.email,
        "full_name": op.full_name,
        "role": op.role,
        "is_active": op.is_active,
        "last_login_at_utc": to_utc_iso(op.last_login_at) if op.last_login_at else None,
        "created_at_utc": to_utc_iso(op.created_at),
    }


async def create_platform_operator(
    session: AsyncSession,
    *,
    email: str,
    full_name: str,
    password: str,
    role: str = "onboarding_operator",
) -> dict[str, Any]:
    norm_email = email.strip().lower()
    if role not in VALID_PLATFORM_ROLES:
        raise AppError(
            "INVALID_PLATFORM_ROLE",
            f"Invalid platform operator role '{role}'.",
            status_code=422,
        )
    existing = (
        await session.execute(
            select(PlatformOperator).where(func.lower(PlatformOperator.email) == norm_email)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            "PLATFORM_OPERATOR_EXISTS",
            f"Platform operator '{norm_email}' already exists.",
        )

    op = PlatformOperator(
        email=norm_email,
        full_name=full_name.strip(),
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )
    session.add(op)
    await session.flush()
    return _serialize_operator(op)


async def login_platform_operator(
    session: AsyncSession,
    *,
    email: str,
    password: str,
) -> dict[str, Any]:
    norm_email = email.strip().lower()
    op = (
        await session.execute(
            select(PlatformOperator).where(func.lower(PlatformOperator.email) == norm_email)
        )
    ).scalar_one_or_none()
    if op is None or not op.is_active or not verify_password(op.password_hash, password):
        raise AuthError("PLATFORM_AUTH_INVALID", "Invalid platform operator credentials.")

    now = utc_now()
    expires_at = now + timedelta(hours=_OPERATOR_SESSION_TTL_HOURS)
    raw_jti = generate_opaque_token(32)
    sess = PlatformOperatorSession(
        operator_id=op.id,
        token_hash=sha256_hex(raw_jti),
        expires_at_utc=expires_at,
    )
    op.last_login_at = now
    session.add(sess)
    await session.flush()

    settings = get_settings()
    token_payload: dict[str, Any] = {
        "sub": str(op.id),
        "sid": str(sess.id),
        "jti": raw_jti,
        "role": op.role,
        "email": op.email,
        "token_type": "platform_operator",
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    access_token = jwt.encode(
        token_payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in_seconds": _OPERATOR_SESSION_TTL_HOURS * 3600,
        "expires_at_utc": to_utc_iso(expires_at),
        "operator": _serialize_operator(op),
    }


async def logout_platform_operator(
    session: AsyncSession,
    *,
    principal: PlatformOperatorPrincipal,
) -> dict[str, bool]:
    if principal.session_id is None:
        raise AuthError("PLATFORM_JWT_REQUIRED", "Platform operator JWT session is required.")
    sess = (
        await session.execute(
            select(PlatformOperatorSession).where(
                PlatformOperatorSession.id == principal.session_id
            )
        )
    ).scalar_one_or_none()
    if sess is not None and sess.revoked_at_utc is None:
        sess.revoked_at_utc = utc_now()
        await session.flush()
    return {"logged_out": True}


async def get_platform_operator_profile(
    session: AsyncSession,
    *,
    principal: PlatformOperatorPrincipal,
) -> dict[str, Any]:
    if principal.auth_method != "jwt":
        raise AuthError("PLATFORM_JWT_REQUIRED", "Platform operator JWT session is required.")
    op = (
        await session.execute(
            select(PlatformOperator).where(PlatformOperator.id == uuid.UUID(principal.operator_id))
        )
    ).scalar_one_or_none()
    if op is None or not op.is_active:
        raise AuthError("PLATFORM_AUTH_INVALID", "Platform operator is inactive or missing.")
    return {"operator": _serialize_operator(op)}


async def verify_platform_operator(
    authorization: str | None = Header(default=None),
    x_esisama_platform_key: str | None = Header(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> PlatformOperatorPrincipal:
    """
    Authenticate isolated Esisama platform operator requests via:
    1. Dedicated Bearer JWT (`token_type='platform_operator'`) backed by an active
       `PlatformOperatorSession` and `PlatformOperator.is_active`.
    2. Optional service-to-service fallback via `X-Esisama-Platform-Key` supporting
       rotation (`platform_admin_api_key` + `platform_admin_api_key_previous`).
    Client-supplied `X-Esisama-Operator-ID` is ALWAYS ignored; audit identity is
    derived strictly server-side.
    """
    settings = get_settings()

    if authorization is not None:
        if not authorization.startswith("Bearer "):
            raise AuthError("PLATFORM_AUTH_INVALID", "Bearer authorization token is required.")
        raw_token = authorization[7:].strip()
        try:
            claims = jwt.decode(
                raw_token,
                settings.jwt_secret_key,
                algorithms=[settings.jwt_algorithm],
                options={"require": ["sub", "sid", "jti", "token_type", "exp", "iat"]},
            )
            if claims.get("token_type") != "platform_operator":
                raise AuthError("PLATFORM_AUTH_INVALID", "Invalid platform operator token type.")
            op_id = uuid.UUID(str(claims["sub"]))
            sess_id = uuid.UUID(str(claims["sid"]))
            jti = str(claims["jti"])
        except AuthError:
            raise
        except (jwt.PyJWTError, ValueError, KeyError) as exc:
            raise AuthError(
                "PLATFORM_AUTH_INVALID",
                "Platform operator token is invalid or expired.",
            ) from exc

        now = utc_now()
        row = (
            await session.execute(
                select(PlatformOperatorSession, PlatformOperator)
                .join(PlatformOperator, PlatformOperator.id == PlatformOperatorSession.operator_id)
                .where(
                    PlatformOperatorSession.id == sess_id,
                    PlatformOperatorSession.operator_id == op_id,
                    PlatformOperatorSession.token_hash == sha256_hex(jti),
                    PlatformOperatorSession.revoked_at_utc.is_(None),
                    PlatformOperatorSession.expires_at_utc > now,
                    PlatformOperator.is_active.is_(True),
                )
            )
        ).first()
        if row is None:
            raise AuthError(
                "PLATFORM_AUTH_INVALID",
                "Platform operator session is invalid, expired, or revoked.",
            )
        sess_row, op_row = row
        return PlatformOperatorPrincipal(
            operator_id=str(op_row.id),
            email=op_row.email,
            full_name=op_row.full_name,
            role=op_row.role,
            auth_method="jwt",
            session_id=sess_row.id,
            audit_actor=op_row.email[:128],
        )

    if x_esisama_platform_key is not None:
        configured_keys = [
            k
            for k in (
                settings.platform_admin_api_key.strip(),
                settings.platform_admin_api_key_previous.strip(),
            )
            if k
        ]
        if not configured_keys:
            raise AppError(
                "PLATFORM_ADMIN_DISABLED",
                "Platform administration API key is not configured.",
                status_code=503,
            )
        supplied = x_esisama_platform_key.strip()
        matches = [
            hmac.compare_digest(supplied, configured_key) for configured_key in configured_keys
        ]
        if not supplied or not any(matches):
            raise AuthError("PLATFORM_AUTH_INVALID", "Invalid platform operator credentials.")
        audit_actor = f"service:key_{sha256_hex(supplied)[:8]}"
        return PlatformOperatorPrincipal(
            operator_id=audit_actor,
            email=None,
            full_name="Platform Service Key",
            role="super_admin",
            auth_method="service_key",
            session_id=None,
            audit_actor=audit_actor,
        )

    raise AuthError("PLATFORM_AUTH_REQUIRED", "Platform operator authentication is required.")


def require_platform_roles(
    *allowed_roles: str,
    allow_service_key: bool = True,
) -> Callable[[PlatformOperatorPrincipal], Awaitable[PlatformOperatorPrincipal]]:
    """Enforce platform operator RBAC roles server-side."""

    async def _checker(
        principal: PlatformOperatorPrincipal = Depends(verify_platform_operator),
    ) -> PlatformOperatorPrincipal:
        if not allow_service_key and principal.auth_method != "jwt":
            raise AuthError(
                "PLATFORM_JWT_REQUIRED",
                "Interactive platform operator JWT session is required.",
            )
        if principal.role not in allowed_roles:
            raise ForbiddenError(
                "PLATFORM_FORBIDDEN",
                "Insufficient platform operator permissions for this operation.",
                details={"required_roles": list(allowed_roles), "role": principal.role},
            )
        return principal

    return _checker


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
    await enqueue_email(
        session,
        tenant_id=tenant_id,
        recipient_email=user.email,
        template_type="owner_activation",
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
