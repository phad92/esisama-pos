import json

import pytest
from app.core.config import get_settings
from app.core.uuidv7 import uuid7
from app.modules.audit.models import AuditEvent
from app.modules.payments.models import (
    PaymentAllocation,
    PaymentReconciliation,
)
from app.modules.payments.providers import SimulatorPaymentProvider
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import create_tenant_fixture


def _signed_webhook(provider_ref: str, status: str, event_id: str) -> tuple[bytes, dict[str, str]]:
    payload = {
        "event_id": event_id,
        "provider_ref": provider_ref,
        "status": status,
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = SimulatorPaymentProvider.sign_payload(raw, get_settings().momo_webhook_secret)
    return raw, {"Content-Type": "application/json", "X-Esisama-Signature": sig}


@pytest.mark.asyncio
async def test_momo_state_machine_timeout_late_confirm_and_duplicate_webhooks(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="momo-mart",
        name="MoMo Mart",
        branch_code="MOMO1",
        term_code="T01",
        admin_email="admin@momo.test",
        cashier_email="cashier@momo.test",
    )
    login_resp = await client.post(
        "/auth/login",
        json={"email": t["admin_email"], "password": "AdminPass!2026"},
    )
    headers = {"Authorization": f"Bearer {login_resp.json()['data']['access_token']}"}
    shift_id = (
        await client.post(
            "/shifts/open",
            headers=headers,
            json={"terminal_id": str(t["terminal_id"]), "opening_float": "0.00"},
        )
    ).json()["data"]["shift_id"]

    # Create sale with pending MoMo payment
    sale_id = str(uuid7())
    payment_id = str(uuid7())
    sale_resp = await client.post(
        "/sales",
        headers={**headers, "Idempotency-Key": str(uuid7())},
        json={
            "sale_id": sale_id,
            "terminal_id": str(t["terminal_id"]),
            "shift_id": shift_id,
            "cashier_id": str(t["admin_id"]),
            "items": [
                {"variant_id": str(t["variant_id"]), "quantity": 1, "unit_price_minor": 1200}
            ],
            "payments": [
                {
                    "payment_id": payment_id,
                    "method": "MOMO",
                    "provider": "simulator",
                    "provider_ref": "SIM-TEST-001",
                    "status": "pending",
                    "amount_minor": 1200,
                    "customer_phone": "0244123456",
                }
            ],
        },
    )
    assert sale_resp.status_code == 201
    assert sale_resp.json()["data"]["goods_released_allowed"] is False

    # Strict confirmation gate blocks goods release while pending
    rel_blocked = await client.post(f"/sales/{sale_id}/release", headers=headers)
    assert rel_blocked.status_code == 403
    assert rel_blocked.json()["error"]["code"] == "MOMO_NOT_CONFIRMED"

    # Invalid webhook signature -> 401
    bad_wh = await client.post(
        "/webhooks/momo/simulator",
        content=b'{"event_id":"evt-bad","provider_ref":"SIM-TEST-001","status":"confirmed"}',
        headers={"Content-Type": "application/json", "X-Esisama-Signature": "deadbeef"},
    )
    assert bad_wh.status_code == 401

    # 1. Timeout webhook: pending -> timed_out (goods still blocked!)
    raw_to, h_to = _signed_webhook("SIM-TEST-001", "timed_out", "evt-timeout-1")
    wh_to = await client.post("/webhooks/momo/simulator", content=raw_to, headers=h_to)
    assert wh_to.status_code == 200
    assert wh_to.json()["data"]["payment_status"] == "timed_out"

    rel_still_blocked = await client.post(f"/sales/{sale_id}/release", headers=headers)
    assert rel_still_blocked.status_code == 403

    # 2. Late confirmation webhook: timed_out -> confirmed
    raw_ok, h_ok = _signed_webhook("SIM-TEST-001", "confirmed", "evt-confirm-1")
    for attempt in range(3):
        wh_ok = await client.post("/webhooks/momo/simulator", content=raw_ok, headers=h_ok)
        assert wh_ok.status_code == 200
        assert wh_ok.json()["data"]["duplicate"] is (attempt > 0)

    # Goods release now succeeds!
    rel_ok = await client.post(f"/sales/{sale_id}/release", headers=headers)
    assert rel_ok.status_code == 200
    assert rel_ok.json()["data"]["goods_released_allowed"] is True

    # Verify zero duplicate payment allocations
    alloc_cnt = (
        await db_session.execute(
            select(func.count(PaymentAllocation.id)).where(
                PaymentAllocation.tenant_id == t["tenant_id"]
            )
        )
    ).scalar_one()
    assert alloc_cnt == 1

    # 3. Stale out-of-order timed_out webhook with new event_id must NOT downgrade confirmed
    raw_stale, h_stale = _signed_webhook("SIM-TEST-001", "timed_out", "evt-stale-timeout")
    wh_stale = await client.post("/webhooks/momo/simulator", content=raw_stale, headers=h_stale)
    assert wh_stale.status_code == 200
    assert wh_stale.json()["data"]["outcome"] == "ignored_out_of_order"
    assert wh_stale.json()["data"]["payment_status"] == "confirmed"

    # 4. Reversal webhook: confirmed -> reversed + opens NEEDS_RECONCILIATION
    raw_rev, h_rev = _signed_webhook("SIM-TEST-001", "reversed", "evt-rev-1")
    wh_rev = await client.post("/webhooks/momo/simulator", content=raw_rev, headers=h_rev)
    assert wh_rev.status_code == 200
    assert wh_rev.json()["data"]["payment_status"] == "reversed"

    recs = (
        (
            await db_session.execute(
                select(PaymentReconciliation).where(
                    PaymentReconciliation.tenant_id == t["tenant_id"],
                    PaymentReconciliation.status == "NEEDS_RECONCILIATION",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(recs) >= 1


@pytest.mark.asyncio
async def test_momo_supervisor_override_audit_and_reconciliation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="ovr-mart",
        name="Override Mart",
        branch_code="OVR01",
        term_code="T01",
        admin_email="admin@ovr.test",
        cashier_email="cashier@ovr.test",
    )
    c_login = await client.post(
        "/auth/login",
        json={"email": t["cashier_email"], "password": "CashierPass!2026"},
    )
    c_headers = {"Authorization": f"Bearer {c_login.json()['data']['access_token']}"}

    a_login = await client.post(
        "/auth/login",
        json={"email": t["admin_email"], "password": "AdminPass!2026"},
    )
    a_headers = {"Authorization": f"Bearer {a_login.json()['data']['access_token']}"}

    shift_id = (
        await client.post(
            "/shifts/open",
            headers=c_headers,
            json={"terminal_id": str(t["terminal_id"]), "opening_float": "0.00"},
        )
    ).json()["data"]["shift_id"]

    sale_id = str(uuid7())
    await client.post(
        "/sales",
        headers={**c_headers, "Idempotency-Key": str(uuid7())},
        json={
            "sale_id": sale_id,
            "terminal_id": str(t["terminal_id"]),
            "shift_id": shift_id,
            "cashier_id": str(t["cashier_id"]),
            "items": [
                {"variant_id": str(t["variant_id"]), "quantity": 1, "unit_price_minor": 1200}
            ],
            "payments": [],
        },
    )

    pay_id = str(uuid7())
    init_resp = await client.post(
        "/payments/momo/initiate",
        headers={**c_headers, "Idempotency-Key": str(uuid7())},
        json={
            "sale_id": sale_id,
            "payment_id": pay_id,
            "provider": "simulator",
            "amount_minor": 1200,
            "currency": "GHS",
            "customer_phone": "0244000111",
        },
    )
    assert init_resp.status_code == 201
    assert init_resp.json()["data"]["status"] == "pending"

    # Cashier trying to override using their own PIN lacks momo:override -> 403
    bad_ovr = await client.post(
        f"/payments/{pay_id}/supervisor-override",
        headers=c_headers,
        json={
            "supervisor_user_id": str(t["cashier_id"]),
            "supervisor_pin_or_token": "1234",
            "override_reason": "Self override attempt",
        },
    )
    assert bad_ovr.status_code == 403

    # Supervisor/owner override with valid PIN succeeds and records audit + reconciliation
    ok_ovr = await client.post(
        f"/payments/{pay_id}/supervisor-override",
        headers=c_headers,
        json={
            "supervisor_user_id": str(t["admin_id"]),
            "supervisor_pin_or_token": "9999",
            "override_reason": "Customer showed MTN MoMo SMS TXN-88219",
        },
    )
    assert ok_ovr.status_code == 200
    assert ok_ovr.json()["data"]["goods_released_allowed"] is True
    assert ok_ovr.json()["data"]["goods_released_override"] is True

    # Now goods release passes
    rel_ok = await client.post(f"/sales/{sale_id}/release", headers=c_headers)
    assert rel_ok.status_code == 200

    # Audit event & reconciliation record exist
    audits = (
        (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == t["tenant_id"],
                    AuditEvent.action == "MOMO_SUPERVISOR_OVERRIDE",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) == 1

    recs = (await client.get("/payments/reconciliations", headers=a_headers)).json()["data"]
    assert len(recs) == 1
    assert recs[0]["status"] == "NEEDS_RECONCILIATION"

    # Enriched GET /payments & POST /payments/{id}/reconcile
    pay_list = (await client.get("/payments?override_only=true", headers=a_headers)).json()["data"]
    assert len(pay_list) == 1
    assert pay_list[0]["id"] == pay_id
    assert pay_list[0]["reconciliation_status"] == "NEEDS_RECONCILIATION"
    assert pay_list[0]["override_by_name"] is not None

    rec_resp = await client.post(
        f"/payments/{pay_id}/reconcile",
        headers=a_headers,
        json={"status": "RECONCILED", "notes": "Verified MTN MoMo settlement"},
    )
    assert rec_resp.status_code == 200
    assert rec_resp.json()["data"]["reconciliation_status"] == "RECONCILED"
