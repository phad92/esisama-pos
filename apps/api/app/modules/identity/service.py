import uuid
from datetime import timedelta

from app.core.config import get_settings
from app.core.db import set_tenant_rls
from app.core.errors import AuthError, ConflictError, ForbiddenError, NotFoundError
from app.core.security import (
    create_access_token,
    generate_opaque_token,
    hash_password,
    hash_pin_offline_scrypt,
    sha256_hex,
    verify_password,
)
from app.core.time import ensure_utc, utc_now
from app.core.uuidv7 import uuid7
from app.modules.access.constants import ensure_rbac_seeded
from app.modules.access.dependencies import (
    assert_subscription_allows_write,
    load_user_roles_and_permissions,
)
from app.modules.access.models import Role, TenantMembership, UserRole
from app.modules.audit.service import record_audit_event
from app.modules.identity.models import RefreshToken, User
from app.modules.subscriptions.limits import check_entitlement_limit
from app.modules.tenancy.models import Tenant, TenantSettings
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession


async def issue_user_session_for_tenant(
    session: AsyncSession,
    *,
    user: User,
    tenant_id: uuid.UUID,
    membership_id: uuid.UUID,
    audit_action: str = "AUTH_LOGIN",
) -> dict[str, object]:
    """Bind tenant RLS and mint JWT access token + rotating refresh token for a verified user."""
    await set_tenant_rls(session, tenant_id)

    tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
    t_settings = (
        await session.execute(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    ).scalar_one_or_none()
    roles, perms = await load_user_roles_and_permissions(session, membership_id)

    settings = get_settings()
    access_token, expires_in = create_access_token(
        user_id=str(user.id),
        tenant_id=str(tenant_id),
        roles=roles,
        permissions=sorted(perms),
        settings=settings,
    )

    raw_refresh = generate_opaque_token(32)
    family_id = uuid7()
    refresh_row = RefreshToken(
        user_id=user.id,
        tenant_id=tenant_id,
        family_id=family_id,
        token_hash=sha256_hex(raw_refresh),
        expires_at=utc_now() + timedelta(days=settings.refresh_token_ttl_days),
    )
    session.add(refresh_row)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=user.id,
        action=audit_action,
        entity_type="user",
        entity_id=user.id,
        metadata={"roles": roles},
    )

    return {
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "token_type": "bearer",
        "expires_in_seconds": expires_in,
        "user": {
            "id": str(user.id),
            "email": user.email,
            "full_name": user.full_name,
            "phone": user.phone,
            "is_active": user.is_active,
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
        "role": roles[0] if roles else "cashier",
        "roles": roles,
        "permissions": sorted(perms),
    }


async def authenticate_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    requested_tenant_id: uuid.UUID | None = None,
) -> dict[str, object]:
    """
    Authenticate email + password (Argon2id), verify email & tenant membership,
    and issue JWT + refresh token.
    """
    normalized_email = email.strip().lower()
    user = (
        await session.execute(select(User).where(func.lower(User.email) == normalized_email))
    ).scalar_one_or_none()
    if not user or not verify_password(user.password_hash, password):
        raise AuthError("AUTH_INVALID_CREDENTIALS", "Invalid email or password.")
    if user.email_verified_at is None:
        raise ForbiddenError(
            "EMAIL_NOT_VERIFIED",
            "Please verify your email address before signing in.",
        )
    if not user.is_active:
        raise AuthError("AUTH_INVALID_CREDENTIALS", "Invalid email or password.")

    membership_rows = (
        await session.execute(
            text("SELECT id, tenant_id, status FROM resolve_user_memberships(:uid)"),
            {"uid": str(user.id)},
        )
    ).all()

    active_memberships = [row for row in membership_rows if row.status == "active"]
    if not active_memberships:
        raise ForbiddenError("TENANT_MEMBERSHIP_REVOKED", "No active tenant membership found.")

    selected = None
    if requested_tenant_id is not None:
        for row in active_memberships:
            if uuid.UUID(str(row.tenant_id)) == requested_tenant_id:
                selected = row
                break
        if selected is None:
            raise ForbiddenError(
                "TENANT_ACCESS_DENIED",
                "User is not an active member of the requested tenant.",
            )
    else:
        selected = active_memberships[0]

    tenant_id = uuid.UUID(str(selected.tenant_id))
    membership_id = uuid.UUID(str(selected.id))

    return await issue_user_session_for_tenant(
        session,
        user=user,
        tenant_id=tenant_id,
        membership_id=membership_id,
        audit_action="AUTH_LOGIN",
    )


async def rotate_refresh_token(
    session: AsyncSession,
    *,
    raw_refresh_token: str,
) -> dict[str, object]:
    """
    Rotate opaque refresh token.
    If an already-revoked token is replayed, revoke the entire token family immediately.
    """
    token_hash = sha256_hex(raw_refresh_token)
    existing = (
        await session.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    ).scalar_one_or_none()
    if not existing:
        raise AuthError("AUTH_INVALID_REFRESH_TOKEN", "Invalid refresh token.")

    await set_tenant_rls(session, existing.tenant_id)
    now = utc_now()

    if existing.revoked_at is not None:
        # Reuse detection: revoke entire token family
        family_tokens = (
            (
                await session.execute(
                    select(RefreshToken).where(
                        RefreshToken.family_id == existing.family_id,
                        RefreshToken.revoked_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        for tok in family_tokens:
            tok.revoked_at = now
        await record_audit_event(
            session,
            tenant_id=existing.tenant_id,
            actor_user_id=existing.user_id,
            action="AUTH_REFRESH_TOKEN_REUSE_DETECTED",
            entity_type="refresh_token",
            entity_id=existing.family_id,
            metadata={"family_id": str(existing.family_id)},
        )
        await session.commit()
        raise AuthError(
            "AUTH_TOKEN_REUSE_DETECTED",
            "Refresh token reuse detected. Session family has been revoked.",
        )

    if ensure_utc(existing.expires_at) <= now:
        existing.revoked_at = now
        await session.commit()
        raise AuthError("AUTH_REFRESH_TOKEN_EXPIRED", "Refresh token has expired.")

    user = (
        await session.execute(select(User).where(User.id == existing.user_id))
    ).scalar_one_or_none()
    membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == existing.tenant_id,
                TenantMembership.user_id == existing.user_id,
            )
        )
    ).scalar_one_or_none()
    if (
        not user
        or not user.is_active
        or user.email_verified_at is None
        or not membership
        or membership.status != "active"
    ):
        existing.revoked_at = now
        raise ForbiddenError("TENANT_MEMBERSHIP_REVOKED", "User or tenant membership is inactive.")

    roles, perms = await load_user_roles_and_permissions(session, membership.id)
    settings = get_settings()
    access_token, expires_in = create_access_token(
        user_id=str(user.id),
        tenant_id=str(existing.tenant_id),
        roles=roles,
        permissions=sorted(perms),
        settings=settings,
    )

    new_raw_refresh = generate_opaque_token(32)
    new_token = RefreshToken(
        user_id=user.id,
        tenant_id=existing.tenant_id,
        family_id=existing.family_id,
        token_hash=sha256_hex(new_raw_refresh),
        expires_at=now + timedelta(days=settings.refresh_token_ttl_days),
    )
    session.add(new_token)
    await session.flush()

    existing.revoked_at = now
    existing.replaced_by_id = new_token.id
    await session.flush()

    return {
        "access_token": access_token,
        "refresh_token": new_raw_refresh,
        "token_type": "bearer",
        "expires_in_seconds": expires_in,
    }


async def logout_user_tokens(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    raw_refresh_token: str | None = None,
) -> None:
    now = utc_now()
    if raw_refresh_token:
        existing = (
            await session.execute(
                select(RefreshToken).where(
                    RefreshToken.token_hash == sha256_hex(raw_refresh_token),
                    RefreshToken.user_id == user_id,
                    RefreshToken.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()
        if existing:
            tokens = (
                (
                    await session.execute(
                        select(RefreshToken).where(
                            RefreshToken.family_id == existing.family_id,
                            RefreshToken.revoked_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for tok in tokens:
                tok.revoked_at = now
    else:
        tokens = (
            (
                await session.execute(
                    select(RefreshToken).where(
                        RefreshToken.user_id == user_id,
                        RefreshToken.tenant_id == tenant_id,
                        RefreshToken.revoked_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        for tok in tokens:
            tok.revoked_at = now
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=user_id,
        action="AUTH_LOGOUT",
        entity_type="user",
        entity_id=user_id,
    )


async def create_tenant_user(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    email: str,
    full_name: str,
    password: str,
    role_code: str,
    phone: str | None = None,
    pin: str | None = None,
    branch_id: uuid.UUID | None = None,
) -> dict[str, object]:
    """Create or attach a user to the tenant with role and optional offline POS PIN."""
    await assert_subscription_allows_write(session, tenant_id)
    active_count = (
        await session.execute(
            select(func.count(TenantMembership.id)).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.status == "active",
            )
        )
    ).scalar_one()
    await check_entitlement_limit(session, tenant_id, "max_users", int(active_count))

    system_roles = await ensure_rbac_seeded(session)
    role: Role | None = system_roles.get(role_code)
    if role is None:
        role = (
            await session.execute(
                select(Role).where(Role.tenant_id == tenant_id, Role.code == role_code)
            )
        ).scalar_one_or_none()
    if role is None:
        raise NotFoundError("ROLE_NOT_FOUND", f"Role '{role_code}' does not exist.")

    norm_email = email.strip().lower()
    user = (
        await session.execute(select(User).where(func.lower(User.email) == norm_email))
    ).scalar_one_or_none()
    if user is None:
        user = User(
            email=norm_email,
            phone=phone,
            full_name=full_name.strip(),
            password_hash=hash_password(password),
            is_active=True,
        )
        session.add(user)
        await session.flush()

    existing_membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if existing_membership is not None:
        raise ConflictError("USER_ALREADY_MEMBER", "User is already a member of this tenant.")

    pin_hash: str | None = None
    pin_salt: str | None = None
    if pin:
        pin_hash, pin_salt = hash_pin_offline_scrypt(pin)

    membership = TenantMembership(
        tenant_id=tenant_id,
        user_id=user.id,
        status="active",
        pin_hash=pin_hash,
        pin_salt=pin_salt,
        pin_version=1,
    )
    session.add(membership)
    await session.flush()

    session.add(
        UserRole(
            tenant_id=tenant_id,
            membership_id=membership.id,
            role_id=role.id,
            branch_id=branch_id,
        )
    )
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        branch_id=branch_id,
        action="USER_CREATED",
        entity_type="user",
        entity_id=user.id,
        metadata={"role": role_code, "has_pin": bool(pin)},
    )

    return {
        "user_id": str(user.id),
        "membership_id": str(membership.id),
        "email": user.email,
        "full_name": user.full_name,
        "role": role_code,
        "status": membership.status,
        "pin_version": membership.pin_version,
    }


async def update_membership_status_or_pin(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    target_user_id: uuid.UUID,
    status: str | None = None,
    pin: str | None = None,
) -> TenantMembership:
    await assert_subscription_allows_write(session, tenant_id)
    membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == target_user_id,
            )
        )
    ).scalar_one_or_none()
    if not membership:
        raise NotFoundError("MEMBERSHIP_NOT_FOUND", "Tenant user membership not found.")

    if status is not None:
        if status not in ("active", "suspended", "revoked"):
            raise ConflictError("INVALID_STATUS", "Invalid membership status.")
        membership.status = status
    if pin is not None:
        pin_hash, pin_salt = hash_pin_offline_scrypt(pin)
        membership.pin_hash = pin_hash
        membership.pin_salt = pin_salt
        membership.pin_version += 1

    await session.flush()
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="USER_MEMBERSHIP_UPDATED",
        entity_type="tenant_membership",
        entity_id=membership.id,
        metadata={
            "target_user_id": str(target_user_id),
            "status": membership.status,
            "pin_updated": pin is not None,
        },
    )
    return membership
