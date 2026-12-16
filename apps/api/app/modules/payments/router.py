import uuid
from typing import Literal

from app.core.config import get_settings
from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.errors import AppError
from app.core.middleware import rate_limiter
from app.core.money import decimal_to_minor
from app.core.time import to_utc_iso, utc_now
from app.modules.access.dependencies import (
    ActorContext,
    AuthPrincipal,
    get_actor_context,
    require_permissions,
)
from app.modules.audit.service import record_audit_event
from app.modules.identity.models import User
from app.modules.payments.models import Payment, PaymentReconciliation
from app.modules.payments.service import (
    initiate_momo_payment,
    payment_allows_goods_release,
    poll_momo_status,
    process_momo_webhook,
    supervisor_override_momo,
)
from app.modules.sales.models import Sale
from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["Payments & Webhooks"])


class MomoInitiateRequest(BaseModel):
    sale_id: uuid.UUID
    payment_id: uuid.UUID
    provider: Literal["simulator", "hubtel", "paystack"] = "simulator"
    amount_minor: int = Field(gt=0)
    currency: Literal["GHS"] = "GHS"
    customer_phone: str = Field(min_length=7, max_length=20)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class SupervisorMomoOverrideRequest(BaseModel):
    supervisor_user_id: uuid.UUID
    supervisor_pin_or_token: str = Field(min_length=4, max_length=256)
    override_reason: str = Field(min_length=3, max_length=500)


class ResolvePaymentRecRequest(BaseModel):
    status: Literal["RECONCILED", "WRITE_OFF"] = "RECONCILED"
    notes: str | None = Field(default=None, max_length=500)


@router.get("/payments", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_payments(
    request: Request,
    status: str | None = Query(default=None),
    override_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    principal: AuthPrincipal = Depends(require_permissions("reports:view")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    stmt = (
        select(Payment, Sale.receipt_number)
        .join(Sale, Sale.id == Payment.sale_id)
        .where(Payment.tenant_id == principal.tenant_id)
        .order_by(Payment.initiated_at_utc.desc())
        .limit(limit)
    )
    if status:
        stmt = stmt.where(Payment.status == status)
    if override_only:
        stmt = stmt.where(Payment.goods_released_override.is_(True))
    rows = (await session.execute(stmt)).all()

    override_ids = {p.override_by for p, _ in rows if p.override_by is not None}
    user_map: dict[uuid.UUID, str] = {}
    if override_ids:
        user_rows = (
            await session.execute(select(User.id, User.full_name).where(User.id.in_(override_ids)))
        ).all()
        user_map = {uid: full_name for uid, full_name in user_rows}

    pay_ids = [p.id for p, _ in rows]
    rec_map: dict[uuid.UUID, str] = {}
    if pay_ids:
        rec_rows = (
            (
                await session.execute(
                    select(PaymentReconciliation)
                    .where(
                        PaymentReconciliation.tenant_id == principal.tenant_id,
                        PaymentReconciliation.payment_id.in_(pay_ids),
                    )
                    .order_by(PaymentReconciliation.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        for rec in rec_rows:
            rec_map.setdefault(rec.payment_id, rec.status)

    return success_response(
        [
            {
                "id": str(p.id),
                "sale_id": str(p.sale_id),
                "receipt_number": receipt_number,
                "method": p.method,
                "provider": p.provider,
                "provider_ref": p.provider_ref,
                "status": p.status,
                "amount_minor": decimal_to_minor(p.amount),
                "received_minor": decimal_to_minor(p.received_amount),
                "change_minor": decimal_to_minor(p.change_amount),
                "phone_masked": p.phone_masked,
                "goods_released_override": p.goods_released_override,
                "override_by": str(p.override_by) if p.override_by else None,
                "override_by_name": user_map.get(p.override_by) if p.override_by else None,
                "override_reason": p.override_reason,
                "reconciliation_status": rec_map.get(p.id, "NONE"),
                "initiated_at_utc": to_utc_iso(p.initiated_at_utc),
                "confirmed_at_utc": to_utc_iso(p.confirmed_at_utc) if p.confirmed_at_utc else None,
            }
            for p, receipt_number in rows
        ],
        request,
    )


@router.post(
    "/payments/momo/initiate",
    status_code=201,
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_momo_initiate(
    request: Request,
    body: MomoInitiateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    effective_idem = idempotency_key or body.idempotency_key
    if not effective_idem:
        raise AppError(
            "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required.", status_code=400
        )

    payment = await initiate_momo_payment(
        session,
        tenant_id=actor.tenant_id,
        sale_id=body.sale_id,
        payment_id=body.payment_id,
        provider_id=body.provider,
        amount_minor=body.amount_minor,
        currency=body.currency,
        customer_phone=body.customer_phone,
        idempotency_key=effective_idem,
        actor_user_id=actor.user_id,
    )
    return success_response(
        {
            "payment_id": str(payment.id),
            "status": payment.status,
            "provider": payment.provider,
            "provider_ref": payment.provider_ref,
            "goods_released_allowed": payment_allows_goods_release(payment),
        },
        request,
    )


@router.get(
    "/payments/{payment_id}/status",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def get_payment_status(
    request: Request,
    payment_id: uuid.UUID,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    payment = await poll_momo_status(session, tenant_id=actor.tenant_id, payment_id=payment_id)
    return success_response(
        {
            "payment_id": str(payment.id),
            "status": payment.status,
            "provider": payment.provider,
            "provider_ref": payment.provider_ref,
            "goods_released_override": payment.goods_released_override,
            "goods_released_allowed": payment_allows_goods_release(payment),
            "confirmed_at_utc": to_utc_iso(payment.confirmed_at_utc)
            if payment.confirmed_at_utc
            else None,
            "updated_at_utc": to_utc_iso(payment.updated_at_utc),
        },
        request,
    )


@router.post(
    "/payments/{payment_id}/supervisor-override",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_supervisor_override(
    request: Request,
    payment_id: uuid.UUID,
    body: SupervisorMomoOverrideRequest,
    principal: AuthPrincipal = Depends(require_permissions("sales:create")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    payment = await supervisor_override_momo(
        session,
        tenant_id=principal.tenant_id,
        payment_id=payment_id,
        supervisor_user_id=body.supervisor_user_id,
        supervisor_pin_or_token=body.supervisor_pin_or_token,
        override_reason=body.override_reason,
        actor_user_id=principal.user_id,
    )
    return success_response(
        {
            "payment_id": str(payment.id),
            "status": payment.status,
            "goods_released_override": payment.goods_released_override,
            "goods_released_allowed": payment_allows_goods_release(payment),
            "override_by": str(payment.override_by) if payment.override_by else None,
            "override_reason": payment.override_reason,
        },
        request,
    )


@router.post(
    "/webhooks/momo/{provider}",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_momo_webhook(
    request: Request,
    provider: Literal["simulator", "hubtel", "paystack"],
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"webhook:{provider}:{client_ip}",
        settings.rate_limit_webhook_requests,
        settings.rate_limit_webhook_window_seconds,
    )
    raw_body = await request.body()
    headers = {k: v for k, v in request.headers.items()}
    result = await process_momo_webhook(
        session, provider_id=provider, raw_body=raw_body, headers=headers
    )
    return success_response(result, request)


@router.get(
    "/payments/reconciliations",
    response_model=ApiSuccessEnvelope[list[dict[str, object]]],
)
async def list_payment_reconciliations(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("reports:view")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    rows = (
        (
            await session.execute(
                select(PaymentReconciliation)
                .where(PaymentReconciliation.tenant_id == principal.tenant_id)
                .order_by(PaymentReconciliation.created_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    return success_response(
        [
            {
                "id": str(r.id),
                "payment_id": str(r.payment_id),
                "reason": r.reason,
                "status": r.status,
                "notes": r.notes,
                "created_at_utc": to_utc_iso(r.created_at),
                "resolved_at_utc": to_utc_iso(r.resolved_at) if r.resolved_at else None,
            }
            for r in rows
        ],
        request,
    )


@router.post(
    "/payments/reconciliations/{reconciliation_id}/resolve",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def resolve_payment_reconciliation(
    request: Request,
    reconciliation_id: uuid.UUID,
    body: ResolvePaymentRecRequest,
    principal: AuthPrincipal = Depends(require_permissions("momo:override")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    rec = (
        await session.execute(
            select(PaymentReconciliation).where(
                PaymentReconciliation.id == reconciliation_id,
                PaymentReconciliation.tenant_id == principal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not rec:
        raise AppError(
            "RECONCILIATION_NOT_FOUND", "Payment reconciliation record not found.", status_code=404
        )
    rec.status = body.status
    rec.resolved_by = principal.user_id
    rec.notes = body.notes
    rec.resolved_at = utc_now()
    await session.flush()
    await record_audit_event(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        action="PAYMENT_RECONCILIATION_RESOLVED",
        entity_type="payment_reconciliation",
        entity_id=rec.id,
        metadata={"status": body.status},
    )
    return success_response({"id": str(rec.id), "status": rec.status}, request)


@router.post(
    "/payments/{payment_id}/reconcile",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def reconcile_payment(
    request: Request,
    payment_id: uuid.UUID,
    body: ResolvePaymentRecRequest,
    principal: AuthPrincipal = Depends(require_permissions("momo:override")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    row = (
        await session.execute(
            select(Payment, Sale.receipt_number)
            .join(Sale, Sale.id == Payment.sale_id)
            .where(Payment.id == payment_id, Payment.tenant_id == principal.tenant_id)
        )
    ).one_or_none()
    if not row:
        raise AppError("PAYMENT_NOT_FOUND", "Payment not found.", status_code=404)
    payment, receipt_number = row

    rec = (
        (
            await session.execute(
                select(PaymentReconciliation)
                .where(
                    PaymentReconciliation.tenant_id == principal.tenant_id,
                    PaymentReconciliation.payment_id == payment.id,
                )
                .order_by(PaymentReconciliation.created_at.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    now = utc_now()
    if rec is None:
        rec = PaymentReconciliation(
            tenant_id=principal.tenant_id,
            payment_id=payment.id,
            reason=body.notes or "Manual payment reconciliation",
            status=body.status,
            resolved_by=principal.user_id,
            notes=body.notes,
            resolved_at=now,
        )
        session.add(rec)
    else:
        rec.status = body.status
        rec.resolved_by = principal.user_id
        rec.notes = body.notes
        rec.resolved_at = now
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        action="PAYMENT_RECONCILIATION_RESOLVED",
        entity_type="payment_reconciliation",
        entity_id=rec.id,
        metadata={"payment_id": str(payment.id), "status": body.status},
    )

    override_by_name: str | None = None
    if payment.override_by:
        override_by_name = (
            await session.execute(select(User.full_name).where(User.id == payment.override_by))
        ).scalar_one_or_none()

    return success_response(
        {
            "id": str(payment.id),
            "reconciliation_id": str(rec.id),
            "sale_id": str(payment.sale_id),
            "receipt_number": receipt_number,
            "method": payment.method,
            "provider": payment.provider,
            "provider_ref": payment.provider_ref,
            "status": payment.status,
            "amount_minor": decimal_to_minor(payment.amount),
            "received_minor": decimal_to_minor(payment.received_amount),
            "change_minor": decimal_to_minor(payment.change_amount),
            "phone_masked": payment.phone_masked,
            "goods_released_override": payment.goods_released_override,
            "override_by": str(payment.override_by) if payment.override_by else None,
            "override_by_name": override_by_name,
            "override_reason": payment.override_reason,
            "reconciliation_status": rec.status,
            "initiated_at_utc": to_utc_iso(payment.initiated_at_utc),
            "confirmed_at_utc": (
                to_utc_iso(payment.confirmed_at_utc) if payment.confirmed_at_utc else None
            ),
        },
        request,
    )
