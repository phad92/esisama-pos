import uuid
from datetime import datetime
from decimal import Decimal

from app.core.errors import ConflictError, NotFoundError
from app.core.time import to_utc_iso, utc_now
from app.modules.access.dependencies import assert_subscription_allows_write
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Terminal
from app.modules.cash_management.models import CashMovement, CashShift
from app.modules.payments.models import Payment
from app.modules.sales.models import Refund, Return, Sale
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def open_shift(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    terminal_id: uuid.UUID,
    cashier_id: uuid.UUID,
    opening_float: Decimal,
    shift_id: uuid.UUID | None = None,
    opened_at_utc: datetime | None = None,
) -> CashShift:
    await assert_subscription_allows_write(session, tenant_id)
    if shift_id is not None:
        existing = (
            await session.execute(
                select(CashShift).where(CashShift.id == shift_id, CashShift.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

    terminal = (
        await session.execute(
            select(Terminal).where(Terminal.id == terminal_id, Terminal.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not terminal:
        raise NotFoundError("TERMINAL_NOT_FOUND", "Terminal not found.")

    open_existing = (
        await session.execute(
            select(CashShift).where(
                CashShift.tenant_id == tenant_id,
                CashShift.terminal_id == terminal_id,
                CashShift.status == "OPEN",
            )
        )
    ).scalar_one_or_none()
    if open_existing:
        raise ConflictError("SHIFT_ALREADY_OPEN", "An open shift already exists on this terminal.")

    kwargs: dict[str, object] = {}
    if shift_id is not None:
        kwargs["id"] = shift_id
    shift = CashShift(
        **kwargs,
        tenant_id=tenant_id,
        branch_id=terminal.branch_id,
        register_id=terminal.register_id,
        terminal_id=terminal.id,
        cashier_id=cashier_id,
        opening_float=opening_float,
        status="OPEN",
        opened_at_utc=opened_at_utc or utc_now(),
    )
    session.add(shift)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=terminal.branch_id,
        terminal_id=terminal.id,
        actor_user_id=cashier_id,
        action="SHIFT_OPENED",
        entity_type="cash_shift",
        entity_id=shift.id,
        metadata={"opening_float": str(opening_float)},
    )
    return shift


async def record_cash_movement(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    shift_id: uuid.UUID,
    movement_type: str,
    amount: Decimal,
    reason: str,
    actor_id: uuid.UUID,
    supervisor_id: uuid.UUID | None = None,
    movement_id: uuid.UUID | None = None,
    occurred_at_utc: datetime | None = None,
) -> CashMovement:
    await assert_subscription_allows_write(session, tenant_id)
    if movement_id is not None:
        existing = (
            await session.execute(
                select(CashMovement).where(
                    CashMovement.id == movement_id, CashMovement.tenant_id == tenant_id
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

    shift = (
        await session.execute(
            select(CashShift)
            .where(CashShift.id == shift_id, CashShift.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not shift:
        raise NotFoundError("SHIFT_NOT_FOUND", "Cash shift not found.")
    if shift.status != "OPEN":
        raise ConflictError("SHIFT_CLOSED", "Cannot record cash movement on a closed shift.")

    kwargs: dict[str, object] = {}
    if movement_id is not None:
        kwargs["id"] = movement_id
    mv = CashMovement(
        **kwargs,
        tenant_id=tenant_id,
        shift_id=shift.id,
        movement_type=movement_type,
        amount=amount,
        reason=reason,
        actor_id=actor_id,
        supervisor_id=supervisor_id,
        occurred_at_utc=occurred_at_utc or utc_now(),
    )
    session.add(mv)
    if movement_type in ("PAID_OUT", "DROP"):
        shift.cash_paid_out = Decimal(shift.cash_paid_out) + Decimal(amount)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=shift.branch_id,
        terminal_id=shift.terminal_id,
        actor_user_id=actor_id,
        action="CASH_MOVEMENT_RECORDED",
        entity_type="cash_movement",
        entity_id=mv.id,
        metadata={"movement_type": movement_type, "amount": str(amount), "reason": reason},
    )
    return mv


async def close_shift(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    shift_id: uuid.UUID,
    closing_cash: Decimal,
    actor_id: uuid.UUID,
    closed_at_utc: datetime | None = None,
) -> CashShift:
    shift = (
        await session.execute(
            select(CashShift)
            .where(CashShift.id == shift_id, CashShift.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not shift:
        raise NotFoundError("SHIFT_NOT_FOUND", "Cash shift not found.")
    if shift.status == "CLOSED":
        return shift

    cash_sales_net = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(Payment.received_amount - Payment.change_amount),
                    Decimal("0.00"),
                )
            )
            .join(Sale, Sale.id == Payment.sale_id)
            .where(
                Sale.tenant_id == tenant_id,
                Sale.shift_id == shift.id,
                Sale.status != "VOIDED",
                Payment.method == "CASH",
                Payment.status == "confirmed",
            )
        )
    ).scalar_one()

    paid_in = (
        await session.execute(
            select(func.coalesce(func.sum(CashMovement.amount), Decimal("0.00"))).where(
                CashMovement.tenant_id == tenant_id,
                CashMovement.shift_id == shift.id,
                CashMovement.movement_type == "PAID_IN",
            )
        )
    ).scalar_one()

    paid_out_and_drop = (
        await session.execute(
            select(func.coalesce(func.sum(CashMovement.amount), Decimal("0.00"))).where(
                CashMovement.tenant_id == tenant_id,
                CashMovement.shift_id == shift.id,
                CashMovement.movement_type.in_(("PAID_OUT", "DROP")),
            )
        )
    ).scalar_one()

    cash_refunds = (
        await session.execute(
            select(func.coalesce(func.sum(Refund.amount), Decimal("0.00")))
            .join(Return, Return.id == Refund.return_id)
            .join(Sale, Sale.id == Return.sale_id)
            .where(
                Sale.tenant_id == tenant_id,
                Sale.shift_id == shift.id,
                Refund.method == "CASH",
            )
        )
    ).scalar_one()

    expected = (
        Decimal(shift.opening_float)
        + Decimal(cash_sales_net)
        + Decimal(paid_in)
        - Decimal(paid_out_and_drop)
        - Decimal(cash_refunds)
    )
    variance = Decimal(closing_cash) - expected

    shift.expected_cash = expected
    shift.closing_cash = closing_cash
    shift.variance = variance
    shift.status = "CLOSED"
    shift.closed_at_utc = closed_at_utc or utc_now()
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=shift.branch_id,
        terminal_id=shift.terminal_id,
        actor_user_id=actor_id,
        action="SHIFT_CLOSED",
        entity_type="cash_shift",
        entity_id=shift.id,
        metadata={
            "expected_cash": str(expected),
            "closing_cash": str(closing_cash),
            "variance": str(variance),
            "closed_at_utc": to_utc_iso(shift.closed_at_utc),
        },
    )
    return shift
