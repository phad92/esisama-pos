import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.core.errors import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.money import decimal_to_minor, minor_to_decimal
from app.core.security import sha256_hex
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.core.uuidv7 import uuid7
from app.modules.access.dependencies import assert_subscription_allows_write
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Branch, Terminal
from app.modules.catalogue.models import Product, ProductVariant, TaxConfiguration
from app.modules.fiscalisation.service import submit_fiscal_document
from app.modules.inventory.service import apply_stock_movement
from app.modules.payments.models import Payment, PaymentAllocation, PaymentEvent
from app.modules.payments.service import mask_phone, payment_allows_goods_release
from app.modules.sales.models import (
    Refund,
    Return,
    ReturnItem,
    Sale,
    SaleDiscount,
    SaleItem,
    SaleTax,
    Void,
)
from app.modules.sales.receipts import (
    RECEIPT_NUMBER_RE,
    allocate_next_credit_note_number,
    allocate_next_terminal_receipt,
    compute_sale_row_hash,
)
from app.modules.sales.tax_engine import (
    GH_ACT_1151_DEFAULT_CONFIG,
    ReturnLineInput,
    TaxClass,
    TaxConfig,
    TaxLineInput,
    calculate_basket_tax,
    calculate_return_basket_tax,
)
from app.modules.synchronisation.models import IdempotencyRecord, SyncConflict
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession


def _hash_request(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str)
    return sha256_hex(canonical)


async def create_sale(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    payload: dict[str, Any],
    idempotency_key: str,
    actor_user_id: uuid.UUID | None = None,
    enforce_subscription: bool = True,
) -> tuple[dict[str, Any], bool]:
    """
    Create an immutable completed sale with:
    - Idempotency key deduplication & UUIDv7 collision check
    - Independent backend tax verification (preserving terminal totals and logging TOTAL_MISMATCH)
    - Authoritative stock_movements deductions (allowing negative stock with alerts)
    - Cash/MoMo payment persistence & goods release gate
    - GRA E-VAT fiscal submission (mock/sandbox/production)
    Returns (sale_response_dict, already_existed).
    """
    if enforce_subscription:
        await assert_subscription_allows_write(session, tenant_id)

    req_hash = _hash_request(payload)
    existing_idem = (
        await session.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.tenant_id == tenant_id,
                IdempotencyRecord.scope == "POST_SALE",
                IdempotencyRecord.idempotency_key == idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing_idem is not None:
        if existing_idem.request_hash != req_hash:
            raise ConflictError(
                "ID_COLLISION_OR_TENANT_MISMATCH",
                "Idempotency-Key reused with a different sale payload.",
            )
        return dict(existing_idem.response_body), True

    sale_id = uuid.UUID(str(payload["sale_id"])) if payload.get("sale_id") else uuid7()

    # Check global sale_id collision across tenants (ADR-002)
    existing_owner = (
        await session.execute(
            text("SELECT resolve_sale_tenant(:sid)"),
            {"sid": str(sale_id)},
        )
    ).scalar_one_or_none()
    if existing_owner is not None:
        raise ConflictError(
            "ID_COLLISION_OR_TENANT_MISMATCH",
            "Sale ID already exists under a different idempotency key or tenant.",
        )

    terminal_id = uuid.UUID(str(payload["terminal_id"]))
    terminal = (
        await session.execute(
            select(Terminal).where(Terminal.id == terminal_id, Terminal.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not terminal:
        raise NotFoundError("TERMINAL_NOT_FOUND", "Terminal not found in tenant.")
    branch = (
        await session.execute(
            select(Branch).where(Branch.id == terminal.branch_id, Branch.tenant_id == tenant_id)
        )
    ).scalar_one()

    branch_id = uuid.UUID(str(payload.get("branch_id") or terminal.branch_id))
    register_id = uuid.UUID(str(payload.get("register_id") or terminal.register_id))
    if branch_id != terminal.branch_id or register_id != terminal.register_id:
        raise ConflictError(
            "TERMINAL_BRANCH_MISMATCH",
            "Sale branch_id/register_id does not match authenticated terminal.",
        )

    shift_id = uuid.UUID(str(payload["shift_id"]))
    cashier_id = uuid.UUID(str(payload["cashier_id"]))
    completed_at = (
        ensure_utc(datetime.fromisoformat(str(payload["completed_at_utc"]).replace("Z", "+00:00")))
        if payload.get("completed_at_utc")
        else utc_now()
    )

    if payload.get("receipt_number") and payload.get("terminal_seq") is not None:
        receipt_number = str(payload["receipt_number"]).strip().upper()
        if not RECEIPT_NUMBER_RE.match(receipt_number):
            raise AppError(
                "INVALID_RECEIPT_NUMBER",
                "receipt_number must match <BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>.",
                status_code=422,
            )
        terminal_seq = int(payload["terminal_seq"])
        prev_hash = str(payload.get("prev_hash") or ("0" * 64))
        row_hash = str(payload.get("row_hash") or "")
    else:
        receipt_number, terminal_seq, prev_hash = await allocate_next_terminal_receipt(
            session,
            tenant_id=tenant_id,
            terminal_id=terminal.id,
            branch_code=branch.code,
            terminal_code=terminal.code,
            completed_at_utc=completed_at,
        )
        row_hash = ""

    # Load effective tax configuration
    tax_cfg_id: uuid.UUID | None = (
        uuid.UUID(str(payload["tax_configuration_id"]))
        if payload.get("tax_configuration_id")
        else None
    )
    tax_row: TaxConfiguration | None = None
    if tax_cfg_id is not None:
        tax_row = (
            await session.execute(select(TaxConfiguration).where(TaxConfiguration.id == tax_cfg_id))
        ).scalar_one_or_none()
    if tax_row is None:
        tax_row = (
            await session.execute(
                select(TaxConfiguration)
                .where(
                    TaxConfiguration.is_active.is_(True),
                    (TaxConfiguration.tenant_id.is_(None))
                    | (TaxConfiguration.tenant_id == tenant_id),
                )
                .order_by(TaxConfiguration.effective_from_utc.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    if tax_row is None:
        raise NotFoundError("TAX_CONFIG_NOT_FOUND", "No active tax configuration found.")

    tax_config = TaxConfig(
        code=tax_row.code,
        nhil_bps=tax_row.nhil_rate_bps,
        getfund_bps=tax_row.getfund_rate_bps,
        vat_bps=tax_row.vat_rate_bps,
        effective_from_utc=tax_row.effective_from_utc,
        effective_to_utc=tax_row.effective_to_utc,
    )
    prices_include_tax = bool(payload.get("prices_include_tax", True))
    order_discount_minor = int(payload.get("order_discount_minor", 0))

    raw_items: list[dict[str, Any]] = list(payload.get("items", []))
    if not raw_items:
        raise AppError("EMPTY_SALE_ITEMS", "Sale must contain at least one item.", status_code=422)

    variant_ids = [uuid.UUID(str(it["variant_id"])) for it in raw_items]
    variant_rows = (
        await session.execute(
            select(ProductVariant, Product)
            .join(Product, Product.id == ProductVariant.product_id)
            .where(
                ProductVariant.tenant_id == tenant_id,
                ProductVariant.id.in_(variant_ids),
            )
        )
    ).all()
    variant_map: dict[uuid.UUID, tuple[ProductVariant, Product]] = {
        v.id: (v, p) for v, p in variant_rows
    }
    if len(variant_map) != len(set(variant_ids)):
        raise NotFoundError(
            "VARIANT_NOT_FOUND", "One or more product variants do not exist in tenant."
        )

    tax_inputs: list[TaxLineInput] = []
    for it in raw_items:
        vid = uuid.UUID(str(it["variant_id"]))
        _, prod = variant_map[vid]
        t_class: TaxClass = str(it.get("tax_class") or prod.tax_class)  # type: ignore[assignment]
        tax_inputs.append(
            TaxLineInput(
                unit_price_minor=int(it["unit_price_minor"]),
                quantity=int(it["quantity"]),
                discount_minor=int(it.get("line_discount_minor", it.get("discount_minor", 0))),
                tax_class=t_class,
            )
        )

    computed = calculate_basket_tax(
        tax_inputs,
        prices_include_tax,
        order_discount_minor=order_discount_minor,
        tax_config=tax_config,
    )

    # Check if caller provided explicit totals (e.g. offline terminal sync); preserve if mismatched
    has_client_totals = all(
        k in payload
        for k in (
            "subtotal_minor",
            "net_minor",
            "nhil_minor",
            "getfund_minor",
            "vat_minor",
            "total_minor",
        )
    )
    if has_client_totals:
        sale_subtotal_minor = int(payload["subtotal_minor"])
        sale_discount_minor = int(payload.get("discount_minor", computed.discount_minor))
        sale_net_minor = int(payload["net_minor"])
        sale_nhil_minor = int(payload["nhil_minor"])
        sale_getfund_minor = int(payload["getfund_minor"])
        sale_vat_minor = int(payload["vat_minor"])
        sale_total_minor = int(payload["total_minor"])
    else:
        sale_subtotal_minor = computed.subtotal_minor
        sale_discount_minor = computed.discount_minor
        sale_net_minor = computed.net_minor
        sale_nhil_minor = computed.nhil_minor
        sale_getfund_minor = computed.getfund_minor
        sale_vat_minor = computed.vat_minor
        sale_total_minor = computed.total_minor

    if not row_hash:
        row_hash = compute_sale_row_hash(
            prev_hash=prev_hash,
            sale_id=sale_id,
            receipt_number=receipt_number,
            terminal_seq=terminal_seq,
            total_minor=sale_total_minor,
            completed_at_utc=completed_at,
        )

    # Check for calculation mismatch (ADR-004 §3: preserve historical totals, record TOTAL_MISMATCH)
    conflicts_out: list[dict[str, Any]] = []
    if has_client_totals and (
        sale_total_minor != computed.total_minor
        or sale_vat_minor != computed.vat_minor
        or sale_nhil_minor != computed.nhil_minor
        or sale_getfund_minor != computed.getfund_minor
    ):
        detail = {
            "terminal_total_minor": sale_total_minor,
            "backend_total_minor": computed.total_minor,
            "terminal_vat_minor": sale_vat_minor,
            "backend_vat_minor": computed.vat_minor,
        }
        session.add(
            SyncConflict(
                tenant_id=tenant_id,
                terminal_id=terminal.id,
                conflict_type="TOTAL_MISMATCH",
                entity_type="sale",
                entity_id=sale_id,
                detail_json=detail,
                status="OPEN",
            )
        )
        conflicts_out.append({"type": "TOTAL_MISMATCH", "detail": json.dumps(detail)})

    sale = Sale(
        id=sale_id,
        tenant_id=tenant_id,
        branch_id=branch_id,
        register_id=register_id,
        terminal_id=terminal.id,
        shift_id=shift_id,
        cashier_id=cashier_id,
        customer_id=uuid.UUID(str(payload["customer_id"])) if payload.get("customer_id") else None,
        receipt_number=receipt_number,
        terminal_seq=terminal_seq,
        prev_hash=prev_hash,
        row_hash=row_hash,
        status="COMPLETED",
        currency=str(payload.get("currency") or "GHS"),
        tax_configuration_id=tax_row.id,
        prices_include_tax=prices_include_tax,
        subtotal_amount=minor_to_decimal(sale_subtotal_minor),
        discount_amount=minor_to_decimal(sale_discount_minor),
        order_discount_amount=minor_to_decimal(order_discount_minor),
        net_amount=minor_to_decimal(sale_net_minor),
        nhil_amount=minor_to_decimal(sale_nhil_minor),
        getfund_amount=minor_to_decimal(sale_getfund_minor),
        vat_amount=minor_to_decimal(sale_vat_minor),
        total_amount=minor_to_decimal(sale_total_minor),
        oversell_warning=bool(payload.get("oversell_warning", False)),
        buyer_name=payload.get("buyer_name"),
        buyer_tin=payload.get("buyer_tin"),
        completed_at_utc=completed_at,
    )
    session.add(sale)
    await session.flush()

    oversell_detected = False
    for idx, it in enumerate(raw_items):
        vid = uuid.UUID(str(it["variant_id"]))
        var, prod = variant_map[vid]
        line_res = computed.lines[idx]
        line_id = uuid.UUID(str(it["sale_item_id"])) if it.get("sale_item_id") else uuid7()

        use_client_line = "line_total_minor" in it and "net_minor" in it
        l_sub = (
            int(it["subtotal_minor"])
            if use_client_line and "subtotal_minor" in it
            else line_res.subtotal_minor
        )
        l_disc = int(it.get("line_discount_minor", it.get("discount_minor", 0)))
        l_app_disc = int(
            it.get("apportioned_order_discount_minor", line_res.apportioned_order_discount_minor)
        )
        l_net = int(it["net_minor"]) if use_client_line else line_res.net_minor
        l_nhil = int(it["nhil_minor"]) if use_client_line else line_res.nhil_minor
        l_getfund = int(it["getfund_minor"]) if use_client_line else line_res.getfund_minor
        l_vat = int(it["vat_minor"]) if use_client_line else line_res.vat_minor
        l_total = int(it["line_total_minor"]) if use_client_line else line_res.line_total_minor

        sale_item = SaleItem(
            id=line_id,
            tenant_id=tenant_id,
            sale_id=sale.id,
            line_index=int(it.get("line_index", idx)),
            product_id=prod.id,
            variant_id=var.id,
            sku_snapshot=str(it.get("sku_snapshot") or var.sku),
            name_snapshot=str(it.get("name_snapshot") or prod.name),
            tax_class=str(it.get("tax_class") or prod.tax_class),
            quantity=Decimal(str(it["quantity"])),
            unit_price=minor_to_decimal(int(it["unit_price_minor"])),
            subtotal_amount=minor_to_decimal(l_sub),
            line_discount_amount=minor_to_decimal(l_disc),
            apportioned_order_discount=minor_to_decimal(l_app_disc),
            net_amount=minor_to_decimal(l_net),
            nhil_amount=minor_to_decimal(l_nhil),
            getfund_amount=minor_to_decimal(l_getfund),
            vat_amount=minor_to_decimal(l_vat),
            line_total_amount=minor_to_decimal(l_total),
        )
        session.add(sale_item)

        if l_disc > 0:
            session.add(
                SaleDiscount(
                    tenant_id=tenant_id,
                    sale_id=sale.id,
                    scope="LINE",
                    sale_item_id=line_id,
                    amount=minor_to_decimal(l_disc),
                    reason=it.get("discount_reason"),
                )
            )

        for t_code, t_bps, t_amt in (
            ("NHIL", tax_config.nhil_bps, l_nhil),
            ("GETFUND", tax_config.getfund_bps, l_getfund),
            ("VAT", tax_config.vat_bps, l_vat),
        ):
            if t_amt > 0:
                session.add(
                    SaleTax(
                        tenant_id=tenant_id,
                        sale_id=sale.id,
                        sale_item_id=line_id,
                        tax_code=t_code,
                        rate_bps=t_bps,
                        taxable_base=minor_to_decimal(l_net),
                        tax_amount=minor_to_decimal(t_amt),
                    )
                )

        if prod.track_inventory:
            _, bal, alert = await apply_stock_movement(
                session,
                tenant_id=tenant_id,
                branch_id=branch_id,
                variant_id=var.id,
                movement_type="SALE_DEDUCTION",
                quantity_delta=-Decimal(str(it["quantity"])),
                reference_type="sale",
                reference_id=sale.id,
                reason=f"Sale {receipt_number}",
                actor_id=cashier_id,
                terminal_id=terminal.id,
                occurred_at_utc=completed_at,
                triggering_sale_id=sale.id,
            )
            if bal.negative_flag:
                oversell_detected = True
            if alert is not None:
                conflicts_out.append(
                    {
                        "type": "OVERSELL",
                        "detail": f"Variant {var.sku} negative stock ({bal.quantity_on_hand})",
                    }
                )

    if order_discount_minor > 0:
        session.add(
            SaleDiscount(
                tenant_id=tenant_id,
                sale_id=sale.id,
                scope="ORDER",
                sale_item_id=None,
                amount=minor_to_decimal(order_discount_minor),
                reason=payload.get("order_discount_reason"),
            )
        )

    if oversell_detected:
        sale.oversell_warning = True

    # Process payments
    raw_payments: list[dict[str, Any]] = list(payload.get("payments", []))
    goods_released_allowed = True
    payment_summaries: list[dict[str, Any]] = []
    for p in raw_payments:
        pay_id = uuid.UUID(str(p["payment_id"])) if p.get("payment_id") else uuid7()
        method = str(p["method"]).upper()
        p_status = str(p.get("status") or ("confirmed" if method == "CASH" else "pending")).lower()
        p_amt = minor_to_decimal(int(p["amount_minor"]))
        raw_recv = p.get("received_minor")
        p_recv = minor_to_decimal(int(p["amount_minor"] if raw_recv is None else raw_recv))
        raw_chg = p.get("change_minor")
        p_chg = minor_to_decimal(int(0 if raw_chg is None else raw_chg))
        p_idem = str(p.get("idempotency_key") or f"{idempotency_key}:{pay_id}")
        override_flag = bool(p.get("goods_released_override", False))

        phone_masked = p.get("phone_masked")
        if not phone_masked and p.get("customer_phone"):
            phone_masked = mask_phone(str(p["customer_phone"]))

        payment = Payment(
            id=pay_id,
            tenant_id=tenant_id,
            sale_id=sale.id,
            method=method,
            provider=p.get("provider"),
            provider_ref=p.get("provider_ref"),
            status=p_status,
            amount=p_amt,
            received_amount=p_recv,
            change_amount=p_chg,
            phone_masked=phone_masked,
            goods_released_override=override_flag,
            override_by=uuid.UUID(str(p["override_by"])) if p.get("override_by") else None,
            override_reason=p.get("override_reason"),
            idempotency_key=p_idem,
            initiated_at_utc=completed_at,
            confirmed_at_utc=completed_at if p_status == "confirmed" else None,
        )
        session.add(payment)
        await session.flush()

        session.add(
            PaymentAllocation(
                tenant_id=tenant_id,
                payment_id=payment.id,
                sale_id=sale.id,
                amount=p_amt,
            )
        )
        session.add(
            PaymentEvent(
                tenant_id=tenant_id,
                payment_id=payment.id,
                from_status=None,
                to_status=p_status,
                source="sale_create",
                provider_ref=payment.provider_ref,
                payload_json={"method": method, "amount_minor": int(p["amount_minor"])},
            )
        )
        if not payment_allows_goods_release(payment):
            goods_released_allowed = False
        payment_summaries.append(
            {
                "payment_id": str(payment.id),
                "method": payment.method,
                "status": payment.status,
                "amount_minor": decimal_to_minor(payment.amount),
                "goods_released_override": payment.goods_released_override,
                "goods_released_allowed": payment_allows_goods_release(payment),
            }
        )

    # Fiscalisation (GRA E-VAT adapter)
    fiscal_sub = await submit_fiscal_document(
        session,
        tenant_id=tenant_id,
        document_type="INVOICE",
        submission_ref=f"GRA-INV-{sale.id}",
        payload={
            "receipt_number": sale.receipt_number,
            "total_minor": sale_total_minor,
            "vat_minor": sale_vat_minor,
            "nhil_minor": sale_nhil_minor,
            "getfund_minor": sale_getfund_minor,
        },
        sale_id=sale.id,
    )

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=branch_id,
        terminal_id=terminal.id,
        actor_user_id=actor_user_id or cashier_id,
        action="SALE_COMPLETED",
        entity_type="sale",
        entity_id=sale.id,
        metadata={
            "receipt_number": sale.receipt_number,
            "total_minor": sale_total_minor,
            "oversell_warning": sale.oversell_warning,
            "goods_released_allowed": goods_released_allowed,
        },
    )

    response_body: dict[str, Any] = {
        "sale_id": str(sale.id),
        "receipt_number": sale.receipt_number,
        "terminal_seq": sale.terminal_seq,
        "row_hash": sale.row_hash,
        "status": sale.status,
        "subtotal_minor": sale_subtotal_minor,
        "discount_minor": sale_discount_minor,
        "net_minor": sale_net_minor,
        "nhil_minor": sale_nhil_minor,
        "getfund_minor": sale_getfund_minor,
        "vat_minor": sale_vat_minor,
        "total_minor": sale_total_minor,
        "oversell_warning": sale.oversell_warning,
        "goods_released_allowed": goods_released_allowed,
        "fiscal_status": fiscal_sub.status,
        "fiscal_sdc_id": fiscal_sub.sdc_id,
        "fiscal_qr": fiscal_sub.qr_payload,
        "is_simulation": fiscal_sub.is_simulation,
        "payments": payment_summaries,
        "conflicts": conflicts_out,
        "completed_at_utc": to_utc_iso(sale.completed_at_utc),
    }

    session.add(
        IdempotencyRecord(
            tenant_id=tenant_id,
            scope="POST_SALE",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_status=201,
            response_body=response_body,
            expires_at=utc_now() + timedelta(days=30),
        )
    )
    await session.flush()
    return response_body, False


async def check_goods_release(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    sale_id: uuid.UUID,
) -> dict[str, object]:
    sale = (
        await session.execute(select(Sale).where(Sale.id == sale_id, Sale.tenant_id == tenant_id))
    ).scalar_one_or_none()
    if not sale:
        raise NotFoundError("SALE_NOT_FOUND", "Sale not found.")
    payments = (
        (
            await session.execute(
                select(Payment).where(Payment.tenant_id == tenant_id, Payment.sale_id == sale.id)
            )
        )
        .scalars()
        .all()
    )
    blocking = [p for p in payments if not payment_allows_goods_release(p)]
    if not payments or blocking:
        raise ForbiddenError(
            "MOMO_NOT_CONFIRMED",
            (
                "Mobile Money tender is not confirmed. "
                "Goods cannot be released without confirmation or supervisor override."
            ),
            details={"blocking_payment_ids": [str(b.id) for b in blocking]},
        )
    return {
        "sale_id": str(sale.id),
        "goods_released_allowed": True,
        "receipt_number": sale.receipt_number,
    }


async def void_sale(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    sale_id: uuid.UUID,
    reason: str,
    actor_user_id: uuid.UUID,
    approved_by: uuid.UUID,
) -> Void:
    await assert_subscription_allows_write(session, tenant_id)
    sale = (
        await session.execute(
            select(Sale).where(Sale.id == sale_id, Sale.tenant_id == tenant_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not sale:
        raise NotFoundError("SALE_NOT_FOUND", "Sale not found.")
    if sale.status == "VOIDED":
        raise ConflictError("SALE_ALREADY_VOIDED", "Sale has already been voided.")
    if sale.status in ("PARTIALLY_RETURNED", "RETURNED"):
        raise ConflictError("SALE_HAS_RETURNS", "Cannot void a sale that already has returns.")

    void_row = Void(
        tenant_id=tenant_id,
        sale_id=sale.id,
        reason=reason.strip(),
        actor_id=actor_user_id,
        approved_by=approved_by,
    )
    session.add(void_row)
    # Mark status VOIDED while preserving all historical financial totals untouched
    sale.status = "VOIDED"
    await session.flush()

    items = (
        (
            await session.execute(
                select(SaleItem).where(SaleItem.tenant_id == tenant_id, SaleItem.sale_id == sale.id)
            )
        )
        .scalars()
        .all()
    )
    for it in items:
        prod = (
            await session.execute(select(Product).where(Product.id == it.product_id))
        ).scalar_one()
        if prod.track_inventory:
            await apply_stock_movement(
                session,
                tenant_id=tenant_id,
                branch_id=sale.branch_id,
                variant_id=it.variant_id,
                movement_type="VOID_REVERSAL",
                quantity_delta=Decimal(it.quantity),
                reference_type="void",
                reference_id=void_row.id,
                reason=f"Void sale {sale.receipt_number}: {reason}",
                actor_id=actor_user_id,
                terminal_id=sale.terminal_id,
            )

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=sale.branch_id,
        terminal_id=sale.terminal_id,
        actor_user_id=actor_user_id,
        action="SALE_VOIDED",
        entity_type="sale",
        entity_id=sale.id,
        metadata={
            "void_id": str(void_row.id),
            "receipt_number": sale.receipt_number,
            "reason": void_row.reason,
            "approved_by": str(approved_by),
        },
    )
    await session.flush()
    return void_row


async def create_return(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    sale_id: uuid.UUID,
    items: list[dict[str, Any]],
    reason: str,
    actor_user_id: uuid.UUID,
    approved_by: uuid.UUID | None = None,
    refund_method: str = "CASH",
    return_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    await assert_subscription_allows_write(session, tenant_id)
    if return_id is not None:
        existing_ret = (
            await session.execute(
                select(Return).where(Return.id == return_id, Return.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()
        if existing_ret is not None:
            return {
                "return_id": str(existing_ret.id),
                "credit_note_number": existing_ret.credit_note_number,
                "total_refund_minor": decimal_to_minor(existing_ret.total_refund_amount),
                "already_existed": True,
            }

    sale = (
        await session.execute(
            select(Sale).where(Sale.id == sale_id, Sale.tenant_id == tenant_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not sale:
        raise NotFoundError("SALE_NOT_FOUND", "Sale not found.")
    if sale.status == "VOIDED":
        raise ConflictError("SALE_VOIDED", "Cannot return a voided sale.")

    sale_items = (
        (
            await session.execute(
                select(SaleItem).where(SaleItem.tenant_id == tenant_id, SaleItem.sale_id == sale.id)
            )
        )
        .scalars()
        .all()
    )
    sale_item_map = {si.id: si for si in sale_items}

    prior_returned_rows = (
        await session.execute(
            select(
                ReturnItem.sale_item_id,
                func.coalesce(func.sum(ReturnItem.quantity), Decimal("0.000")),
            )
            .join(Return, Return.id == ReturnItem.return_id)
            .where(Return.tenant_id == tenant_id, Return.sale_id == sale.id)
            .group_by(ReturnItem.sale_item_id)
        )
    ).all()
    already_returned_map = {row[0]: int(Decimal(row[1])) for row in prior_returned_rows}

    tax_row = (
        await session.execute(
            select(TaxConfiguration).where(TaxConfiguration.id == sale.tax_configuration_id)
        )
    ).scalar_one_or_none()
    tax_cfg = (
        TaxConfig(
            code=tax_row.code,
            nhil_bps=tax_row.nhil_rate_bps,
            getfund_bps=tax_row.getfund_rate_bps,
            vat_bps=tax_row.vat_rate_bps,
        )
        if tax_row
        else GH_ACT_1151_DEFAULT_CONFIG
    )

    ret_inputs: list[ReturnLineInput] = []
    parsed_items: list[tuple[SaleItem, int, bool]] = []
    for req_it in items:
        si_id = uuid.UUID(str(req_it["sale_item_id"]))
        si = sale_item_map.get(si_id)
        if not si:
            raise NotFoundError("SALE_ITEM_NOT_FOUND", f"Sale item {si_id} not found on sale.")
        ret_qty = int(req_it["quantity"])
        orig_qty = int(Decimal(si.quantity))
        prior_qty = already_returned_map.get(si_id, 0)
        if ret_qty <= 0 or ret_qty + prior_qty > orig_qty:
            raise ConflictError(
                "RETURN_QTY_EXCEEDED",
                (
                    f"Return quantity {ret_qty} exceeds remaining "
                    f"returnable quantity ({orig_qty - prior_qty})."
                ),
            )
        orig_discount_minor = decimal_to_minor(si.line_discount_amount) + decimal_to_minor(
            si.apportioned_order_discount
        )
        t_class: TaxClass = si.tax_class  # type: ignore[assignment]
        ret_inputs.append(
            ReturnLineInput(
                unit_price_minor=decimal_to_minor(si.unit_price),
                original_quantity=orig_qty,
                return_quantity=ret_qty,
                original_discount_minor=orig_discount_minor,
                tax_class=t_class,
            )
        )
        parsed_items.append((si, ret_qty, bool(req_it.get("restock", True))))

    basket_res = calculate_return_basket_tax(ret_inputs, sale.prices_include_tax, tax_cfg)

    branch = (await session.execute(select(Branch).where(Branch.id == sale.branch_id))).scalar_one()
    terminal = (
        await session.execute(select(Terminal).where(Terminal.id == sale.terminal_id))
    ).scalar_one()
    now = utc_now()
    cn_number = await allocate_next_credit_note_number(
        session,
        tenant_id=tenant_id,
        terminal_id=terminal.id,
        branch_code=branch.code,
        terminal_code=terminal.code,
        created_at_utc=now,
    )

    ret_kwargs: dict[str, object] = {}
    if return_id is not None:
        ret_kwargs["id"] = return_id
    ret = Return(
        **ret_kwargs,
        tenant_id=tenant_id,
        sale_id=sale.id,
        branch_id=sale.branch_id,
        terminal_id=sale.terminal_id,
        credit_note_number=cn_number,
        reason=reason.strip(),
        actor_id=actor_user_id,
        approved_by=approved_by,
        total_refund_amount=minor_to_decimal(basket_res.total_minor),
        created_at=now,
    )
    session.add(ret)
    await session.flush()

    for idx, (si, ret_qty, restock) in enumerate(parsed_items):
        line_res = basket_res.lines[idx]
        session.add(
            ReturnItem(
                tenant_id=tenant_id,
                return_id=ret.id,
                sale_item_id=si.id,
                quantity=Decimal(ret_qty),
                net_amount=minor_to_decimal(line_res.net_minor),
                nhil_amount=minor_to_decimal(line_res.nhil_minor),
                getfund_amount=minor_to_decimal(line_res.getfund_minor),
                vat_amount=minor_to_decimal(line_res.vat_minor),
                total_amount=minor_to_decimal(line_res.line_total_minor),
                restock=restock,
            )
        )
        already_returned_map[si.id] = already_returned_map.get(si.id, 0) + ret_qty
        if restock:
            prod = (
                await session.execute(select(Product).where(Product.id == si.product_id))
            ).scalar_one()
            if prod.track_inventory:
                await apply_stock_movement(
                    session,
                    tenant_id=tenant_id,
                    branch_id=sale.branch_id,
                    variant_id=si.variant_id,
                    movement_type="RETURN_RESTOCK",
                    quantity_delta=Decimal(ret_qty),
                    reference_type="return",
                    reference_id=ret.id,
                    reason=f"Return {cn_number} for {sale.receipt_number}",
                    actor_id=actor_user_id,
                    terminal_id=sale.terminal_id,
                )

    all_fully_returned = all(
        already_returned_map.get(si.id, 0) >= int(Decimal(si.quantity)) for si in sale_items
    )
    sale.status = "RETURNED" if all_fully_returned else "PARTIALLY_RETURNED"

    session.add(
        Refund(
            tenant_id=tenant_id,
            return_id=ret.id,
            method=refund_method.upper(),
            amount=minor_to_decimal(basket_res.total_minor),
            status="completed",
        )
    )

    fiscal_sub = await submit_fiscal_document(
        session,
        tenant_id=tenant_id,
        document_type="CREDIT_NOTE",
        submission_ref=f"GRA-CN-{ret.id}",
        payload={
            "credit_note_number": cn_number,
            "original_receipt_number": sale.receipt_number,
            "total_refund_minor": basket_res.total_minor,
        },
        sale_id=sale.id,
        return_id=ret.id,
    )

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=sale.branch_id,
        terminal_id=sale.terminal_id,
        actor_user_id=actor_user_id,
        action="SALE_RETURN_CREATED",
        entity_type="return",
        entity_id=ret.id,
        metadata={
            "sale_id": str(sale.id),
            "credit_note_number": cn_number,
            "total_refund_minor": basket_res.total_minor,
            "sale_status": sale.status,
        },
    )
    await session.flush()

    return {
        "return_id": str(ret.id),
        "sale_id": str(sale.id),
        "credit_note_number": cn_number,
        "sale_status": sale.status,
        "total_refund_minor": basket_res.total_minor,
        "net_minor": basket_res.net_minor,
        "nhil_minor": basket_res.nhil_minor,
        "getfund_minor": basket_res.getfund_minor,
        "vat_minor": basket_res.vat_minor,
        "fiscal_status": fiscal_sub.status,
        "fiscal_sdc_id": fiscal_sub.sdc_id,
        "is_simulation": fiscal_sub.is_simulation,
    }
