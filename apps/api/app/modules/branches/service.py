import re
import uuid

from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.security import generate_opaque_token, hash_password
from app.core.time import utc_now
from app.modules.access.dependencies import assert_subscription_allows_write
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Branch, Register, Terminal, TerminalCredential
from app.modules.subscriptions.limits import check_entitlement_limit
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

_CODE_RE = re.compile(r"^[A-Z0-9]{2,8}$")


def validate_short_code(code: str, field_name: str) -> str:
    norm = code.strip().upper()
    if not _CODE_RE.match(norm):
        raise AppError(
            "INVALID_CODE_FORMAT",
            f"{field_name} must be 2-8 uppercase alphanumeric characters.",
            status_code=422,
        )
    return norm


async def create_branch(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    code: str,
    name: str,
    address: str | None = None,
    phone: str | None = None,
) -> Branch:
    await assert_subscription_allows_write(session, tenant_id)
    branch_count = (
        await session.execute(
            select(func.count(Branch.id)).where(
                Branch.tenant_id == tenant_id, Branch.is_active.is_(True)
            )
        )
    ).scalar_one()
    await check_entitlement_limit(session, tenant_id, "max_branches", int(branch_count))

    norm_code = validate_short_code(code, "branch code")
    exists = (
        await session.execute(
            select(Branch).where(Branch.tenant_id == tenant_id, Branch.code == norm_code)
        )
    ).scalar_one_or_none()
    if exists:
        raise ConflictError("BRANCH_CODE_EXISTS", f"Branch code '{norm_code}' already exists.")

    branch = Branch(
        tenant_id=tenant_id,
        code=norm_code,
        name=name.strip(),
        address=address,
        phone=phone,
    )
    session.add(branch)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=branch.id,
        actor_user_id=actor_user_id,
        action="BRANCH_CREATED",
        entity_type="branch",
        entity_id=branch.id,
        metadata={"code": branch.code},
    )
    return branch


async def create_register(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    branch_id: uuid.UUID,
    code: str,
    name: str,
) -> Register:
    await assert_subscription_allows_write(session, tenant_id)
    branch = (
        await session.execute(
            select(Branch).where(Branch.id == branch_id, Branch.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not branch:
        raise NotFoundError("BRANCH_NOT_FOUND", "Branch not found.")

    norm_code = code.strip().upper()
    exists = (
        await session.execute(
            select(Register).where(
                Register.tenant_id == tenant_id,
                Register.branch_id == branch_id,
                Register.code == norm_code,
            )
        )
    ).scalar_one_or_none()
    if exists:
        raise ConflictError("REGISTER_CODE_EXISTS", f"Register '{norm_code}' already exists.")

    register = Register(
        tenant_id=tenant_id,
        branch_id=branch_id,
        code=norm_code,
        name=name.strip(),
    )
    session.add(register)
    await session.flush()
    return register


async def register_terminal(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    branch_id: uuid.UUID,
    register_id: uuid.UUID,
    terminal_code: str,
    device_name: str | None = None,
) -> tuple[Terminal, Branch, str]:
    await assert_subscription_allows_write(session, tenant_id)
    term_count = (
        await session.execute(
            select(func.count(Terminal.id)).where(
                Terminal.tenant_id == tenant_id, Terminal.status == "active"
            )
        )
    ).scalar_one()
    await check_entitlement_limit(session, tenant_id, "max_terminals", int(term_count))

    branch = (
        await session.execute(
            select(Branch).where(Branch.id == branch_id, Branch.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not branch:
        raise NotFoundError("BRANCH_NOT_FOUND", "Branch not found.")

    register = (
        await session.execute(
            select(Register).where(
                Register.id == register_id,
                Register.branch_id == branch_id,
                Register.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not register:
        raise NotFoundError("REGISTER_NOT_FOUND", "Register not found in branch.")

    norm_code = validate_short_code(terminal_code, "terminal_code")
    exists = (
        await session.execute(
            select(Terminal).where(
                Terminal.tenant_id == tenant_id,
                Terminal.branch_id == branch_id,
                Terminal.code == norm_code,
            )
        )
    ).scalar_one_or_none()
    if exists:
        raise ConflictError(
            "TERMINAL_CODE_EXISTS", f"Terminal '{norm_code}' already exists in branch."
        )

    terminal = Terminal(
        tenant_id=tenant_id,
        branch_id=branch_id,
        register_id=register_id,
        code=norm_code,
        device_name=device_name,
        status="active",
    )
    session.add(terminal)
    await session.flush()

    raw_secret = f"est_{generate_opaque_token(32)}"
    cred = TerminalCredential(
        tenant_id=tenant_id,
        terminal_id=terminal.id,
        key_prefix=raw_secret[:12],
        secret_hash=hash_password(raw_secret),
        status="active",
    )
    session.add(cred)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=branch.id,
        terminal_id=terminal.id,
        actor_user_id=actor_user_id,
        action="TERMINAL_REGISTERED",
        entity_type="terminal",
        entity_id=terminal.id,
        metadata={"terminal_code": terminal.code, "branch_code": branch.code},
    )
    return terminal, branch, raw_secret


async def rotate_terminal_secret(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    terminal_id: uuid.UUID,
) -> str:
    await assert_subscription_allows_write(session, tenant_id)
    terminal = (
        await session.execute(
            select(Terminal).where(Terminal.id == terminal_id, Terminal.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not terminal:
        raise NotFoundError("TERMINAL_NOT_FOUND", "Terminal not found.")

    active_creds = (
        (
            await session.execute(
                select(TerminalCredential).where(
                    TerminalCredential.tenant_id == tenant_id,
                    TerminalCredential.terminal_id == terminal_id,
                    TerminalCredential.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    for cred in active_creds:
        cred.status = "rotated"
        cred.expires_at = utc_now()

    raw_secret = f"est_{generate_opaque_token(32)}"
    session.add(
        TerminalCredential(
            tenant_id=tenant_id,
            terminal_id=terminal_id,
            key_prefix=raw_secret[:12],
            secret_hash=hash_password(raw_secret),
            status="active",
        )
    )
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=terminal.branch_id,
        terminal_id=terminal.id,
        actor_user_id=actor_user_id,
        action="TERMINAL_SECRET_ROTATED",
        entity_type="terminal",
        entity_id=terminal.id,
    )
    return raw_secret


async def revoke_terminal(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    terminal_id: uuid.UUID,
) -> Terminal:
    await assert_subscription_allows_write(session, tenant_id)
    terminal = (
        await session.execute(
            select(Terminal).where(Terminal.id == terminal_id, Terminal.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not terminal:
        raise NotFoundError("TERMINAL_NOT_FOUND", "Terminal not found.")

    terminal.status = "revoked"
    active_creds = (
        (
            await session.execute(
                select(TerminalCredential).where(
                    TerminalCredential.tenant_id == tenant_id,
                    TerminalCredential.terminal_id == terminal_id,
                    TerminalCredential.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    now = utc_now()
    for cred in active_creds:
        cred.status = "revoked"
        cred.expires_at = now
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=terminal.branch_id,
        terminal_id=terminal.id,
        actor_user_id=actor_user_id,
        action="TERMINAL_REVOKED",
        entity_type="terminal",
        entity_id=terminal.id,
        metadata={"terminal_code": terminal.code},
    )
    return terminal
