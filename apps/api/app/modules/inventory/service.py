import uuid
from datetime import datetime
from decimal import Decimal

from app.core.errors import NotFoundError
from app.core.time import utc_now
from app.modules.audit.service import record_audit_event
from app.modules.inventory.models import (
    InventoryReconciliationAlert,
    StockAdjustment,
    StockBalance,
    StockMovement,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def apply_stock_movement(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    movement_type: str,
    quantity_delta: Decimal,
    reference_type: str,
    reference_id: uuid.UUID,
    reason: str,
    actor_id: uuid.UUID,
    terminal_id: uuid.UUID | None = None,
    occurred_at_utc: datetime | None = None,
    triggering_sale_id: uuid.UUID | None = None,
    movement_id: uuid.UUID | None = None,
) -> tuple[StockMovement, StockBalance, InventoryReconciliationAlert | None]:
    """
    Append an immutable stock_movements row and update derived stock_balances projection.
    Negative stock is explicitly permitted (ADR-003) and triggers an OVERSELL reconciliation alert.
    """
    now = occurred_at_utc or utc_now()

    if movement_id is not None:
        existing_mv = (
            await session.execute(
                select(StockMovement).where(
                    StockMovement.id == movement_id,
                    StockMovement.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()
        if existing_mv is not None:
            bal_existing = (
                await session.execute(
                    select(StockBalance).where(
                        StockBalance.tenant_id == tenant_id,
                        StockBalance.branch_id == branch_id,
                        StockBalance.variant_id == variant_id,
                    )
                )
            ).scalar_one()
            return existing_mv, bal_existing, None

    bal = (
        await session.execute(
            select(StockBalance)
            .where(
                StockBalance.tenant_id == tenant_id,
                StockBalance.branch_id == branch_id,
                StockBalance.variant_id == variant_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()

    if bal is None:
        bal = StockBalance(
            tenant_id=tenant_id,
            branch_id=branch_id,
            variant_id=variant_id,
            quantity_on_hand=Decimal("0.000"),
            negative_flag=False,
            version=0,
            last_movement_at_utc=now,
        )
        session.add(bal)
        await session.flush()

    new_qty = Decimal(bal.quantity_on_hand) + Decimal(quantity_delta)
    is_negative = new_qty < Decimal("0.000")

    bal.quantity_on_hand = new_qty
    bal.negative_flag = is_negative
    bal.version += 1
    bal.last_movement_at_utc = now

    mv_kwargs: dict[str, object] = {}
    if movement_id is not None:
        mv_kwargs["id"] = movement_id

    movement = StockMovement(
        **mv_kwargs,
        tenant_id=tenant_id,
        branch_id=branch_id,
        variant_id=variant_id,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        reference_type=reference_type,
        reference_id=reference_id,
        oversell_flag=is_negative and quantity_delta < Decimal("0.000"),
        reason=reason,
        actor_id=actor_id,
        terminal_id=terminal_id,
        occurred_at_utc=now,
    )
    session.add(movement)
    await session.flush()

    alert: InventoryReconciliationAlert | None = None
    if is_negative and quantity_delta < Decimal("0.000"):
        alert = (
            await session.execute(
                select(InventoryReconciliationAlert).where(
                    InventoryReconciliationAlert.tenant_id == tenant_id,
                    InventoryReconciliationAlert.branch_id == branch_id,
                    InventoryReconciliationAlert.variant_id == variant_id,
                    InventoryReconciliationAlert.alert_type == "OVERSELL",
                    InventoryReconciliationAlert.status == "OPEN",
                )
            )
        ).scalar_one_or_none()
        if alert is None:
            alert = InventoryReconciliationAlert(
                tenant_id=tenant_id,
                branch_id=branch_id,
                variant_id=variant_id,
                alert_type="OVERSELL",
                quantity_on_hand=new_qty,
                status="OPEN",
                triggering_sale_id=triggering_sale_id,
            )
            session.add(alert)
        else:
            alert.quantity_on_hand = new_qty
            if triggering_sale_id is not None:
                alert.triggering_sale_id = triggering_sale_id
        await session.flush()

    return movement, bal, alert


async def record_manual_stock_adjustment(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    movement_type: str,
    quantity_delta: Decimal,
    reason_code: str,
    notes: str | None,
    actor_id: uuid.UUID,
) -> tuple[StockAdjustment, StockMovement, StockBalance]:
    adj = StockAdjustment(
        tenant_id=tenant_id,
        branch_id=branch_id,
        reason_code=reason_code,
        notes=notes,
        actor_id=actor_id,
        approved_by=actor_id,
    )
    session.add(adj)
    await session.flush()

    mv, bal, _ = await apply_stock_movement(
        session,
        tenant_id=tenant_id,
        branch_id=branch_id,
        variant_id=variant_id,
        movement_type=movement_type,
        quantity_delta=quantity_delta,
        reference_type="stock_adjustment",
        reference_id=adj.id,
        reason=notes or reason_code,
        actor_id=actor_id,
    )

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=branch_id,
        actor_user_id=actor_id,
        action="STOCK_ADJUSTED",
        entity_type="stock_adjustment",
        entity_id=adj.id,
        metadata={
            "variant_id": str(variant_id),
            "movement_type": movement_type,
            "quantity_delta": str(quantity_delta),
            "new_quantity_on_hand": str(bal.quantity_on_hand),
        },
    )
    return adj, mv, bal


async def resolve_inventory_alert(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    alert_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    status: str = "RESOLVED",
) -> InventoryReconciliationAlert:
    alert = (
        await session.execute(
            select(InventoryReconciliationAlert).where(
                InventoryReconciliationAlert.id == alert_id,
                InventoryReconciliationAlert.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not alert:
        raise NotFoundError(
            "INVENTORY_ALERT_NOT_FOUND", "Inventory reconciliation alert not found."
        )
    alert.status = status
    alert.resolved_by = actor_user_id
    alert.resolved_at = utc_now()
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=alert.branch_id,
        actor_user_id=actor_user_id,
        action="INVENTORY_ALERT_RESOLVED",
        entity_type="inventory_reconciliation_alert",
        entity_id=alert.id,
        metadata={"status": status},
    )
    return alert


async def verify_ledger_sum_matches_balance(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
) -> tuple[Decimal, Decimal]:
    ledger_sum = (
        await session.execute(
            select(func.coalesce(func.sum(StockMovement.quantity_delta), Decimal("0.000"))).where(
                StockMovement.tenant_id == tenant_id,
                StockMovement.branch_id == branch_id,
                StockMovement.variant_id == variant_id,
            )
        )
    ).scalar_one()
    bal = (
        await session.execute(
            select(StockBalance).where(
                StockBalance.tenant_id == tenant_id,
                StockBalance.branch_id == branch_id,
                StockBalance.variant_id == variant_id,
            )
        )
    ).scalar_one_or_none()
    bal_qty = Decimal(bal.quantity_on_hand) if bal else Decimal("0.000")
    return Decimal(ledger_sum), bal_qty
