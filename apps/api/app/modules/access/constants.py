from app.modules.access.models import Permission, Role, RolePermission
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

SYSTEM_PERMISSIONS: dict[str, str] = {
    "sales:create": "Create and complete sales transactions",
    "sales:read": "View sales and receipt history",
    "sales:void": "Void completed sales",
    "sales:return": "Process partial or full sales returns",
    "discounts:override": "Authorize above-policy discounts",
    "momo:override": "Authorize release of goods prior to MoMo confirmation",
    "inventory:view": "View stock balances, movements, and alerts",
    "inventory:adjust": "Record stock adjustments and resolve reconciliation alerts",
    "catalogue:read": "View products, variants, prices, and tax configurations",
    "catalogue:manage": "Create and update products, variants, prices, and categories",
    "branches:manage": "Create and manage branches and registers",
    "terminals:manage": "Register terminals and rotate terminal credentials",
    "shifts:manage": "Open/close cash shifts and record cash movements",
    "reports:view": "View and export operational sales, tender, and tax reports",
    "users:manage": "Manage tenant users, roles, and cashier PINs",
    "settings:manage": "Manage tenant settings and tax configurations",
    "subscriptions:manage": "Manage prepaid subscriptions and MoMo renewals",
    "sync:manage": "Inspect and resolve sync conflicts and quarantine",
    "audit:view": "Inspect security and financial audit logs",
}

SYSTEM_ROLE_PERMISSIONS: dict[str, list[str]] = {
    "owner": list(SYSTEM_PERMISSIONS.keys()),
    "admin": list(SYSTEM_PERMISSIONS.keys()),
    "manager": [
        "sales:create",
        "sales:read",
        "sales:void",
        "sales:return",
        "discounts:override",
        "momo:override",
        "inventory:view",
        "inventory:adjust",
        "catalogue:read",
        "catalogue:manage",
        "branches:manage",
        "terminals:manage",
        "shifts:manage",
        "reports:view",
        "users:manage",
        "sync:manage",
        "audit:view",
    ],
    "supervisor": [
        "sales:create",
        "sales:read",
        "sales:void",
        "sales:return",
        "discounts:override",
        "momo:override",
        "inventory:view",
        "catalogue:read",
        "shifts:manage",
        "reports:view",
    ],
    "cashier": [
        "sales:create",
        "sales:read",
        "inventory:view",
        "catalogue:read",
        "shifts:manage",
    ],
}


async def ensure_rbac_seeded(session: AsyncSession) -> dict[str, Role]:
    """Idempotently seed system roles, permissions, and role_permissions."""
    existing_perms = {
        p.code: p for p in (await session.execute(select(Permission))).scalars().all()
    }
    for code, desc in SYSTEM_PERMISSIONS.items():
        if code not in existing_perms:
            perm = Permission(code=code, description=desc)
            session.add(perm)
            existing_perms[code] = perm
    await session.flush()

    existing_roles = {
        r.code: r
        for r in (
            await session.execute(
                select(Role).where(Role.tenant_id.is_(None), Role.is_system.is_(True))
            )
        )
        .scalars()
        .all()
    }
    for role_code in SYSTEM_ROLE_PERMISSIONS:
        if role_code not in existing_roles:
            role = Role(
                tenant_id=None,
                code=role_code,
                name=role_code.capitalize(),
                is_system=True,
            )
            session.add(role)
            existing_roles[role_code] = role
    await session.flush()

    existing_links = {
        (rp.role_id, rp.permission_id)
        for rp in (await session.execute(select(RolePermission))).scalars().all()
    }
    for role_code, perm_codes in SYSTEM_ROLE_PERMISSIONS.items():
        role = existing_roles[role_code]
        for p_code in perm_codes:
            perm = existing_perms[p_code]
            if (role.id, perm.id) not in existing_links:
                session.add(RolePermission(role_id=role.id, permission_id=perm.id))
                existing_links.add((role.id, perm.id))
    await session.flush()
    return existing_roles
