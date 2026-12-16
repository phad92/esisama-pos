import uuid
from typing import Any

from app.core.db import set_tenant_rls
from app.core.errors import AppError, AuthError, ConflictError, ForbiddenError, NotFoundError
from app.core.money import minor_to_decimal
from app.core.security import sha256_hex, verify_password, verify_pin_offline_scrypt
from app.core.time import utc_now
from app.modules.access.dependencies import (
    assert_subscription_allows_write,
    load_user_roles_and_permissions,
)
from app.modules.access.models import TenantMembership
from app.modules.audit.service import record_audit_event
from app.modules.identity.models import User
from app.modules.payments.models import (
    Payment,
    PaymentAllocation,
    PaymentEvent,
    PaymentReconciliation,
    WebhookDelivery,
)
from app.modules.payments.providers import get_payment_provider
from app.modules.sales.models import Sale
from app.modules.tenancy.models import TenantSettings
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

_ALLOWED_MOMO_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"confirmed", "failed", "timed_out"},
    "timed_out": {"confirmed", "failed"},
    "confirmed": {"reversed"},
    "failed": set(),
    "reversed": set(),
}


def mask_phone(phone: str) -> str:
    clean = phone.strip()
    if len(clean) <= 4:
        return "****"
    return f"{clean[:3]}****{clean[-3:]}"


def is_valid_transition(current: str, target: str) -> bool:
    return target in _ALLOWED_MOMO_TRANSITIONS.get(current, set())


def payment_allows_goods_release(payment: Payment) -> bool:
    return (
        payment.method == "CASH" or payment.status == "confirmed" or payment.goods_released_override
    )


async def transition_payment_status(
    session: AsyncSession,
    *,
    payment: Payment,
    target_status: str,
    source: str,
    provider_ref: str | None = None,
    payload: dict[str, Any] | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> tuple[bool, str]:
    """
    Apply a state machine transition to a locked Payment row.
    Returns (changed, outcome_label).
    """
    current = payment.status
    if current == target_status:
        session.add(
            PaymentEvent(
                tenant_id=payment.tenant_id,
                payment_id=payment.id,
                from_status=current,
                to_status=target_status,
                source=f"{source}_idempotent",
                provider_ref=provider_ref or payment.provider_ref,
                payload_json=payload or {},
            )
        )
        await session.flush()
        return False, "idempotent_noop"

    if not is_valid_transition(current, target_status):
        # Out-of-order / stale webhook (e.g. timed_out after confirmed): preserve current state
        session.add(
            PaymentEvent(
                tenant_id=payment.tenant_id,
                payment_id=payment.id,
                from_status=current,
                to_status=current,
                source=f"{source}_ignored_out_of_order",
                provider_ref=provider_ref or payment.provider_ref,
                payload_json={"rejected_target": target_status, **(payload or {})},
            )
        )
        await session.flush()
        return False, "ignored_out_of_order"

    now = utc_now()
    payment.status = target_status
    if provider_ref:
        payment.provider_ref = provider_ref
    if target_status == "confirmed" and payment.confirmed_at_utc is None:
        payment.confirmed_at_utc = now
    payment.updated_at_utc = now

    session.add(
        PaymentEvent(
            tenant_id=payment.tenant_id,
            payment_id=payment.id,
            from_status=current,
            to_status=target_status,
            source=source,
            provider_ref=payment.provider_ref,
            payload_json=payload or {},
        )
    )

    if target_status == "reversed":
        session.add(
            PaymentReconciliation(
                tenant_id=payment.tenant_id,
                payment_id=payment.id,
                reason="Confirmed Mobile Money tender reversed by provider",
                status="NEEDS_RECONCILIATION",
            )
        )
        await record_audit_event(
            session,
            tenant_id=payment.tenant_id,
            actor_user_id=actor_user_id,
            action="MOMO_PAYMENT_REVERSED",
            entity_type="payment",
            entity_id=payment.id,
            metadata={"from_status": current, "provider_ref": payment.provider_ref},
        )
    elif target_status == "timed_out":
        session.add(
            PaymentReconciliation(
                tenant_id=payment.tenant_id,
                payment_id=payment.id,
                reason="Mobile Money tender timed out awaiting final confirmation",
                status="NEEDS_RECONCILIATION",
            )
        )
    elif target_status == "confirmed":
        # Auto-reconcile open timeout reconciliations while leaving manual overrides intact
        open_timeout_recs = (
            (
                await session.execute(
                    select(PaymentReconciliation).where(
                        PaymentReconciliation.tenant_id == payment.tenant_id,
                        PaymentReconciliation.payment_id == payment.id,
                        PaymentReconciliation.status == "NEEDS_RECONCILIATION",
                        PaymentReconciliation.reason.like("%timed out%"),
                    )
                )
            )
            .scalars()
            .all()
        )
        for rec in open_timeout_recs:
            rec.status = "RECONCILED"
            rec.resolved_at = now
            rec.notes = "Auto-reconciled upon late provider confirmation"

    await session.flush()
    return True, "transitioned"


async def initiate_momo_payment(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    sale_id: uuid.UUID,
    payment_id: uuid.UUID,
    provider_id: str,
    amount_minor: int,
    currency: str,
    customer_phone: str,
    idempotency_key: str,
    actor_user_id: uuid.UUID | None = None,
) -> Payment:
    await assert_subscription_allows_write(session, tenant_id)
    existing = (
        await session.execute(
            select(Payment).where(
                Payment.tenant_id == tenant_id,
                Payment.idempotency_key == idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    sale = (
        await session.execute(select(Sale).where(Sale.id == sale_id, Sale.tenant_id == tenant_id))
    ).scalar_one_or_none()
    if not sale:
        raise NotFoundError("SALE_NOT_FOUND", "Sale not found for MoMo initiation.")

    provider = get_payment_provider(provider_id)
    res = await provider.initiate_collect(
        payment_id=str(payment_id),
        amount_minor=amount_minor,
        currency=currency,
        customer_phone=customer_phone,
        idempotency_key=idempotency_key,
    )

    amount_dec = minor_to_decimal(amount_minor)
    payment = Payment(
        id=payment_id,
        tenant_id=tenant_id,
        sale_id=sale_id,
        method="MOMO",
        provider=provider.provider_id,
        provider_ref=res.provider_ref,
        status=res.status,
        amount=amount_dec,
        received_amount=amount_dec,
        change_amount=minor_to_decimal(0),
        phone_masked=mask_phone(customer_phone),
        goods_released_override=False,
        idempotency_key=idempotency_key,
        initiated_at_utc=utc_now(),
    )
    session.add(payment)
    await session.flush()

    session.add(
        PaymentAllocation(
            tenant_id=tenant_id,
            payment_id=payment.id,
            sale_id=sale_id,
            amount=amount_dec,
        )
    )
    session.add(
        PaymentEvent(
            tenant_id=tenant_id,
            payment_id=payment.id,
            from_status=None,
            to_status=res.status,
            source="terminal",
            provider_ref=res.provider_ref,
            payload_json=res.raw_response,
        )
    )
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="MOMO_INITIATED",
        entity_type="payment",
        entity_id=payment.id,
        metadata={"provider": provider.provider_id, "provider_ref": res.provider_ref},
    )
    await session.flush()
    return payment


async def poll_momo_status(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    payment_id: uuid.UUID,
) -> Payment:
    payment = (
        await session.execute(
            select(Payment)
            .where(Payment.id == payment_id, Payment.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not payment:
        raise NotFoundError("PAYMENT_NOT_FOUND", "Payment not found.")

    if (
        payment.method == "MOMO"
        and payment.provider
        and payment.provider_ref
        and payment.status in ("pending", "timed_out")
    ):
        provider = get_payment_provider(payment.provider)
        status_res = await provider.verify_status(provider_ref=payment.provider_ref)
        if status_res.status != payment.status:
            await transition_payment_status(
                session,
                payment=payment,
                target_status=status_res.status,
                source="poll",
                provider_ref=status_res.provider_ref,
                payload=status_res.raw_response,
            )
    return payment


async def supervisor_override_momo(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    payment_id: uuid.UUID,
    supervisor_user_id: uuid.UUID,
    supervisor_pin_or_token: str,
    override_reason: str,
    actor_user_id: uuid.UUID,
) -> Payment:
    await assert_subscription_allows_write(session, tenant_id)
    reason_clean = override_reason.strip()
    if not reason_clean:
        raise AppError(
            "OVERRIDE_REASON_REQUIRED", "A non-empty override_reason is required.", status_code=422
        )

    settings_row = (
        await session.execute(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    ).scalar_one_or_none()
    if settings_row and not settings_row.allow_momo_supervisor_override:
        raise ForbiddenError(
            "OVERRIDE_DISABLED",
            "Mobile Money supervisor override is disabled for this tenant.",
        )

    sup_user = (
        await session.execute(select(User).where(User.id == supervisor_user_id))
    ).scalar_one_or_none()
    sup_membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == supervisor_user_id,
                TenantMembership.status == "active",
            )
        )
    ).scalar_one_or_none()
    if not sup_user or not sup_user.is_active or not sup_membership:
        raise AuthError("SUPERVISOR_NOT_FOUND", "Active supervisor membership not found.")

    roles, perms = await load_user_roles_and_permissions(session, sup_membership.id)
    if "owner" not in roles and "admin" not in roles and "momo:override" not in perms:
        raise ForbiddenError(
            "FORBIDDEN_MISSING_PERMISSION",
            "Designated supervisor lacks momo:override permission.",
        )

    pin_ok = (
        sup_membership.pin_hash is not None
        and sup_membership.pin_salt is not None
        and verify_pin_offline_scrypt(
            supervisor_pin_or_token, sup_membership.pin_salt, sup_membership.pin_hash
        )
    )
    pwd_ok = verify_password(sup_user.password_hash, supervisor_pin_or_token)
    if not (pin_ok or pwd_ok):
        raise AuthError("SUPERVISOR_AUTH_FAILED", "Invalid supervisor PIN or password.")

    payment = (
        await session.execute(
            select(Payment)
            .where(Payment.id == payment_id, Payment.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not payment:
        raise NotFoundError("PAYMENT_NOT_FOUND", "Payment not found.")
    if payment.method != "MOMO":
        raise ConflictError(
            "NOT_MOMO_PAYMENT", "Supervisor override applies only to MoMo payments."
        )

    payment.goods_released_override = True
    payment.override_by = supervisor_user_id
    payment.override_reason = reason_clean
    payment.updated_at_utc = utc_now()

    session.add(
        PaymentEvent(
            tenant_id=tenant_id,
            payment_id=payment.id,
            from_status=payment.status,
            to_status=payment.status,
            source="supervisor_override",
            provider_ref=payment.provider_ref,
            payload_json={
                "supervisor_user_id": str(supervisor_user_id),
                "override_reason": reason_clean,
            },
        )
    )
    session.add(
        PaymentReconciliation(
            tenant_id=tenant_id,
            payment_id=payment.id,
            reason=f"Supervisor goods-release override before confirmation: {reason_clean}",
            status="NEEDS_RECONCILIATION",
        )
    )
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="MOMO_SUPERVISOR_OVERRIDE",
        entity_type="payment",
        entity_id=payment.id,
        metadata={
            "supervisor_user_id": str(supervisor_user_id),
            "override_reason": reason_clean,
            "payment_status": payment.status,
        },
    )
    await session.flush()
    return payment


async def process_momo_webhook(
    session: AsyncSession,
    *,
    provider_id: str,
    raw_body: bytes,
    headers: dict[str, str],
) -> dict[str, object]:
    """Verify signature, deduplicate delivery, transition payment idempotently."""
    provider = get_payment_provider(provider_id)
    payload_hash = sha256_hex(raw_body.decode("utf-8", errors="replace"))

    if not provider.verify_webhook_signature(raw_body=raw_body, headers=headers):
        raise AuthError("WEBHOOK_INVALID_SIGNATURE", "Invalid webhook signature.")

    event = provider.parse_webhook_event(raw_body=raw_body)
    existing_delivery = (
        await session.execute(
            select(WebhookDelivery).where(
                WebhookDelivery.provider == provider.provider_id,
                WebhookDelivery.external_event_id == event.external_event_id,
            )
        )
    ).scalar_one_or_none()
    if existing_delivery is not None:
        return {
            "duplicate": True,
            "external_event_id": event.external_event_id,
            "status": existing_delivery.processed_status,
        }

    resolved = (
        await session.execute(
            text("SELECT payment_id, tenant_id FROM resolve_payment_tenant(:prov, :pref)"),
            {"prov": provider.provider_id, "pref": event.provider_ref},
        )
    ).first()
    if resolved is None:
        raise NotFoundError("PAYMENT_NOT_FOUND", "Payment for webhook provider_ref not found.")

    payment_id = uuid.UUID(str(resolved.payment_id))
    tenant_id = uuid.UUID(str(resolved.tenant_id))
    await set_tenant_rls(session, tenant_id)

    payment = (
        await session.execute(
            select(Payment)
            .where(Payment.id == payment_id, Payment.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one()

    changed, outcome = await transition_payment_status(
        session,
        payment=payment,
        target_status=event.status,
        source="webhook",
        provider_ref=event.provider_ref,
        payload=event.raw_payload,
    )

    delivery = WebhookDelivery(
        provider=provider.provider_id,
        external_event_id=event.external_event_id,
        tenant_id=tenant_id,
        signature_valid=True,
        payload_hash=payload_hash,
        processed_status=outcome,
    )
    session.add(delivery)
    await session.flush()

    return {
        "duplicate": False,
        "external_event_id": event.external_event_id,
        "payment_id": str(payment.id),
        "payment_status": payment.status,
        "transitioned": changed,
        "outcome": outcome,
    }
