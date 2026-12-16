import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError
from app.core.security import sign_entitlement_payload
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.modules.access.models import TenantMembership
from app.modules.audit.service import record_audit_event
from app.modules.subscriptions.models import (
    EntitlementSnapshot,
    Plan,
    Subscription,
    SubscriptionEvent,
    SubscriptionMomoPayment,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def issue_entitlement_snapshot_dict(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    terminal_id: uuid.UUID,
) -> dict[str, Any]:
    """
    Issue and sign an Ed25519 EntitlementSnapshot for a terminal (ADR-007, §7 sync spec).
    """
    settings = get_settings()
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    plan: Plan | None = None
    if sub is not None:
        plan = (
            await session.execute(select(Plan).where(Plan.id == sub.plan_id))
        ).scalar_one_or_none()

    revoked_rows = (
        (
            await session.execute(
                select(TenantMembership.user_id).where(
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.status.in_(("revoked", "suspended")),
                )
            )
        )
        .scalars()
        .all()
    )

    last_seq = int(
        (
            await session.execute(
                select(func.coalesce(func.max(EntitlementSnapshot.monotonic_seq), 0)).where(
                    EntitlementSnapshot.tenant_id == tenant_id,
                    EntitlementSnapshot.terminal_id == terminal_id,
                )
            )
        ).scalar_one()
    )
    next_seq = last_seq + 1
    now = utc_now()
    offline_window_end = now + timedelta(hours=settings.entitlement_offline_grace_hours)

    if sub is None:
        effective_status = "active"
        grace_expires = offline_window_end
    elif sub.status == "trialing":
        period_end = ensure_utc(sub.current_period_end)
        if now > period_end:
            effective_status = "expired"
            grace_expires = now
        else:
            effective_status = "trialing"
            grace_expires = min(offline_window_end, period_end)
    elif sub.status == "active":
        period_end = ensure_utc(sub.current_period_end)
        effective_grace = (
            max(period_end, ensure_utc(sub.grace_until))
            if sub.grace_until is not None
            else period_end + timedelta(hours=settings.entitlement_offline_grace_hours)
        )
        if now > effective_grace:
            effective_status = "expired"
            grace_expires = now
        elif now > period_end:
            effective_status = "grace_period"
            grace_expires = min(offline_window_end, effective_grace)
        else:
            effective_status = "active"
            grace_expires = min(offline_window_end, effective_grace)
    elif sub.status in ("past_due", "grace_period"):
        effective_grace = (
            ensure_utc(sub.grace_until)
            if sub.grace_until is not None
            else ensure_utc(sub.current_period_end)
        )
        if now > effective_grace:
            effective_status = "expired"
            grace_expires = now
        else:
            effective_status = "grace_period"
            grace_expires = min(offline_window_end, effective_grace)
    else:
        effective_status = sub.status
        grace_expires = now

    payload: dict[str, Any] = {
        "grace_expires_at_utc": to_utc_iso(grace_expires),
        "issued_at_utc": to_utc_iso(now),
        "limits": plan.limits_json
        if plan
        else {"max_branches": 1, "max_terminals": 2, "max_users": 10},
        "features": plan.features_json
        if plan
        else {"gra_evat_enabled": True, "momo_enabled": True, "woocommerce_sync": False},
        "monotonic_seq": next_seq,
        "plan_code": plan.code if plan else "pilot-gh",
        "revoked_user_ids": sorted(str(uid) for uid in revoked_rows),
        "subscription_status": effective_status,
        "tenant_id": str(tenant_id),
        "terminal_id": str(terminal_id),
    }
    signature_b64 = sign_entitlement_payload(payload, settings=settings)

    snapshot = EntitlementSnapshot(
        tenant_id=tenant_id,
        terminal_id=terminal_id,
        monotonic_seq=next_seq,
        key_id=settings.entitlement_key_id,
        payload_json=payload,
        signature_b64=signature_b64,
        issued_at_utc=now,
        grace_expires_at_utc=grace_expires,
    )
    session.add(snapshot)
    await session.flush()

    return {
        "schema_version": 1,
        "key_id": settings.entitlement_key_id,
        "payload": payload,
        "signature_b64": signature_b64,
    }


async def record_subscription_momo_payment(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    provider: str,
    provider_ref: str,
    amount: Decimal,
    period_days: int,
    phone_masked: str | None = None,
    notes: str | None = None,
) -> SubscriptionMomoPayment:
    """
    Record a manual prepaid MoMo renewal payment in pending state.
    Does NOT extend subscription period until reconciled.
    """
    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == tenant_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not sub:
        raise NotFoundError("SUBSCRIPTION_NOT_FOUND", "No subscription found for tenant.")

    existing = (
        await session.execute(
            select(SubscriptionMomoPayment).where(
                SubscriptionMomoPayment.tenant_id == tenant_id,
                SubscriptionMomoPayment.provider == provider,
                SubscriptionMomoPayment.provider_ref == provider_ref,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            "SUBSCRIPTION_PAYMENT_DUPLICATE",
            "A subscription MoMo payment with this provider reference already exists.",
        )

    pay = SubscriptionMomoPayment(
        tenant_id=tenant_id,
        subscription_id=sub.id,
        provider=provider,
        provider_ref=provider_ref.strip(),
        amount=amount,
        currency="GHS",
        phone_masked=phone_masked,
        period_days=period_days,
        status="pending",
        recorded_by=actor_user_id,
        notes=notes,
    )
    session.add(pay)
    session.add(
        SubscriptionEvent(
            tenant_id=tenant_id,
            subscription_id=sub.id,
            event_type="MOMO_PAYMENT_RECORDED",
            payload_json={
                "provider": provider,
                "provider_ref": provider_ref,
                "amount": str(amount),
            },
            actor_id=actor_user_id,
        )
    )
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="SUBSCRIPTION_MOMO_RECORDED",
        entity_type="subscription_momo_payment",
        entity_id=pay.id,
        metadata={"provider_ref": provider_ref, "amount": str(amount)},
    )
    await session.flush()
    return pay


async def reconcile_subscription_momo_payment(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    payment_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    approve: bool = True,
    notes: str | None = None,
) -> tuple[SubscriptionMomoPayment, Subscription]:
    pay = (
        await session.execute(
            select(SubscriptionMomoPayment)
            .where(
                SubscriptionMomoPayment.id == payment_id,
                SubscriptionMomoPayment.tenant_id == tenant_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not pay:
        raise NotFoundError(
            "SUBSCRIPTION_PAYMENT_NOT_FOUND", "Subscription MoMo payment not found."
        )
    if pay.status != "pending":
        raise ConflictError("PAYMENT_ALREADY_PROCESSED", f"Payment is already '{pay.status}'.")

    sub = (
        await session.execute(
            select(Subscription)
            .where(Subscription.id == pay.subscription_id, Subscription.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one()

    now = utc_now()
    pay.reconciled_by = actor_user_id
    pay.reconciled_at = now
    if notes:
        pay.notes = notes

    if not approve:
        pay.status = "rejected"
        session.add(
            SubscriptionEvent(
                tenant_id=tenant_id,
                subscription_id=sub.id,
                event_type="MOMO_PAYMENT_REJECTED",
                payload_json={"payment_id": str(pay.id), "provider_ref": pay.provider_ref},
                actor_id=actor_user_id,
            )
        )
        await record_audit_event(
            session,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action="SUBSCRIPTION_MOMO_REJECTED",
            entity_type="subscription_momo_payment",
            entity_id=pay.id,
        )
        await session.flush()
        return pay, sub

    settings = get_settings()
    pay.status = "reconciled"
    base_start = max(now, ensure_utc(sub.current_period_end))
    sub.current_period_end = base_start + timedelta(days=pay.period_days)
    sub.grace_until = sub.current_period_end + timedelta(
        hours=settings.entitlement_offline_grace_hours
    )
    sub.status = "active"
    sub.updated_at = now

    session.add(
        SubscriptionEvent(
            tenant_id=tenant_id,
            subscription_id=sub.id,
            event_type="PERIOD_EXTENDED",
            payload_json={
                "payment_id": str(pay.id),
                "period_days": pay.period_days,
                "new_period_end": to_utc_iso(sub.current_period_end),
            },
            actor_id=actor_user_id,
        )
    )
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="SUBSCRIPTION_RECONCILED_AND_EXTENDED",
        entity_type="subscription",
        entity_id=sub.id,
        metadata={
            "payment_id": str(pay.id),
            "period_days": pay.period_days,
            "new_period_end": to_utc_iso(sub.current_period_end),
        },
    )
    await session.flush()
    return pay, sub
