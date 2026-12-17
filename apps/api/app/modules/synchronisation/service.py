import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.money import minor_to_decimal
from app.core.security import sha256_hex
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.modules.access.dependencies import (
    TerminalPrincipal,
    load_user_roles_and_permissions,
)
from app.modules.access.models import TenantMembership
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Terminal
from app.modules.cash_management.service import (
    close_shift,
    open_shift,
    record_cash_movement,
)
from app.modules.catalogue.models import TaxConfiguration
from app.modules.catalogue.service import list_catalogue_variants, list_effective_tax_configs
from app.modules.identity.models import User
from app.modules.inventory.models import StockBalance
from app.modules.inventory.service import apply_stock_movement
from app.modules.payments.models import Payment, PaymentEvent, PaymentReconciliation
from app.modules.sales.service import create_return, create_sale, void_sale
from app.modules.subscriptions.service import issue_entitlement_snapshot_dict
from app.modules.synchronisation.models import (
    IdempotencyRecord,
    SyncCursor,
    SyncDevice,
    SyncOperation,
    SyncQuarantine,
    SyncSession,
)
from app.modules.tenancy.models import Tenant, TenantSettings
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def _parse_semver(ver: str) -> tuple[int, ...]:
    parts: list[int] = []
    for p in ver.strip().lstrip("v").split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def _format_offline_verifier(pin_hash: str | None) -> str:
    """Prefix raw scrypt hex digests with `scrypt-v1:` for Desktop offline PIN verification."""
    if not pin_hash:
        return ""
    if pin_hash.startswith("scrypt-v1:"):
        return pin_hash
    return f"scrypt-v1:{pin_hash}"


def evaluate_client_compatibility(client_version: str, min_supported: str, latest: str) -> str:
    c = _parse_semver(client_version)
    m = _parse_semver(min_supported)
    lat = _parse_semver(latest)
    if c < m:
        return "UNSUPPORTED"
    if c < lat:
        return "UPGRADE_RECOMMENDED"
    return "SUPPORTED"


async def record_sync_device_evidence(
    session: AsyncSession,
    *,
    terminal: TerminalPrincipal,
    now: datetime,
    sync_status: str = "ok",
    bootstrap_completed: bool = False,
    catalogue_synced: bool = False,
    cashier_synced: bool = False,
) -> SyncDevice:
    """Upsert SyncDevice evidence timestamps and update Terminal.last_seen_at."""
    dev = (
        await session.execute(
            select(SyncDevice).where(
                SyncDevice.tenant_id == terminal.tenant_id,
                SyncDevice.terminal_id == terminal.terminal_id,
            )
        )
    ).scalar_one_or_none()
    if dev is None:
        dev = SyncDevice(
            tenant_id=terminal.tenant_id,
            terminal_id=terminal.terminal_id,
            client_version=terminal.client_version,
            schema_version=terminal.schema_version,
            last_sync_at=now,
            last_seen_at=now,
            last_sync_status=sync_status,
            last_successful_bootstrap_at=now if bootstrap_completed else None,
            last_catalogue_sync_at=now if catalogue_synced else None,
            last_cashier_sync_at=now if cashier_synced else None,
        )
        session.add(dev)
    else:
        dev.client_version = terminal.client_version
        dev.schema_version = terminal.schema_version
        dev.last_sync_at = now
        dev.last_seen_at = now
        dev.last_sync_status = sync_status
        if bootstrap_completed:
            dev.last_successful_bootstrap_at = now
        if catalogue_synced:
            dev.last_catalogue_sync_at = now
        if cashier_synced:
            dev.last_cashier_sync_at = now

    term_row = (
        await session.execute(
            select(Terminal).where(
                Terminal.id == terminal.terminal_id,
                Terminal.tenant_id == terminal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if term_row is not None:
        term_row.last_seen_at = now

    return dev


async def acknowledge_sync_cursor(
    session: AsyncSession,
    *,
    terminal: TerminalPrincipal,
    stream_key: str,
    cursor: str,
) -> None:
    """Persist terminal SyncCursor acknowledgment and refresh SyncDevice liveness."""
    now = utc_now()
    row = (
        await session.execute(
            select(SyncCursor).where(
                SyncCursor.tenant_id == terminal.tenant_id,
                SyncCursor.terminal_id == terminal.terminal_id,
                SyncCursor.stream == stream_key,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        session.add(
            SyncCursor(
                tenant_id=terminal.tenant_id,
                terminal_id=terminal.terminal_id,
                stream=stream_key,
                last_cursor=cursor,
                last_sync_at=now,
            )
        )
    else:
        row.last_cursor = cursor
        row.last_sync_at = now

    await record_sync_device_evidence(
        session,
        terminal=terminal,
        now=now,
        sync_status="ok",
        bootstrap_completed=(stream_key == "bootstrap"),
        catalogue_synced=(stream_key in ("bootstrap", "changes")),
        cashier_synced=(stream_key in ("bootstrap", "changes")),
    )
    await session.flush()


async def build_bootstrap_payload(
    session: AsyncSession,
    *,
    terminal: TerminalPrincipal,
    min_version: int = 0,
    limit: int = 200,
) -> dict[str, Any]:
    now = utc_now()
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == terminal.tenant_id))
    ).scalar_one()
    t_settings = (
        await session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == terminal.tenant_id)
        )
    ).scalar_one_or_none()

    tax_configs = await list_effective_tax_configs(session, tenant_id=terminal.tenant_id)
    variants = await list_catalogue_variants(
        session, tenant_id=terminal.tenant_id, min_version=min_version, limit=limit + 1
    )
    has_more = len(variants) > limit
    variants_page = variants[:limit]

    balances = (
        (
            await session.execute(
                select(StockBalance).where(
                    StockBalance.tenant_id == terminal.tenant_id,
                    StockBalance.branch_id == terminal.branch_id,
                )
            )
        )
        .scalars()
        .all()
    )
    bal_map = {str(b.variant_id): str(b.quantity_on_hand) for b in balances}
    for v in variants_page:
        v["quantity_on_hand"] = bal_map.get(str(v["variant_id"]), "0.000")

    # Cached cashiers (only active or revoked/suspended with PIN verifiers)
    members_rows = (
        await session.execute(
            select(TenantMembership, User)
            .join(User, User.id == TenantMembership.user_id)
            .where(TenantMembership.tenant_id == terminal.tenant_id)
        )
    ).all()
    cashiers: list[dict[str, Any]] = []
    for membership, user in members_rows:
        if membership.pin_hash and membership.pin_salt:
            roles, _ = await load_user_roles_and_permissions(session, membership.id)
            cashiers.append(
                {
                    "user_id": str(user.id),
                    "name": user.full_name,
                    "role": roles[0] if roles else "cashier",
                    "status": "active" if membership.status == "active" else "revoked",
                    "offline_verifier": _format_offline_verifier(membership.pin_hash),
                    "salt": membership.pin_salt,
                    "pin_version": membership.pin_version,
                }
            )

    entitlement_snapshot = await issue_entitlement_snapshot_dict(
        session, tenant_id=terminal.tenant_id, terminal_id=terminal.terminal_id
    )

    # Record sync device evidence & session
    await record_sync_device_evidence(
        session,
        terminal=terminal,
        now=now,
        sync_status="ok",
        bootstrap_completed=True,
        catalogue_synced=True,
        cashier_synced=True,
    )
    session.add(
        SyncSession(
            tenant_id=terminal.tenant_id,
            terminal_id=terminal.terminal_id,
            session_type="bootstrap",
            status="completed",
            started_at=now,
            completed_at=now,
        )
    )
    await session.flush()

    last_cat_ver = max((int(str(v["version"])) for v in variants_page), default=min_version)
    return {
        "tenant": {
            "id": str(tenant.id),
            "name": tenant.name,
            "currency_code": tenant.currency_code,
            "tin": tenant.tin,
            "prices_include_tax": t_settings.prices_include_tax if t_settings else True,
        },
        "branch": {
            "id": str(terminal.branch_id),
            "code": terminal.branch_code,
            "register_id": str(terminal.register_id),
            "terminal_id": str(terminal.terminal_id),
            "terminal_code": terminal.terminal_code,
        },
        "tax_configurations": [
            {
                "id": str(tc.id),
                "jurisdiction": tc.jurisdiction,
                "code": tc.code,
                "name": tc.name,
                "vat_rate_bps": tc.vat_rate_bps,
                "nhil_rate_bps": tc.nhil_rate_bps,
                "getfund_rate_bps": tc.getfund_rate_bps,
                "effective_from_utc": to_utc_iso(tc.effective_from_utc),
                "effective_to_utc": to_utc_iso(tc.effective_to_utc)
                if tc.effective_to_utc
                else None,
            }
            for tc in tax_configs
        ],
        "products": variants_page,
        "cashiers": cashiers,
        "entitlement_snapshot": entitlement_snapshot,
        "has_more": has_more,
        "cursor_state": {"since_utc": to_utc_iso(now), "cat_version": last_cat_ver},
    }


async def build_changes_payload(
    session: AsyncSession,
    *,
    terminal: TerminalPrincipal,
    since_utc: datetime,
    min_cat_version: int,
    limit: int = 200,
) -> dict[str, Any]:
    now = utc_now()
    variants = await list_catalogue_variants(
        session, tenant_id=terminal.tenant_id, min_version=min_cat_version, limit=limit
    )

    tax_configs = (
        (
            await session.execute(
                select(TaxConfiguration).where(
                    TaxConfiguration.updated_at > since_utc,
                    (TaxConfiguration.tenant_id.is_(None))
                    | (TaxConfiguration.tenant_id == terminal.tenant_id),
                )
            )
        )
        .scalars()
        .all()
    )

    members_rows = (
        await session.execute(
            select(TenantMembership, User)
            .join(User, User.id == TenantMembership.user_id)
            .where(
                TenantMembership.tenant_id == terminal.tenant_id,
                TenantMembership.updated_at > since_utc,
            )
        )
    ).all()
    cashier_updates: list[dict[str, Any]] = []
    for membership, user in members_rows:
        roles, _ = await load_user_roles_and_permissions(session, membership.id)
        cashier_updates.append(
            {
                "user_id": str(user.id),
                "name": user.full_name,
                "role": roles[0] if roles else "cashier",
                "status": "active" if membership.status == "active" else "revoked",
                "offline_verifier": _format_offline_verifier(membership.pin_hash),
                "salt": membership.pin_salt or "",
                "pin_version": membership.pin_version,
            }
        )

    payment_updates = (
        (
            await session.execute(
                select(Payment).where(
                    Payment.tenant_id == terminal.tenant_id,
                    Payment.method == "MOMO",
                    Payment.updated_at_utc > since_utc,
                )
            )
        )
        .scalars()
        .all()
    )

    stock_updates = (
        (
            await session.execute(
                select(StockBalance).where(
                    StockBalance.tenant_id == terminal.tenant_id,
                    StockBalance.branch_id == terminal.branch_id,
                    StockBalance.last_movement_at_utc > since_utc,
                )
            )
        )
        .scalars()
        .all()
    )

    entitlement_snapshot = await issue_entitlement_snapshot_dict(
        session, tenant_id=terminal.tenant_id, terminal_id=terminal.terminal_id
    )

    await record_sync_device_evidence(
        session,
        terminal=terminal,
        now=now,
        sync_status="ok",
        bootstrap_completed=False,
        catalogue_synced=True,
        cashier_synced=True,
    )
    await session.flush()

    next_cat_version = max((int(str(v["version"])) for v in variants), default=min_cat_version)
    return {
        "products": variants,
        "tax_configurations": [
            {
                "id": str(tc.id),
                "jurisdiction": tc.jurisdiction,
                "code": tc.code,
                "name": tc.name,
                "vat_rate_bps": tc.vat_rate_bps,
                "nhil_rate_bps": tc.nhil_rate_bps,
                "getfund_rate_bps": tc.getfund_rate_bps,
                "effective_from_utc": to_utc_iso(tc.effective_from_utc),
                "effective_to_utc": to_utc_iso(tc.effective_to_utc)
                if tc.effective_to_utc
                else None,
            }
            for tc in tax_configs
        ],
        "cashiers": cashier_updates,
        "payment_updates": [
            {
                "payment_id": str(p.id),
                "sale_id": str(p.sale_id),
                "status": p.status,
                "provider_ref": p.provider_ref,
                "updated_at_utc": to_utc_iso(p.updated_at_utc),
            }
            for p in payment_updates
        ],
        "stock_balances": [
            {
                "variant_id": str(b.variant_id),
                "quantity_on_hand": str(b.quantity_on_hand),
                "negative_flag": b.negative_flag,
                "version": b.version,
            }
            for b in stock_updates
        ],
        "entitlement_snapshot": entitlement_snapshot,
        "next_state": {"since_utc": to_utc_iso(now), "cat_version": next_cat_version},
    }


async def _execute_single_sync_operation(
    session: AsyncSession,
    *,
    terminal: TerminalPrincipal,
    op: dict[str, Any],
) -> tuple[str, bool, list[dict[str, Any]]]:
    """Execute one sync operation inside a savepoint (`begin_nested`)."""
    event_type = str(op["event_type"])
    payload = dict(op["payload"])
    op_idem = str(op["idempotency_key"])
    occurred = ensure_utc(datetime.fromisoformat(str(op["occurred_at_utc"]).replace("Z", "+00:00")))

    if event_type == "SHIFT_OPENED":
        opening_float = (
            Decimal(str(payload["opening_float"]))
            if payload.get("opening_float") is not None
            else minor_to_decimal(int(payload.get("opening_float_minor", 0)))
        )
        await open_shift(
            session,
            tenant_id=terminal.tenant_id,
            terminal_id=terminal.terminal_id,
            cashier_id=uuid.UUID(str(payload["cashier_id"])),
            opening_float=opening_float,
            shift_id=uuid.UUID(str(payload["shift_id"])),
            opened_at_utc=occurred,
        )
        return "ACCEPTED", False, []

    if event_type == "SHIFT_CLOSED":
        closing_cash = (
            Decimal(str(payload["closing_cash"]))
            if payload.get("closing_cash") is not None
            else minor_to_decimal(int(payload.get("closing_cash_minor", 0)))
        )
        actor_raw = payload.get("actor_id") or payload.get("cashier_id")
        await close_shift(
            session,
            tenant_id=terminal.tenant_id,
            shift_id=uuid.UUID(str(payload["shift_id"])),
            closing_cash=closing_cash,
            actor_id=uuid.UUID(str(actor_raw)),
            closed_at_utc=occurred,
        )
        return "ACCEPTED", False, []

    if event_type == "CASH_MOVEMENT_RECORDED":
        amount = (
            Decimal(str(payload["amount"]))
            if payload.get("amount") is not None
            else minor_to_decimal(int(payload.get("amount_minor", 0)))
        )
        await record_cash_movement(
            session,
            tenant_id=terminal.tenant_id,
            shift_id=uuid.UUID(str(payload["shift_id"])),
            movement_type=str(payload["movement_type"]),
            amount=amount,
            reason=str(payload["reason"]),
            actor_id=uuid.UUID(str(payload["actor_id"])),
            movement_id=uuid.UUID(str(payload["movement_id"]))
            if payload.get("movement_id")
            else None,
            occurred_at_utc=occurred,
        )
        return "ACCEPTED", False, []

    if event_type == "SALE_COMPLETED":
        payload.setdefault("terminal_id", str(terminal.terminal_id))
        payload.setdefault("branch_id", str(terminal.branch_id))
        payload.setdefault("register_id", str(terminal.register_id))
        sale_res, already = await create_sale(
            session,
            tenant_id=terminal.tenant_id,
            payload=payload,
            idempotency_key=op_idem,
            actor_user_id=uuid.UUID(str(payload["cashier_id"]))
            if payload.get("cashier_id")
            else None,
            enforce_subscription=False,  # Offline queued sales must drain even if expired (ADR-007)
        )
        status_label = "DUPLICATE" if already else "ACCEPTED"
        return status_label, already, list(sale_res.get("conflicts", []))

    if event_type == "SALE_VOIDED":
        await void_sale(
            session,
            tenant_id=terminal.tenant_id,
            sale_id=uuid.UUID(str(payload["sale_id"])),
            reason=str(payload["reason"]),
            actor_user_id=uuid.UUID(str(payload["actor_id"])),
            approved_by=uuid.UUID(str(payload.get("approved_by") or payload["actor_id"])),
        )
        return "ACCEPTED", False, []

    if event_type == "RETURN_CREATED":
        await create_return(
            session,
            tenant_id=terminal.tenant_id,
            sale_id=uuid.UUID(str(payload["sale_id"])),
            items=list(payload["items"]),
            reason=str(payload["reason"]),
            actor_user_id=uuid.UUID(str(payload["actor_id"])),
            approved_by=uuid.UUID(str(payload["approved_by"]))
            if payload.get("approved_by")
            else None,
            refund_method=str(payload.get("refund_method", "CASH")),
            return_id=uuid.UUID(str(payload["return_id"])) if payload.get("return_id") else None,
        )
        return "ACCEPTED", False, []

    if event_type == "STOCK_MOVEMENT_RECORDED":
        await apply_stock_movement(
            session,
            tenant_id=terminal.tenant_id,
            branch_id=terminal.branch_id,
            variant_id=uuid.UUID(str(payload["variant_id"])),
            movement_type=str(payload["movement_type"]),
            quantity_delta=Decimal(str(payload["quantity_delta"])),
            reference_type=str(payload.get("reference_type", "terminal_adjustment")),
            reference_id=uuid.UUID(str(payload["reference_id"])),
            reason=str(payload["reason"]),
            actor_id=uuid.UUID(str(payload["actor_id"])),
            terminal_id=terminal.terminal_id,
            occurred_at_utc=occurred,
            movement_id=uuid.UUID(str(payload["movement_id"]))
            if payload.get("movement_id")
            else None,
        )
        return "ACCEPTED", False, []

    if event_type == "PAYMENT_OVERRIDE_RECORDED":
        pay_id = uuid.UUID(str(payload["payment_id"]))
        pay = (
            await session.execute(
                select(Payment).where(Payment.id == pay_id, Payment.tenant_id == terminal.tenant_id)
            )
        ).scalar_one_or_none()
        if not pay:
            raise NotFoundError("PAYMENT_NOT_FOUND", "Payment not found for override.")
        pay.goods_released_override = True
        pay.override_by = uuid.UUID(str(payload["override_by"]))
        pay.override_reason = str(payload["override_reason"])
        session.add(
            PaymentEvent(
                tenant_id=terminal.tenant_id,
                payment_id=pay.id,
                from_status=pay.status,
                to_status=pay.status,
                source="terminal_override_sync",
                payload_json=payload,
            )
        )
        session.add(
            PaymentReconciliation(
                tenant_id=terminal.tenant_id,
                payment_id=pay.id,
                reason=f"Offline supervisor override: {pay.override_reason}",
                status="NEEDS_RECONCILIATION",
            )
        )
        await record_audit_event(
            session,
            tenant_id=terminal.tenant_id,
            branch_id=terminal.branch_id,
            terminal_id=terminal.terminal_id,
            actor_user_id=pay.override_by,
            action="MOMO_SUPERVISOR_OVERRIDE",
            entity_type="payment",
            entity_id=pay.id,
            metadata={"reason": pay.override_reason, "source": "terminal_override_sync"},
        )
        return "ACCEPTED", False, []

    if event_type == "AUDIT_EVENT_RECORDED":
        actor_raw = payload.get("actor_id") or payload.get("actor_user_id")
        await record_audit_event(
            session,
            tenant_id=terminal.tenant_id,
            branch_id=terminal.branch_id,
            terminal_id=terminal.terminal_id,
            actor_user_id=uuid.UUID(str(actor_raw)) if actor_raw else None,
            action=str(payload["action"]),
            entity_type=payload.get("entity_type"),
            entity_id=uuid.UUID(str(payload["entity_id"])) if payload.get("entity_id") else None,
            metadata=dict(payload.get("metadata", {})),
        )
        return "ACCEPTED", False, []

    raise AppError(
        "UNSUPPORTED_EVENT_TYPE", f"Unsupported sync event_type '{event_type}'.", status_code=422
    )


async def process_sync_push(
    session: AsyncSession,
    *,
    terminal: TerminalPrincipal,
    operations: list[dict[str, Any]],
    batch_idempotency_key: str,
) -> dict[str, Any]:
    """Process a batch of up to 50 outbox operations idempotently with quarantine isolation."""
    if len(operations) > 50:
        raise AppError(
            "BATCH_TOO_LARGE", "Maximum 50 operations per sync/push request.", status_code=422
        )

    req_hash = sha256_hex(
        json.dumps(operations, separators=(",", ":"), sort_keys=True, default=str)
    )
    existing_batch = (
        await session.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.tenant_id == terminal.tenant_id,
                IdempotencyRecord.scope == "SYNC_PUSH",
                IdempotencyRecord.idempotency_key == batch_idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing_batch is not None:
        if existing_batch.request_hash != req_hash:
            raise ConflictError(
                "ID_COLLISION_OR_TENANT_MISMATCH",
                "Sync push Idempotency-Key reused with different payload.",
            )
        return dict(existing_batch.response_body)

    results: list[dict[str, Any]] = []
    now = utc_now()

    for op in operations:
        op_id = uuid.UUID(str(op["operation_id"]))
        op_idem = str(op["idempotency_key"])
        event_type = str(op["event_type"])
        schema_ver = int(op.get("event_schema_version", 1))

        existing_op = (
            await session.execute(
                select(SyncOperation).where(
                    SyncOperation.tenant_id == terminal.tenant_id,
                    SyncOperation.idempotency_key == op_idem,
                )
            )
        ).scalar_one_or_none()
        if existing_op is not None:
            results.append(
                {
                    "operation_id": str(op_id),
                    "status": "DUPLICATE",
                    "already_existed": True,
                }
            )
            continue

        try:
            async with session.begin_nested():
                status_label, already_existed, conflicts = await _execute_single_sync_operation(
                    session, terminal=terminal, op=op
                )
                if not already_existed:
                    session.add(
                        SyncOperation(
                            tenant_id=terminal.tenant_id,
                            terminal_id=terminal.terminal_id,
                            operation_id=op_id,
                            idempotency_key=op_idem,
                            event_type=event_type,
                            event_schema_version=schema_ver,
                            status=status_label,
                            processed_at=now,
                        )
                    )
            results.append(
                {
                    "operation_id": str(op_id),
                    "status": status_label,
                    "already_existed": already_existed,
                    "conflicts": conflicts,
                }
            )
        except Exception as exc:
            err_code = exc.code if isinstance(exc, AppError) else "SYNC_PROCESSING_ERROR"
            err_msg = exc.message if isinstance(exc, AppError) else str(exc)

            quarantine_row = (
                await session.execute(
                    select(SyncQuarantine).where(
                        SyncQuarantine.tenant_id == terminal.tenant_id,
                        SyncQuarantine.operation_id == op_id,
                    )
                )
            ).scalar_one_or_none()

            attempt_entry = {
                "attempt_no": (quarantine_row.attempt_count + 1) if quarantine_row else 1,
                "error_code": err_code,
                "error_message": err_msg,
                "attempted_at_utc": to_utc_iso(now),
            }
            if quarantine_row is None:
                quarantine_row = SyncQuarantine(
                    tenant_id=terminal.tenant_id,
                    terminal_id=terminal.terminal_id,
                    operation_id=op_id,
                    event_type=event_type,
                    payload_json=op,
                    failure_reason=err_msg,
                    attempt_count=1,
                    attempt_history_json=[attempt_entry],
                    status="QUARANTINED",
                    last_attempt_at=now,
                )
                session.add(quarantine_row)
            else:
                quarantine_row.attempt_count += 1
                quarantine_row.failure_reason = err_msg
                quarantine_row.attempt_history_json = [
                    *quarantine_row.attempt_history_json,
                    attempt_entry,
                ]
                quarantine_row.status = "QUARANTINED"
                quarantine_row.last_attempt_at = now
            await session.flush()

            results.append(
                {
                    "operation_id": str(op_id),
                    "status": "QUARANTINED",
                    "already_existed": False,
                    "error_code": err_code,
                    "error_message": err_msg,
                }
            )

    entitlement_snapshot = await issue_entitlement_snapshot_dict(
        session, tenant_id=terminal.tenant_id, terminal_id=terminal.terminal_id
    )
    response_body: dict[str, Any] = {
        "results": results,
        "entitlement_snapshot": entitlement_snapshot,
    }
    session.add(
        IdempotencyRecord(
            tenant_id=terminal.tenant_id,
            scope="SYNC_PUSH",
            idempotency_key=batch_idempotency_key,
            request_hash=req_hash,
            response_status=200,
            response_body=response_body,
            expires_at=now + timedelta(days=30),
        )
    )
    await session.flush()
    return response_body


async def retry_quarantined_operation(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    operation_id: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
) -> SyncQuarantine:
    """
    Transition a quarantined operation to RETRY_PENDING and attempt re-execution
    while preserving full attempt_history_json.
    """
    q_row = (
        await session.execute(
            select(SyncQuarantine)
            .where(
                SyncQuarantine.tenant_id == tenant_id,
                SyncQuarantine.operation_id == operation_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not q_row:
        raise NotFoundError("QUARANTINE_NOT_FOUND", "Quarantined sync operation not found.")

    now = utc_now()
    q_row.status = "RETRY_PENDING"
    q_row.last_attempt_at = now
    await session.flush()

    from app.modules.branches.models import Branch, Terminal

    term_row = (
        await session.execute(
            select(Terminal).where(
                Terminal.id == q_row.terminal_id, Terminal.tenant_id == tenant_id
            )
        )
    ).scalar_one()
    branch_row = (
        await session.execute(select(Branch).where(Branch.id == term_row.branch_id))
    ).scalar_one()
    term_principal = TerminalPrincipal(
        terminal_id=term_row.id,
        tenant_id=tenant_id,
        branch_id=term_row.branch_id,
        register_id=term_row.register_id,
        branch_code=branch_row.code,
        terminal_code=term_row.code,
        client_version="1.0.0",
        schema_version=1,
    )

    try:
        async with session.begin_nested():
            status_label, _, _ = await _execute_single_sync_operation(
                session, terminal=term_principal, op=q_row.payload_json
            )
            session.add(
                SyncOperation(
                    tenant_id=tenant_id,
                    terminal_id=term_row.id,
                    operation_id=q_row.operation_id,
                    idempotency_key=str(q_row.payload_json["idempotency_key"]),
                    event_type=q_row.event_type,
                    event_schema_version=int(q_row.payload_json.get("event_schema_version", 1)),
                    status=status_label,
                    processed_at=now,
                )
            )
        q_row.attempt_count += 1
        q_row.attempt_history_json = [
            *q_row.attempt_history_json,
            {
                "attempt_no": q_row.attempt_count,
                "status": "RESOLVED",
                "attempted_at_utc": to_utc_iso(now),
            },
        ]
        q_row.status = "RESOLVED"
    except Exception as exc:
        err_msg = exc.message if isinstance(exc, AppError) else str(exc)
        q_row.attempt_count += 1
        q_row.failure_reason = err_msg
        q_row.attempt_history_json = [
            *q_row.attempt_history_json,
            {
                "attempt_no": q_row.attempt_count,
                "status": "QUARANTINED",
                "error_message": err_msg,
                "attempted_at_utc": to_utc_iso(now),
            },
        ]
        q_row.status = "QUARANTINED"

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        terminal_id=q_row.terminal_id,
        actor_user_id=actor_user_id,
        action="SYNC_QUARANTINE_RETRIED",
        entity_type="sync_quarantine",
        entity_id=q_row.id,
        metadata={"operation_id": str(operation_id), "result_status": q_row.status},
    )
    await session.flush()
    return q_row
