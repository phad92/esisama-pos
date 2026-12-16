import uuid
from decimal import Decimal
from typing import Literal

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.time import to_utc_iso
from app.modules.access.dependencies import (
    ActorContext,
    AuthPrincipal,
    assert_subscription_allows_write,
    get_actor_context,
    require_permissions,
)
from app.modules.branches.models import Branch
from app.modules.catalogue.models import Product, ProductVariant
from app.modules.identity.models import User
from app.modules.inventory.models import (
    InventoryReconciliationAlert,
    StockBalance,
    StockMovement,
)
from app.modules.inventory.service import (
    record_manual_stock_adjustment,
    resolve_inventory_alert,
)
from app.modules.sales.models import Sale
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/inventory", tags=["Inventory"])


class CreateStockMovementRequest(BaseModel):
    branch_id: uuid.UUID
    variant_id: uuid.UUID
    movement_type: Literal[
        "RESTOCK",
        "ADJUSTMENT",
        "DAMAGED",
        "EXPIRED",
        "STOCK_COUNT_RECONCILIATION",
    ]
    quantity_delta: Decimal
    reason_code: str = Field(min_length=2, max_length=48)
    notes: str | None = Field(default=None, max_length=500)


class ResolveAlertRequest(BaseModel):
    status: Literal["ACKNOWLEDGED", "RESOLVED"] = "RESOLVED"


@router.get("/balances", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def get_balances(
    request: Request,
    branch_id: uuid.UUID | None = Query(default=None),
    negative_only: bool = Query(default=False),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    stmt = (
        select(
            StockBalance,
            Branch.code,
            ProductVariant.sku,
            ProductVariant.name,
            Product.name,
        )
        .join(Branch, Branch.id == StockBalance.branch_id)
        .join(ProductVariant, ProductVariant.id == StockBalance.variant_id)
        .join(Product, Product.id == ProductVariant.product_id)
        .where(StockBalance.tenant_id == actor.tenant_id)
    )
    if branch_id:
        stmt = stmt.where(StockBalance.branch_id == branch_id)
    if negative_only:
        stmt = stmt.where(StockBalance.negative_flag.is_(True))
    rows = (await session.execute(stmt)).all()
    return success_response(
        [
            {
                "branch_id": str(b.branch_id),
                "branch_code": branch_code,
                "variant_id": str(b.variant_id),
                "sku": sku,
                "product_name": product_name,
                "variant_name": variant_name,
                "quantity_on_hand": str(b.quantity_on_hand),
                "negative_flag": b.negative_flag,
                "version": b.version,
                "last_movement_at_utc": to_utc_iso(b.last_movement_at_utc),
            }
            for b, branch_code, sku, variant_name, product_name in rows
        ],
        request,
    )


@router.get("/movements", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def get_movements(
    request: Request,
    branch_id: uuid.UUID | None = Query(default=None),
    variant_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    principal: AuthPrincipal = Depends(require_permissions("inventory:view")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    stmt = (
        select(
            StockMovement,
            Branch.code,
            ProductVariant.sku,
            Product.name,
            User.full_name,
        )
        .join(Branch, Branch.id == StockMovement.branch_id)
        .join(ProductVariant, ProductVariant.id == StockMovement.variant_id)
        .join(Product, Product.id == ProductVariant.product_id)
        .outerjoin(User, User.id == StockMovement.actor_id)
        .where(StockMovement.tenant_id == principal.tenant_id)
        .order_by(StockMovement.occurred_at_utc.desc(), StockMovement.id.desc())
        .limit(limit)
    )
    if branch_id:
        stmt = stmt.where(StockMovement.branch_id == branch_id)
    if variant_id:
        stmt = stmt.where(StockMovement.variant_id == variant_id)
    rows = (await session.execute(stmt)).all()
    return success_response(
        [
            {
                "id": str(m.id),
                "branch_id": str(m.branch_id),
                "branch_code": branch_code,
                "variant_id": str(m.variant_id),
                "sku": sku,
                "product_name": product_name,
                "movement_type": m.movement_type,
                "quantity_delta": str(m.quantity_delta),
                "reference_type": m.reference_type,
                "reference_id": str(m.reference_id),
                "oversell_flag": m.oversell_flag,
                "reason": m.reason,
                "actor_id": str(m.actor_id),
                "actor_name": actor_name,
                "occurred_at_utc": to_utc_iso(m.occurred_at_utc),
            }
            for m, branch_code, sku, product_name, actor_name in rows
        ],
        request,
    )


@router.post("/movements", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_stock_movement(
    request: Request,
    body: CreateStockMovementRequest,
    principal: AuthPrincipal = Depends(require_permissions("inventory:adjust")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    await assert_subscription_allows_write(session, principal.tenant_id)
    adj, mv, bal = await record_manual_stock_adjustment(
        session,
        tenant_id=principal.tenant_id,
        branch_id=body.branch_id,
        variant_id=body.variant_id,
        movement_type=body.movement_type,
        quantity_delta=body.quantity_delta,
        reason_code=body.reason_code,
        notes=body.notes,
        actor_id=principal.user_id,
    )
    return success_response(
        {
            "adjustment_id": str(adj.id),
            "movement_id": str(mv.id),
            "quantity_on_hand": str(bal.quantity_on_hand),
            "negative_flag": bal.negative_flag,
        },
        request,
    )


@router.get("/alerts", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def get_inventory_alerts(
    request: Request,
    status: str | None = Query(default=None),
    principal: AuthPrincipal = Depends(require_permissions("inventory:view")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    stmt = (
        select(
            InventoryReconciliationAlert,
            Branch.code,
            ProductVariant.sku,
            Product.name,
            Sale.receipt_number,
        )
        .join(Branch, Branch.id == InventoryReconciliationAlert.branch_id)
        .join(ProductVariant, ProductVariant.id == InventoryReconciliationAlert.variant_id)
        .join(Product, Product.id == ProductVariant.product_id)
        .outerjoin(Sale, Sale.id == InventoryReconciliationAlert.triggering_sale_id)
        .where(InventoryReconciliationAlert.tenant_id == principal.tenant_id)
        .order_by(InventoryReconciliationAlert.created_at.desc())
    )
    if status:
        stmt = stmt.where(InventoryReconciliationAlert.status == status)
    rows = (await session.execute(stmt)).all()
    return success_response(
        [
            {
                "id": str(a.id),
                "branch_id": str(a.branch_id),
                "branch_code": branch_code,
                "variant_id": str(a.variant_id),
                "sku": sku,
                "product_name": product_name,
                "alert_type": a.alert_type,
                "quantity_on_hand": str(a.quantity_on_hand),
                "status": a.status,
                "triggering_sale_id": (str(a.triggering_sale_id) if a.triggering_sale_id else None),
                "triggering_receipt_number": triggering_receipt_number,
                "created_at_utc": to_utc_iso(a.created_at),
                "resolved_at_utc": to_utc_iso(a.resolved_at) if a.resolved_at else None,
            }
            for a, branch_code, sku, product_name, triggering_receipt_number in rows
        ],
        request,
    )


@router.post(
    "/alerts/{alert_id}/resolve",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_resolve_alert(
    request: Request,
    alert_id: uuid.UUID,
    body: ResolveAlertRequest,
    principal: AuthPrincipal = Depends(require_permissions("inventory:adjust")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    alert = await resolve_inventory_alert(
        session,
        tenant_id=principal.tenant_id,
        alert_id=alert_id,
        actor_user_id=principal.user_id,
        status=body.status,
    )
    return success_response(
        {"id": str(alert.id), "status": alert.status},
        request,
    )
