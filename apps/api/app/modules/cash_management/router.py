import uuid
from decimal import Decimal
from typing import Literal

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.money import decimal_to_minor
from app.core.time import to_utc_iso
from app.modules.access.dependencies import AuthPrincipal, require_permissions
from app.modules.branches.models import Branch, Terminal
from app.modules.cash_management.models import CashShift
from app.modules.cash_management.service import (
    close_shift,
    open_shift,
    record_cash_movement,
)
from app.modules.identity.models import User
from app.modules.payments.models import Payment
from app.modules.sales.models import Sale
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/shifts", tags=["Cash Management"])


class OpenShiftRequest(BaseModel):
    terminal_id: uuid.UUID
    opening_float: Decimal = Field(ge=Decimal("0.00"))


class CloseShiftRequest(BaseModel):
    closing_cash: Decimal = Field(ge=Decimal("0.00"))


class CashMovementRequest(BaseModel):
    movement_type: Literal["PAID_IN", "PAID_OUT", "DROP"]
    amount: Decimal = Field(gt=Decimal("0.00"))
    reason: str = Field(min_length=2, max_length=255)
    supervisor_id: uuid.UUID | None = None


@router.get("", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_shifts(
    request: Request,
    branch_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    principal: AuthPrincipal = Depends(require_permissions("shifts:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    stmt = (
        select(CashShift, Branch.code, Terminal.code, User.full_name)
        .join(Branch, Branch.id == CashShift.branch_id)
        .join(Terminal, Terminal.id == CashShift.terminal_id)
        .outerjoin(User, User.id == CashShift.cashier_id)
        .where(CashShift.tenant_id == principal.tenant_id)
        .order_by(CashShift.opened_at_utc.desc())
        .limit(limit)
    )
    if branch_id is not None:
        stmt = stmt.where(CashShift.branch_id == branch_id)
    rows = (await session.execute(stmt)).all()

    shift_ids = [s.id for s, _, _, _ in rows]
    cash_sales_map: dict[uuid.UUID, Decimal] = {}
    if shift_ids:
        sales_rows = (
            await session.execute(
                select(Sale.shift_id, func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
                .join(Payment, Payment.sale_id == Sale.id)
                .where(
                    Sale.tenant_id == principal.tenant_id,
                    Sale.shift_id.in_(shift_ids),
                    Payment.method == "CASH",
                    Payment.status == "confirmed",
                )
                .group_by(Sale.shift_id)
            )
        ).all()
        cash_sales_map = {sid: Decimal(str(total)) for sid, total in sales_rows}

    return success_response(
        [
            {
                "id": str(s.id),
                "branch_id": str(s.branch_id),
                "branch_code": branch_code,
                "terminal_id": str(s.terminal_id),
                "terminal_code": terminal_code,
                "cashier_id": str(s.cashier_id),
                "cashier_name": cashier_name,
                "opening_float": str(s.opening_float),
                "opening_float_minor": decimal_to_minor(s.opening_float),
                "cash_sales_minor": decimal_to_minor(cash_sales_map.get(s.id, Decimal("0.00"))),
                "cash_paid_out": str(s.cash_paid_out),
                "cash_paid_out_minor": decimal_to_minor(s.cash_paid_out),
                "expected_cash": str(s.expected_cash) if s.expected_cash is not None else None,
                "expected_cash_minor": (
                    decimal_to_minor(s.expected_cash) if s.expected_cash is not None else None
                ),
                "closing_cash": str(s.closing_cash) if s.closing_cash is not None else None,
                "closing_cash_minor": (
                    decimal_to_minor(s.closing_cash) if s.closing_cash is not None else None
                ),
                "variance": str(s.variance) if s.variance is not None else None,
                "variance_minor": decimal_to_minor(s.variance) if s.variance is not None else None,
                "status": s.status,
                "opened_at_utc": to_utc_iso(s.opened_at_utc),
                "closed_at_utc": to_utc_iso(s.closed_at_utc) if s.closed_at_utc else None,
            }
            for s, branch_code, terminal_code, cashier_name in rows
        ],
        request,
    )


@router.post("/open", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_open_shift(
    request: Request,
    body: OpenShiftRequest,
    principal: AuthPrincipal = Depends(require_permissions("shifts:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    shift = await open_shift(
        session,
        tenant_id=principal.tenant_id,
        terminal_id=body.terminal_id,
        cashier_id=principal.user_id,
        opening_float=body.opening_float,
    )
    return success_response(
        {
            "shift_id": str(shift.id),
            "status": shift.status,
            "opening_float": str(shift.opening_float),
            "opened_at_utc": to_utc_iso(shift.opened_at_utc),
        },
        request,
    )


@router.post(
    "/{shift_id}/close",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_close_shift(
    request: Request,
    shift_id: uuid.UUID,
    body: CloseShiftRequest,
    principal: AuthPrincipal = Depends(require_permissions("shifts:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    shift = await close_shift(
        session,
        tenant_id=principal.tenant_id,
        shift_id=shift_id,
        closing_cash=body.closing_cash,
        actor_id=principal.user_id,
    )
    return success_response(
        {
            "shift_id": str(shift.id),
            "status": shift.status,
            "expected_cash": str(shift.expected_cash),
            "closing_cash": str(shift.closing_cash),
            "variance": str(shift.variance),
            "closed_at_utc": to_utc_iso(shift.closed_at_utc) if shift.closed_at_utc else None,
        },
        request,
    )


@router.post(
    "/{shift_id}/cash-movements",
    status_code=201,
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_cash_movement(
    request: Request,
    shift_id: uuid.UUID,
    body: CashMovementRequest,
    principal: AuthPrincipal = Depends(require_permissions("shifts:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    mv = await record_cash_movement(
        session,
        tenant_id=principal.tenant_id,
        shift_id=shift_id,
        movement_type=body.movement_type,
        amount=body.amount,
        reason=body.reason,
        actor_id=principal.user_id,
        supervisor_id=body.supervisor_id,
    )
    return success_response(
        {
            "movement_id": str(mv.id),
            "shift_id": str(mv.shift_id),
            "movement_type": mv.movement_type,
            "amount": str(mv.amount),
        },
        request,
    )
