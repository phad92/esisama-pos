import uuid
from decimal import Decimal
from typing import Literal

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.errors import NotFoundError
from app.core.time import to_utc_iso, utc_now
from app.modules.access.dependencies import (
    AuthPrincipal,
    TerminalPrincipal,
    get_terminal_principal,
    require_permissions,
)
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Terminal
from app.modules.subscriptions.models import Plan, Subscription, SubscriptionMomoPayment
from app.modules.subscriptions.service import (
    issue_entitlement_snapshot_dict,
    reconcile_subscription_momo_payment,
    record_subscription_momo_payment,
)
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["Subscriptions & Entitlements"])


class RecordSubscriptionMomoRequest(BaseModel):
    provider: Literal["simulator", "hubtel", "paystack", "mtn_momo", "telecel_cash"] = "mtn_momo"
    provider_ref: str = Field(min_length=3, max_length=128)
    amount: Decimal = Field(gt=Decimal("0.00"))
    period_days: int = Field(default=30, ge=1, le=365)
    phone_masked: str | None = None
    notes: str | None = None


class ReconcileSubscriptionMomoRequest(BaseModel):
    approve: bool = True
    notes: str | None = None


class UpdateSubscriptionStatusRequest(BaseModel):
    status: Literal[
        "trialing",
        "active",
        "past_due",
        "grace_period",
        "suspended",
        "cancelled",
        "expired",
    ]


class IssueEntitlementSnapshotRequest(BaseModel):
    terminal_id: uuid.UUID


@router.get("/entitlements/snapshot", response_model=ApiSuccessEnvelope[dict[str, object]])
async def get_terminal_entitlement_snapshot(
    request: Request,
    terminal: TerminalPrincipal = Depends(get_terminal_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    snapshot = await issue_entitlement_snapshot_dict(
        session, tenant_id=terminal.tenant_id, terminal_id=terminal.terminal_id
    )
    return success_response(snapshot, request)


@router.get("/subscriptions/plans", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_plans(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:read")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    plans = (await session.execute(select(Plan).where(Plan.is_active.is_(True)))).scalars().all()
    return success_response(
        [
            {
                "id": str(p.id),
                "code": p.code,
                "name": p.name,
                "currency": p.currency,
                "price_amount": str(p.price_amount),
                "billing_interval": p.billing_interval,
                "limits": p.limits_json,
                "features": p.features_json,
            }
            for p in plans
        ],
        request,
    )


@router.get("/subscriptions/current", response_model=ApiSuccessEnvelope[dict[str, object]])
async def get_current_subscription(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:read")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == principal.tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not sub:
        raise NotFoundError("SUBSCRIPTION_NOT_FOUND", "No subscription found.")
    plan = (await session.execute(select(Plan).where(Plan.id == sub.plan_id))).scalar_one()
    return success_response(
        {
            "subscription_id": str(sub.id),
            "status": sub.status,
            "plan_code": plan.code,
            "plan_name": plan.name,
            "limits": plan.limits_json,
            "features": plan.features_json,
            "current_period_start_utc": to_utc_iso(sub.current_period_start),
            "current_period_end_utc": to_utc_iso(sub.current_period_end),
            "grace_until_utc": to_utc_iso(sub.grace_until) if sub.grace_until else None,
        },
        request,
    )


@router.post(
    "/subscriptions/momo-payments",
    status_code=201,
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_subscription_momo_payment(
    request: Request,
    body: RecordSubscriptionMomoRequest,
    principal: AuthPrincipal = Depends(require_permissions("subscriptions:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    pay = await record_subscription_momo_payment(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        provider=body.provider,
        provider_ref=body.provider_ref,
        amount=body.amount,
        period_days=body.period_days,
        phone_masked=body.phone_masked,
        notes=body.notes,
    )
    return success_response(
        {
            "payment_id": str(pay.id),
            "status": pay.status,
            "provider_ref": pay.provider_ref,
            "period_days": pay.period_days,
        },
        request,
    )


@router.post(
    "/subscriptions/momo-payments/{payment_id}/reconcile",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_reconcile_subscription_momo(
    request: Request,
    payment_id: uuid.UUID,
    body: ReconcileSubscriptionMomoRequest,
    principal: AuthPrincipal = Depends(require_permissions("subscriptions:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    pay, sub = await reconcile_subscription_momo_payment(
        session,
        tenant_id=principal.tenant_id,
        payment_id=payment_id,
        actor_user_id=principal.user_id,
        approve=body.approve,
        notes=body.notes,
    )
    return success_response(
        {
            "payment_id": str(pay.id),
            "payment_status": pay.status,
            "subscription_status": sub.status,
            "current_period_end_utc": to_utc_iso(sub.current_period_end),
        },
        request,
    )


@router.get(
    "/subscriptions/momo-payments",
    response_model=ApiSuccessEnvelope[list[dict[str, object]]],
)
async def list_subscription_momo_payments(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("subscriptions:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    rows = (
        (
            await session.execute(
                select(SubscriptionMomoPayment)
                .where(SubscriptionMomoPayment.tenant_id == principal.tenant_id)
                .order_by(SubscriptionMomoPayment.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return success_response(
        [
            {
                "id": str(p.id),
                "provider": p.provider,
                "provider_ref": p.provider_ref,
                "amount": str(p.amount),
                "period_days": p.period_days,
                "status": p.status,
                "created_at_utc": to_utc_iso(p.created_at),
            }
            for p in rows
        ],
        request,
    )


@router.post("/subscriptions/status", response_model=ApiSuccessEnvelope[dict[str, object]])
async def update_subscription_status(
    request: Request,
    body: UpdateSubscriptionStatusRequest,
    principal: AuthPrincipal = Depends(require_permissions("subscriptions:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == principal.tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not sub:
        raise NotFoundError("SUBSCRIPTION_NOT_FOUND", "Subscription not found.")
    sub.status = body.status
    sub.updated_at = utc_now()
    await session.flush()
    await record_audit_event(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        action="SUBSCRIPTION_STATUS_UPDATED",
        entity_type="subscription",
        entity_id=sub.id,
        metadata={"status": body.status},
    )
    return success_response({"subscription_id": str(sub.id), "status": sub.status}, request)


@router.post(
    "/entitlements/snapshot/issue",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_issue_entitlement_snapshot(
    request: Request,
    body: IssueEntitlementSnapshotRequest,
    principal: AuthPrincipal = Depends(require_permissions("subscriptions:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    terminal = (
        await session.execute(
            select(Terminal).where(
                Terminal.id == body.terminal_id,
                Terminal.tenant_id == principal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not terminal:
        raise NotFoundError("TERMINAL_NOT_FOUND", "Terminal not found.")
    snapshot = await issue_entitlement_snapshot_dict(
        session,
        tenant_id=principal.tenant_id,
        terminal_id=terminal.id,
    )
    return success_response(snapshot, request)
