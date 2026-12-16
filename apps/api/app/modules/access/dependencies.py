import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import jwt
from app.core.db import get_db_session, set_tenant_rls
from app.core.errors import AuthError, ForbiddenError
from app.core.logging import branch_id_ctx, tenant_id_ctx, terminal_id_ctx
from app.core.security import decode_access_token, verify_password
from app.core.time import ensure_utc, utc_now
from app.modules.access.models import (
    Permission,
    Role,
    RolePermission,
    TenantMembership,
    UserRole,
)
from app.modules.branches.models import Branch, Terminal, TerminalCredential
from app.modules.identity.models import User
from app.modules.subscriptions.models import Subscription
from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(slots=True)
class AuthPrincipal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    membership_id: uuid.UUID
    email: str
    full_name: str
    roles: list[str]
    permissions: set[str]


@dataclass(slots=True)
class TerminalPrincipal:
    terminal_id: uuid.UUID
    tenant_id: uuid.UUID
    branch_id: uuid.UUID
    register_id: uuid.UUID
    branch_code: str
    terminal_code: str
    client_version: str
    schema_version: int


@dataclass(slots=True)
class ActorContext:
    tenant_id: uuid.UUID
    user_id: uuid.UUID | None
    terminal_id: uuid.UUID | None
    branch_id: uuid.UUID | None
    roles: list[str]
    permissions: set[str]
    is_terminal: bool


async def load_user_roles_and_permissions(
    session: AsyncSession,
    membership_id: uuid.UUID,
) -> tuple[list[str], set[str]]:
    stmt = (
        select(Role.code, Permission.code)
        .select_from(UserRole)
        .join(Role, Role.id == UserRole.role_id)
        .outerjoin(RolePermission, RolePermission.role_id == Role.id)
        .outerjoin(Permission, Permission.id == RolePermission.permission_id)
        .where(UserRole.membership_id == membership_id)
    )
    rows = (await session.execute(stmt)).all()
    roles: list[str] = []
    seen_roles: set[str] = set()
    perms: set[str] = set()
    for role_code, perm_code in rows:
        if role_code and role_code not in seen_roles:
            seen_roles.add(role_code)
            roles.append(role_code)
        if perm_code:
            perms.add(perm_code)
    return roles, perms


async def get_current_principal(
    request: Request,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> AuthPrincipal:
    """
    Authenticate Bearer JWT, derive active tenant_id exclusively from verified JWT `tid` claim
    and database `tenant_memberships`, and bind PostgreSQL RLS context.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise AuthError("AUTH_MISSING_TOKEN", "Bearer authorization token is required.")

    raw_token = authorization[7:].strip()
    try:
        claims = decode_access_token(raw_token)
        user_id = uuid.UUID(str(claims["sub"]))
        tenant_id = uuid.UUID(str(claims["tid"]))
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise AuthError("AUTH_INVALID_TOKEN", "Access token is invalid or expired.") from exc

    # Bind RLS before querying tenant-scoped membership/roles
    await set_tenant_rls(session, tenant_id)
    tenant_id_ctx.set(str(tenant_id))

    user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user or not user.is_active:
        raise AuthError("AUTH_USER_INACTIVE", "User account is inactive or does not exist.")

    membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if not membership or membership.status != "active":
        raise ForbiddenError("TENANT_MEMBERSHIP_REVOKED", "Tenant membership is not active.")

    roles, perms = await load_user_roles_and_permissions(session, membership.id)
    request.state.principal_tenant_id = tenant_id
    return AuthPrincipal(
        user_id=user.id,
        tenant_id=tenant_id,
        membership_id=membership.id,
        email=user.email,
        full_name=user.full_name,
        roles=roles,
        permissions=perms,
    )


def require_permissions(*required: str) -> Callable[[AuthPrincipal], Awaitable[AuthPrincipal]]:
    """Enforce server-side RBAC permissions."""

    async def _checker(
        principal: AuthPrincipal = Depends(get_current_principal),
    ) -> AuthPrincipal:
        if "owner" in principal.roles or "admin" in principal.roles:
            return principal
        missing = [perm for perm in required if perm not in principal.permissions]
        if missing:
            raise ForbiddenError(
                "FORBIDDEN_MISSING_PERMISSION",
                "Missing required permission(s).",
                details={"missing_permissions": missing},
            )
        return principal

    return _checker


async def get_terminal_principal(
    request: Request,
    x_esisama_terminal_id: str | None = Header(default=None),
    x_esisama_terminal_secret: str | None = Header(default=None),
    x_esisama_client_version: str = Header(default="1.0.0"),
    x_esisama_schema_version: int = Header(default=1),
    session: AsyncSession = Depends(get_db_session),
) -> TerminalPrincipal:
    """
    Authenticate terminal via X-Esisama-Terminal-Id & X-Esisama-Terminal-Secret.
    Derives tenant_id from the registered terminal record and binds PostgreSQL RLS.
    """
    if not x_esisama_terminal_id or not x_esisama_terminal_secret:
        raise AuthError(
            "TERMINAL_AUTH_REQUIRED",
            "X-Esisama-Terminal-Id and X-Esisama-Terminal-Secret headers are required.",
        )
    try:
        term_uuid = uuid.UUID(x_esisama_terminal_id.strip())
    except ValueError as exc:
        raise AuthError("TERMINAL_INVALID_ID", "Invalid terminal identifier.") from exc

    # Lookup terminal first without tenant RLS? Wait: if RLS is active on terminals,
    # look up via terminal_id? Wait: when connection starts, app.current_tenant_id is empty,
    # so FORCE RLS would return 0 rows if queried directly under RLS!
    # Therefore we perform credential lookup via a SECURITY DEFINER helper function
    # OR look up tenant_id from a dedicated terminal lookup SQL function.
    from sqlalchemy import text

    lookup = (
        await session.execute(
            text("SELECT resolve_terminal_tenant(:tid)"),
            {"tid": str(term_uuid)},
        )
    ).scalar_one_or_none()

    if lookup is None:
        raise AuthError("TERMINAL_NOT_FOUND", "Unknown or inactive terminal.")

    tenant_id = uuid.UUID(str(lookup))
    await set_tenant_rls(session, tenant_id)
    tenant_id_ctx.set(str(tenant_id))

    terminal = (
        await session.execute(
            select(Terminal).where(Terminal.id == term_uuid, Terminal.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not terminal or terminal.status != "active":
        raise AuthError("TERMINAL_REVOKED", "Terminal is revoked or retired.")

    creds = (
        (
            await session.execute(
                select(TerminalCredential).where(
                    TerminalCredential.tenant_id == tenant_id,
                    TerminalCredential.terminal_id == terminal.id,
                    TerminalCredential.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )

    now = utc_now()
    matched = False
    for cred in creds:
        if cred.expires_at and ensure_utc(cred.expires_at) <= now:
            continue
        if verify_password(cred.secret_hash, x_esisama_terminal_secret):
            matched = True
            break

    if not matched:
        raise AuthError("TERMINAL_INVALID_SECRET", "Invalid terminal secret.")

    branch = (
        await session.execute(
            select(Branch).where(Branch.id == terminal.branch_id, Branch.tenant_id == tenant_id)
        )
    ).scalar_one()

    terminal.last_seen_at = now
    await session.flush()

    branch_id_ctx.set(str(terminal.branch_id))
    terminal_id_ctx.set(str(terminal.id))
    request.state.principal_tenant_id = tenant_id

    return TerminalPrincipal(
        terminal_id=terminal.id,
        tenant_id=tenant_id,
        branch_id=terminal.branch_id,
        register_id=terminal.register_id,
        branch_code=branch.code,
        terminal_code=terminal.code,
        client_version=x_esisama_client_version,
        schema_version=x_esisama_schema_version,
    )


async def get_actor_context(
    request: Request,
    authorization: str | None = Header(default=None),
    x_esisama_terminal_id: str | None = Header(default=None),
    x_esisama_terminal_secret: str | None = Header(default=None),
    x_esisama_client_version: str = Header(default="1.0.0"),
    x_esisama_schema_version: int = Header(default=1),
    session: AsyncSession = Depends(get_db_session),
) -> ActorContext:
    """Authenticate either Bearer user JWT or Terminal credentials."""
    if authorization and authorization.startswith("Bearer "):
        principal = await get_current_principal(request, authorization, session)
        return ActorContext(
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            terminal_id=None,
            branch_id=None,
            roles=principal.roles,
            permissions=principal.permissions,
            is_terminal=False,
        )
    if x_esisama_terminal_id and x_esisama_terminal_secret:
        term = await get_terminal_principal(
            request,
            x_esisama_terminal_id,
            x_esisama_terminal_secret,
            x_esisama_client_version,
            x_esisama_schema_version,
            session,
        )
        return ActorContext(
            tenant_id=term.tenant_id,
            user_id=None,
            terminal_id=term.terminal_id,
            branch_id=term.branch_id,
            roles=["terminal"],
            permissions={"sales:create", "sales:read", "catalogue:read", "inventory:view"},
            is_terminal=True,
        )
    raise AuthError("AUTH_REQUIRED", "Bearer token or terminal credentials required.")


async def assert_subscription_allows_write(
    session: AsyncSession,
    tenant_id: uuid.UUID,
) -> None:
    """
    Enforce strict online trial & subscription write entitlements (ADR-007 / P0-D):
    - `trialing`: allowed ONLY while now <= current_period_end (never extended by offline grace).
    - `active`: allowed while now <= current_period_end, or explicit grace_until if set.
    - `past_due` / `grace_period`: allowed while now <= grace_until (or current_period_end).
    - `suspended` / `cancelled` / `expired`: rejected immediately.
    Read-only reporting/exports and sync outbox drains remain permitted when expired.
    """
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not sub:
        return  # No subscription row yet during initial bootstrap

    now = utc_now()
    period_end = ensure_utc(sub.current_period_end)

    if sub.status == "trialing":
        if now > period_end:
            raise ForbiddenError(
                "TRIAL_EXPIRED",
                "Your 14-day free trial has ended. Activate a subscription to resume selling.",
                details={"subscription_status": "expired"},
            )
        return

    if sub.status == "active":
        deadline = (
            max(period_end, ensure_utc(sub.grace_until))
            if sub.grace_until is not None
            else period_end
        )
        if now > deadline:
            raise ForbiddenError(
                "ENTITLEMENT_EXPIRED",
                "Subscription grace period expired. Account is in read-only export mode.",
                details={"subscription_status": "expired"},
            )
        return

    if sub.status in ("past_due", "grace_period"):
        deadline = ensure_utc(sub.grace_until) if sub.grace_until is not None else period_end
        if now > deadline:
            raise ForbiddenError(
                "ENTITLEMENT_EXPIRED",
                "Subscription grace period expired. Account is in read-only export mode.",
                details={"subscription_status": "expired"},
            )
        return

    raise ForbiddenError(
        "ENTITLEMENT_EXPIRED",
        "Subscription is expired or suspended. Account is in read-only export mode.",
        details={"subscription_status": sub.status},
    )
