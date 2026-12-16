import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.money import decimal_to_minor
from app.core.time import utc_now
from app.modules.access.dependencies import AuthPrincipal, require_permissions
from app.modules.cash_management.models import CashShift
from app.modules.payments.models import Payment
from app.modules.sales.models import Return, Sale
from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/reports", tags=["Reporting"])


@router.get("/daily-summary", response_model=None)
async def get_daily_summary(
    request: Request,
    report_date: date | None = Query(default=None, alias="date"),
    branch_id: uuid.UUID | None = Query(default=None),
    output_format: Literal["json", "csv"] = Query(default="json", alias="format"),
    principal: AuthPrincipal = Depends(require_permissions("reports:view")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]] | Response:
    """
    Daily sales, tender & tax summary (read-only; permitted even on expired subscriptions).
    """
    target_date = report_date or utc_now().date()
    start_utc = datetime.combine(target_date, time.min, tzinfo=UTC)
    end_utc = start_utc + timedelta(days=1)

    sale_filters = [
        Sale.tenant_id == principal.tenant_id,
        Sale.completed_at_utc >= start_utc,
        Sale.completed_at_utc < end_utc,
    ]
    if branch_id:
        sale_filters.append(Sale.branch_id == branch_id)

    completed_sales = (
        await session.execute(
            select(
                func.count(Sale.id),
                func.coalesce(func.sum(Sale.subtotal_amount), Decimal("0.00")),
                func.coalesce(func.sum(Sale.discount_amount), Decimal("0.00")),
                func.coalesce(func.sum(Sale.net_amount), Decimal("0.00")),
                func.coalesce(func.sum(Sale.nhil_amount), Decimal("0.00")),
                func.coalesce(func.sum(Sale.getfund_amount), Decimal("0.00")),
                func.coalesce(func.sum(Sale.vat_amount), Decimal("0.00")),
                func.coalesce(func.sum(Sale.total_amount), Decimal("0.00")),
            ).where(*sale_filters, Sale.status != "VOIDED")
        )
    ).one()

    voided_stats = (
        await session.execute(
            select(
                func.count(Sale.id),
                func.coalesce(func.sum(Sale.total_amount), Decimal("0.00")),
            ).where(*sale_filters, Sale.status == "VOIDED")
        )
    ).one()

    ret_filters = [
        Return.tenant_id == principal.tenant_id,
        Return.created_at >= start_utc,
        Return.created_at < end_utc,
    ]
    if branch_id:
        ret_filters.append(Return.branch_id == branch_id)
    returns_stats = (
        await session.execute(
            select(
                func.count(Return.id),
                func.coalesce(func.sum(Return.total_refund_amount), Decimal("0.00")),
            ).where(*ret_filters)
        )
    ).one()

    tender_rows = (
        await session.execute(
            select(
                Payment.method,
                Payment.status,
                func.count(Payment.id),
                func.coalesce(func.sum(Payment.amount), Decimal("0.00")),
            )
            .join(Sale, Sale.id == Payment.sale_id)
            .where(*sale_filters, Sale.status != "VOIDED")
            .group_by(Payment.method, Payment.status)
        )
    ).all()

    shift_filters = [
        CashShift.tenant_id == principal.tenant_id,
        CashShift.opened_at_utc >= start_utc,
        CashShift.opened_at_utc < end_utc,
    ]
    if branch_id:
        shift_filters.append(CashShift.branch_id == branch_id)
    shift_variance = (
        await session.execute(
            select(func.coalesce(func.sum(CashShift.variance), Decimal("0.00"))).where(
                *shift_filters, CashShift.status == "CLOSED"
            )
        )
    ).scalar_one()

    summary: dict[str, object] = {
        "date": target_date.isoformat(),
        "currency": "GHS",
        "sales_count": int(completed_sales[0]),
        "subtotal_minor": decimal_to_minor(Decimal(completed_sales[1])),
        "discount_minor": decimal_to_minor(Decimal(completed_sales[2])),
        "net_minor": decimal_to_minor(Decimal(completed_sales[3])),
        "nhil_minor": decimal_to_minor(Decimal(completed_sales[4])),
        "getfund_minor": decimal_to_minor(Decimal(completed_sales[5])),
        "vat_minor": decimal_to_minor(Decimal(completed_sales[6])),
        "gross_sales_minor": decimal_to_minor(Decimal(completed_sales[7])),
        "voids_count": int(voided_stats[0]),
        "voids_total_minor": decimal_to_minor(Decimal(voided_stats[1])),
        "returns_count": int(returns_stats[0]),
        "returns_total_minor": decimal_to_minor(Decimal(returns_stats[1])),
        "net_collected_minor": decimal_to_minor(Decimal(completed_sales[7]))
        - decimal_to_minor(Decimal(returns_stats[1])),
        "shift_cash_variance_minor": decimal_to_minor(Decimal(shift_variance)),
        "tenders": [
            {
                "method": row[0],
                "status": row[1],
                "count": int(row[2]),
                "amount_minor": decimal_to_minor(Decimal(row[3])),
            }
            for row in tender_rows
        ],
    }

    if output_format == "csv":
        header = (
            "date,currency,sales_count,net_minor,nhil_minor,getfund_minor,"
            "vat_minor,gross_sales_minor,returns_total_minor,net_collected_minor"
        )
        row_csv = (
            f"{summary['date']},GHS,{summary['sales_count']},{summary['net_minor']},"
            f"{summary['nhil_minor']},{summary['getfund_minor']},{summary['vat_minor']},"
            f"{summary['gross_sales_minor']},{summary['returns_total_minor']},"
            f"{summary['net_collected_minor']}"
        )
        csv_lines = [header, row_csv]
        return Response(
            content="\n".join(csv_lines) + "\n",
            media_type="text/csv",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=esisama-daily-{target_date.isoformat()}.csv"
                )
            },
        )

    return success_response(summary, request)
