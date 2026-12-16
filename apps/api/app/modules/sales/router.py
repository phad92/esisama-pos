import uuid
from typing import Literal

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.errors import AppError, NotFoundError
from app.core.money import decimal_to_minor
from app.core.time import to_utc_iso
from app.core.uuidv7 import UUIDv7
from app.modules.access.dependencies import (
    ActorContext,
    AuthPrincipal,
    get_actor_context,
    require_permissions,
)
from app.modules.branches.models import Branch, Terminal
from app.modules.fiscalisation.models import FiscalSubmission
from app.modules.identity.models import User
from app.modules.payments.models import Payment
from app.modules.payments.service import payment_allows_goods_release
from app.modules.sales.models import Sale, SaleItem
from app.modules.sales.service import (
    check_goods_release,
    create_return,
    create_sale,
    void_sale,
)
from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/sales", tags=["Sales, Voids & Returns"])


class SaleItemIn(BaseModel):
    sale_item_id: UUIDv7 | None = None
    variant_id: uuid.UUID
    quantity: int = Field(gt=0)
    unit_price_minor: int = Field(ge=0)
    line_discount_minor: int = Field(default=0, ge=0)
    tax_class: Literal["standard", "zero-rate", "exempt"] | None = None


class SalePaymentIn(BaseModel):
    payment_id: UUIDv7 | None = None
    method: Literal["CASH", "MOMO"]
    provider: Literal["simulator", "hubtel", "paystack"] | None = None
    provider_ref: str | None = None
    status: Literal["pending", "confirmed", "failed", "timed_out", "reversed"] | None = None
    amount_minor: int = Field(ge=0)
    received_minor: int | None = Field(default=None, ge=0)
    change_minor: int = Field(default=0, ge=0)
    customer_phone: str | None = None
    goods_released_override: bool = False
    override_reason: str | None = None
    idempotency_key: str | None = None


class CreateSaleRequest(BaseModel):
    sale_id: UUIDv7 | None = None
    branch_id: uuid.UUID | None = None
    register_id: uuid.UUID | None = None
    terminal_id: uuid.UUID
    shift_id: uuid.UUID
    cashier_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    tax_configuration_id: uuid.UUID | None = None
    prices_include_tax: bool = True
    order_discount_minor: int = Field(default=0, ge=0)
    currency: Literal["GHS"] = "GHS"
    buyer_name: str | None = None
    buyer_tin: str | None = None
    items: list[SaleItemIn] = Field(min_length=1)
    payments: list[SalePaymentIn] = Field(default_factory=list)


class VoidSaleRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ReturnItemIn(BaseModel):
    sale_item_id: uuid.UUID
    quantity: int = Field(gt=0)
    restock: bool = True


class CreateReturnRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    refund_method: Literal["CASH", "MOMO"] = "CASH"
    items: list[ReturnItemIn] = Field(min_length=1)


def _serialize_sale_item(i: SaleItem) -> dict[str, object]:
    return {
        "id": str(i.id),
        "variant_id": str(i.variant_id),
        "sku": i.sku_snapshot,
        "name": i.name_snapshot,
        "quantity": int(i.quantity),
        "unit_price_minor": decimal_to_minor(i.unit_price),
        "line_total_minor": decimal_to_minor(i.line_total_amount),
    }


def _serialize_sale_payment(p: Payment) -> dict[str, object]:
    return {
        "id": str(p.id),
        "method": p.method,
        "provider": p.provider,
        "provider_ref": p.provider_ref,
        "status": p.status,
        "amount_minor": decimal_to_minor(p.amount),
        "goods_released_override": p.goods_released_override,
        "goods_released_allowed": payment_allows_goods_release(p),
    }


@router.get("", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_sales(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    rows = (
        await session.execute(
            select(Sale, Branch.code, Terminal.code, User.full_name)
            .join(Branch, Branch.id == Sale.branch_id)
            .join(Terminal, Terminal.id == Sale.terminal_id)
            .outerjoin(User, User.id == Sale.cashier_id)
            .where(Sale.tenant_id == actor.tenant_id)
            .order_by(Sale.completed_at_utc.desc())
            .limit(limit)
        )
    ).all()

    sale_ids = [s.id for s, _, _, _ in rows]
    items_by_sale: dict[uuid.UUID, list[dict[str, object]]] = {}
    payments_by_sale: dict[uuid.UUID, list[dict[str, object]]] = {}
    fiscal_by_sale: dict[uuid.UUID, FiscalSubmission] = {}

    if sale_ids:
        sale_items = (
            (
                await session.execute(
                    select(SaleItem)
                    .where(SaleItem.tenant_id == actor.tenant_id, SaleItem.sale_id.in_(sale_ids))
                    .order_by(SaleItem.line_index.asc())
                )
            )
            .scalars()
            .all()
        )
        for item in sale_items:
            items_by_sale.setdefault(item.sale_id, []).append(_serialize_sale_item(item))

        sale_payments = (
            (
                await session.execute(
                    select(Payment).where(
                        Payment.tenant_id == actor.tenant_id, Payment.sale_id.in_(sale_ids)
                    )
                )
            )
            .scalars()
            .all()
        )
        for pay in sale_payments:
            payments_by_sale.setdefault(pay.sale_id, []).append(_serialize_sale_payment(pay))

        fiscals = (
            (
                await session.execute(
                    select(FiscalSubmission)
                    .where(
                        FiscalSubmission.tenant_id == actor.tenant_id,
                        FiscalSubmission.sale_id.in_(sale_ids),
                    )
                    .order_by(FiscalSubmission.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        for f in fiscals:
            if f.sale_id is not None:
                fiscal_by_sale.setdefault(f.sale_id, f)

    result: list[dict[str, object]] = []
    for s, branch_code, terminal_code, cashier_name in rows:
        fsub = fiscal_by_sale.get(s.id)
        result.append(
            {
                "id": str(s.id),
                "branch_id": str(s.branch_id),
                "branch_code": branch_code,
                "terminal_id": str(s.terminal_id),
                "terminal_code": terminal_code,
                "cashier_id": str(s.cashier_id),
                "cashier_name": cashier_name,
                "receipt_number": s.receipt_number,
                "terminal_seq": s.terminal_seq,
                "prev_hash": s.prev_hash,
                "row_hash": s.row_hash,
                "status": s.status,
                "currency": s.currency,
                "prices_include_tax": s.prices_include_tax,
                "subtotal_minor": decimal_to_minor(s.subtotal_amount),
                "discount_minor": decimal_to_minor(s.discount_amount),
                "net_minor": decimal_to_minor(s.net_amount),
                "total_minor": decimal_to_minor(s.total_amount),
                "vat_minor": decimal_to_minor(s.vat_amount),
                "nhil_minor": decimal_to_minor(s.nhil_amount),
                "getfund_minor": decimal_to_minor(s.getfund_amount),
                "oversell_warning": s.oversell_warning,
                "fiscal_status": fsub.status if fsub else None,
                "fiscal_sdc_id": fsub.sdc_id if fsub else None,
                "is_simulation": fsub.is_simulation if fsub else True,
                "completed_at_utc": to_utc_iso(s.completed_at_utc),
                "items": items_by_sale.get(s.id, []),
                "payments": payments_by_sale.get(s.id, []),
            }
        )
    return success_response(result, request)


@router.get("/{sale_id}", response_model=ApiSuccessEnvelope[dict[str, object]])
async def get_sale_detail(
    request: Request,
    sale_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    row = (
        await session.execute(
            select(Sale, Branch.code, Terminal.code, User.full_name)
            .join(Branch, Branch.id == Sale.branch_id)
            .join(Terminal, Terminal.id == Sale.terminal_id)
            .outerjoin(User, User.id == Sale.cashier_id)
            .where(Sale.id == sale_id, Sale.tenant_id == actor.tenant_id)
        )
    ).one_or_none()
    if not row:
        raise NotFoundError("SALE_NOT_FOUND", "Sale not found.")
    sale, branch_code, terminal_code, cashier_name = row
    items = (
        (
            await session.execute(
                select(SaleItem)
                .where(SaleItem.tenant_id == actor.tenant_id, SaleItem.sale_id == sale.id)
                .order_by(SaleItem.line_index.asc())
            )
        )
        .scalars()
        .all()
    )
    payments = (
        (
            await session.execute(
                select(Payment).where(
                    Payment.tenant_id == actor.tenant_id, Payment.sale_id == sale.id
                )
            )
        )
        .scalars()
        .all()
    )
    fsub = (
        (
            await session.execute(
                select(FiscalSubmission)
                .where(
                    FiscalSubmission.tenant_id == actor.tenant_id,
                    FiscalSubmission.sale_id == sale.id,
                )
                .order_by(FiscalSubmission.created_at.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    return success_response(
        {
            "id": str(sale.id),
            "branch_id": str(sale.branch_id),
            "branch_code": branch_code,
            "terminal_id": str(sale.terminal_id),
            "terminal_code": terminal_code,
            "cashier_id": str(sale.cashier_id),
            "cashier_name": cashier_name,
            "receipt_number": sale.receipt_number,
            "terminal_seq": sale.terminal_seq,
            "prev_hash": sale.prev_hash,
            "row_hash": sale.row_hash,
            "status": sale.status,
            "currency": sale.currency,
            "prices_include_tax": sale.prices_include_tax,
            "subtotal_minor": decimal_to_minor(sale.subtotal_amount),
            "discount_minor": decimal_to_minor(sale.discount_amount),
            "net_minor": decimal_to_minor(sale.net_amount),
            "nhil_minor": decimal_to_minor(sale.nhil_amount),
            "getfund_minor": decimal_to_minor(sale.getfund_amount),
            "vat_minor": decimal_to_minor(sale.vat_amount),
            "total_minor": decimal_to_minor(sale.total_amount),
            "oversell_warning": sale.oversell_warning,
            "fiscal_status": fsub.status if fsub else None,
            "fiscal_sdc_id": fsub.sdc_id if fsub else None,
            "is_simulation": fsub.is_simulation if fsub else True,
            "goods_released_allowed": all(payment_allows_goods_release(p) for p in payments),
            "completed_at_utc": to_utc_iso(sale.completed_at_utc),
            "items": [_serialize_sale_item(i) for i in items],
            "payments": [_serialize_sale_payment(p) for p in payments],
        },
        request,
    )


@router.post("", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_sale(
    request: Request,
    body: CreateSaleRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    if not idempotency_key:
        raise AppError(
            "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required.", status_code=400
        )
    result, _ = await create_sale(
        session,
        tenant_id=actor.tenant_id,
        payload=body.model_dump(mode="json"),
        idempotency_key=idempotency_key,
        actor_user_id=actor.user_id,
    )
    return success_response(result, request)


@router.post("/{sale_id}/release", response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_release_goods(
    request: Request,
    sale_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await check_goods_release(session, tenant_id=actor.tenant_id, sale_id=sale_id)
    return success_response(res, request)


@router.post("/{sale_id}/void", response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_void_sale(
    request: Request,
    sale_id: uuid.UUID,
    body: VoidSaleRequest,
    principal: AuthPrincipal = Depends(require_permissions("sales:void")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    void_row = await void_sale(
        session,
        tenant_id=principal.tenant_id,
        sale_id=sale_id,
        reason=body.reason,
        actor_user_id=principal.user_id,
        approved_by=principal.user_id,
    )
    return success_response(
        {"void_id": str(void_row.id), "sale_id": str(void_row.sale_id), "status": "VOIDED"},
        request,
    )


@router.post(
    "/{sale_id}/returns", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]]
)
async def post_return_sale(
    request: Request,
    sale_id: uuid.UUID,
    body: CreateReturnRequest,
    principal: AuthPrincipal = Depends(require_permissions("sales:return")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await create_return(
        session,
        tenant_id=principal.tenant_id,
        sale_id=sale_id,
        items=[it.model_dump(mode="json") for it in body.items],
        reason=body.reason,
        actor_user_id=principal.user_id,
        approved_by=principal.user_id,
        refund_method=body.refund_method,
    )
    return success_response(res, request)
