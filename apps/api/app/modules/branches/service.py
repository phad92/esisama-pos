import re
import secrets
import uuid
from datetime import timedelta

from app.core.db import set_tenant_rls
from app.core.errors import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.logging import get_logger
from app.core.security import (
    generate_opaque_token,
    hash_password,
    load_entitlement_signing_keys,
    sha256_hex,
)
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.modules.access.dependencies import assert_subscription_allows_write
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import (
    Branch,
    Register,
    Terminal,
    TerminalCredential,
    TerminalPairingCode,
)
from app.modules.subscriptions.limits import check_entitlement_limit
from app.modules.tenancy.models import Tenant
from cryptography.hazmat.primitives import serialization
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger("esisama.pairing")
_PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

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
    actor_user_id: uuid.UUID | None,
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
    unused_codes = (
        (
            await session.execute(
                select(TerminalPairingCode).where(
                    TerminalPairingCode.tenant_id == tenant_id,
                    TerminalPairingCode.terminal_id == terminal_id,
                    TerminalPairingCode.consumed_at_utc.is_(None),
                    TerminalPairingCode.revoked_at_utc.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for code_row in unused_codes:
        code_row.revoked_at_utc = now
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


def _normalize_pairing_code(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw.strip().upper())
    if cleaned.startswith("ESI") and len(cleaned) == 11:
        cleaned = cleaned[3:]
    if len(cleaned) != 8:
        raise AppError(
            "INVALID_PAIRING_CODE",
            "Pairing code must follow the format ESI-XXXX-XXXX.",
            status_code=422,
        )
    return f"ESI-{cleaned[:4]}-{cleaned[4:]}"


async def issue_terminal_pairing_code(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    terminal_id: uuid.UUID,
    ttl_minutes: int = 15,
) -> dict[str, object]:
    """
    Generate a single-use, 15-minute cryptographically random pairing code (`ESI-XXXX-XXXX`)
    for an active terminal, revoking any prior unused codes for the same terminal.
    """
    await assert_subscription_allows_write(session, tenant_id)
    terminal = (
        await session.execute(
            select(Terminal)
            .where(Terminal.id == terminal_id, Terminal.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not terminal:
        raise NotFoundError("TERMINAL_NOT_FOUND", "Terminal not found.")
    if terminal.status != "active":
        raise ForbiddenError("TERMINAL_REVOKED", "Cannot pair a revoked or retired terminal.")

    now = utc_now()
    existing_unused = (
        (
            await session.execute(
                select(TerminalPairingCode).where(
                    TerminalPairingCode.tenant_id == tenant_id,
                    TerminalPairingCode.terminal_id == terminal_id,
                    TerminalPairingCode.consumed_at_utc.is_(None),
                    TerminalPairingCode.revoked_at_utc.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in existing_unused:
        row.revoked_at_utc = now

    raw_part1 = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(4))
    raw_part2 = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(4))
    raw_code = f"ESI-{raw_part1}-{raw_part2}"
    expires_at = now + timedelta(minutes=ttl_minutes)

    pairing_row = TerminalPairingCode(
        tenant_id=tenant_id,
        terminal_id=terminal.id,
        code_hash=sha256_hex(raw_code),
        expires_at_utc=expires_at,
        created_by=actor_user_id,
    )
    session.add(pairing_row)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=terminal.branch_id,
        terminal_id=terminal.id,
        actor_user_id=actor_user_id,
        action="TERMINAL_PAIRING_CODE_ISSUED",
        entity_type="terminal_pairing_code",
        entity_id=pairing_row.id,
        metadata={"terminal_code": terminal.code, "expires_at_utc": to_utc_iso(expires_at)},
    )
    return {
        "pairing_code": raw_code,
        "terminal_id": str(terminal.id),
        "terminal_code": terminal.code,
        "expires_at_utc": to_utc_iso(expires_at),
    }


async def consume_terminal_pairing_code(
    session: AsyncSession,
    *,
    raw_code: str,
    device_name: str | None = None,
    client_ip: str = "unknown",
) -> dict[str, object]:
    """
    Atomically consume a single-use pairing code (`SELECT ... FOR UPDATE`), revoke any prior
    credentials, issue a new terminal secret, and mark the terminal paired.
    """
    normalized = _normalize_pairing_code(raw_code)
    code_hash = sha256_hex(normalized)

    resolved = (
        await session.execute(
            text(
                "SELECT pairing_code_id, tenant_id, terminal_id "
                "FROM resolve_pairing_code_tenant(:ch)"
            ),
            {"ch": code_hash},
        )
    ).first()
    if resolved is None:
        logger.warning(
            "terminal_pairing_failed",
            extra={"extra_data": {"reason": "invalid_or_expired", "client_ip": client_ip}},
        )
        raise AppError(
            "PAIRING_CODE_INVALID_OR_EXPIRED",
            "Terminal pairing code is invalid, expired, revoked, or already used.",
            status_code=401,
        )

    pairing_id = uuid.UUID(str(resolved.pairing_code_id))
    tenant_id = uuid.UUID(str(resolved.tenant_id))
    terminal_id = uuid.UUID(str(resolved.terminal_id))
    await set_tenant_rls(session, tenant_id)

    pairing_row = (
        await session.execute(
            select(TerminalPairingCode)
            .where(
                TerminalPairingCode.id == pairing_id,
                TerminalPairingCode.tenant_id == tenant_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    terminal = (
        await session.execute(
            select(Terminal)
            .where(Terminal.id == terminal_id, Terminal.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()

    now = utc_now()
    if (
        pairing_row is None
        or pairing_row.consumed_at_utc is not None
        or pairing_row.revoked_at_utc is not None
        or ensure_utc(pairing_row.expires_at_utc) <= now
    ):
        await record_audit_event(
            session,
            tenant_id=tenant_id,
            terminal_id=terminal_id,
            action="TERMINAL_PAIRING_FAILED",
            entity_type="terminal_pairing_code",
            entity_id=pairing_id,
            metadata={"reason": "already_consumed_or_expired", "client_ip": client_ip},
        )
        raise ConflictError(
            "PAIRING_CODE_CONSUMED",
            "Terminal pairing code has already been consumed or expired.",
        )

    if terminal is None or terminal.status != "active":
        await record_audit_event(
            session,
            tenant_id=tenant_id,
            terminal_id=terminal_id,
            action="TERMINAL_PAIRING_FAILED",
            entity_type="terminal",
            entity_id=terminal_id,
            metadata={"reason": "terminal_revoked", "client_ip": client_ip},
        )
        raise ForbiddenError("TERMINAL_REVOKED", "Terminal is revoked or inactive.")

    tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
    if tenant.status != "active":
        raise ForbiddenError("TENANT_SUSPENDED", "Business account is suspended.")

    branch = (
        await session.execute(
            select(Branch).where(Branch.id == terminal.branch_id, Branch.tenant_id == tenant_id)
        )
    ).scalar_one()

    pairing_row.consumed_at_utc = now
    terminal.paired_at = now
    if device_name and device_name.strip():
        terminal.device_name = device_name.strip()[:120]

    prior_creds = (
        (
            await session.execute(
                select(TerminalCredential)
                .where(
                    TerminalCredential.tenant_id == tenant_id,
                    TerminalCredential.terminal_id == terminal.id,
                    TerminalCredential.status == "active",
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    for cred in prior_creds:
        cred.status = "rotated"
        cred.expires_at = now

    raw_secret = f"est_{generate_opaque_token(32)}"
    session.add(
        TerminalCredential(
            tenant_id=tenant_id,
            terminal_id=terminal.id,
            key_prefix=raw_secret[:12],
            secret_hash=hash_password(raw_secret),
            status="active",
        )
    )
    await session.flush()

    _, pub_key = load_entitlement_signing_keys()
    pub_pem = pub_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=branch.id,
        terminal_id=terminal.id,
        action="TERMINAL_PAIRED",
        entity_type="terminal",
        entity_id=terminal.id,
        metadata={
            "pairing_code_id": str(pairing_row.id),
            "terminal_code": terminal.code,
            "branch_code": branch.code,
            "client_ip": client_ip,
        },
    )

    return {
        "tenant_id": str(tenant.id),
        "tenant_name": tenant.name,
        "branch_id": str(branch.id),
        "branch_code": branch.code,
        "register_id": str(terminal.register_id),
        "terminal_id": str(terminal.id),
        "terminal_code": terminal.code,
        "terminal_secret": raw_secret,
        "key_prefix": raw_secret[:12],
        "entitlement_public_key_pem": pub_pem,
        "paired_at_utc": to_utc_iso(now),
    }
