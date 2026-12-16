from decimal import Decimal

import pytest
from app.core.uuidv7 import uuid7
from app.modules.audit.models import AuditEvent
from app.modules.inventory.models import StockBalance
from app.modules.payments.models import Payment
from app.modules.sales.models import Sale
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import create_tenant_fixture


@pytest.mark.asyncio
async def test_sale_idempotency_and_collision_protection(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="idem-mart",
        name="Idem Mart",
        branch_code="IDM01",
        term_code="T01",
        admin_email="admin@idem.test",
        cashier_email="cashier@idem.test",
    )
    login_resp = await client.post(
        "/auth/login",
        json={"email": t["admin_email"], "password": "AdminPass!2026"},
    )
    headers = {"Authorization": f"Bearer {login_resp.json()['data']['access_token']}"}

    shift_resp = await client.post(
        "/shifts/open",
        headers=headers,
        json={"terminal_id": str(t["terminal_id"]), "opening_float": "200.00"},
    )
    shift_id = shift_resp.json()["data"]["shift_id"]

    sale_id = str(uuid7())
    idem_key = str(uuid7())
    sale_body = {
        "sale_id": sale_id,
        "terminal_id": str(t["terminal_id"]),
        "shift_id": shift_id,
        "cashier_id": str(t["admin_id"]),
        "prices_include_tax": True,
        "items": [{"variant_id": str(t["variant_id"]), "quantity": 2, "unit_price_minor": 1200}],
        "payments": [
            {"method": "CASH", "amount_minor": 2400, "received_minor": 3000, "change_minor": 600}
        ],
    }

    r1 = await client.post(
        "/sales", headers={**headers, "Idempotency-Key": idem_key}, json=sale_body
    )
    assert r1.status_code == 201, r1.text
    d1 = r1.json()["data"]
    assert d1["receipt_number"].startswith("IDM01-T01-")
    assert d1["total_minor"] == 2400
    assert d1["vat_minor"] == 300
    assert d1["nhil_minor"] == 50
    assert d1["getfund_minor"] == 50
    assert d1["net_minor"] == 2000
    assert d1["is_simulation"] is True

    # Identical retry returns exact same result and creates zero duplicate sales/payments/movements
    r2 = await client.post(
        "/sales", headers={**headers, "Idempotency-Key": idem_key}, json=sale_body
    )
    assert r2.status_code == 201
    assert r2.json()["data"]["sale_id"] == sale_id

    sale_cnt = (
        await db_session.execute(
            select(func.count(Sale.id)).where(Sale.tenant_id == t["tenant_id"])
        )
    ).scalar_one()
    pay_cnt = (
        await db_session.execute(
            select(func.count(Payment.id)).where(Payment.tenant_id == t["tenant_id"])
        )
    ).scalar_one()
    assert sale_cnt == 1
    assert pay_cnt == 1

    # Reusing Idempotency-Key with a DIFFERENT payload -> 409 Conflict
    mutated = {
        **sale_body,
        "items": [{"variant_id": str(t["variant_id"]), "quantity": 3, "unit_price_minor": 1200}],
    }
    r3 = await client.post("/sales", headers={**headers, "Idempotency-Key": idem_key}, json=mutated)
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "ID_COLLISION_OR_TENANT_MISMATCH"


@pytest.mark.asyncio
async def test_partial_return_void_immutability_and_shift_cashup(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="ret-mart",
        name="Return Mart",
        branch_code="RET01",
        term_code="T01",
        admin_email="admin@ret.test",
        cashier_email="cashier@ret.test",
    )
    login_resp = await client.post(
        "/auth/login",
        json={"email": t["admin_email"], "password": "AdminPass!2026"},
    )
    headers = {"Authorization": f"Bearer {login_resp.json()['data']['access_token']}"}

    shift_resp = await client.post(
        "/shifts/open",
        headers=headers,
        json={"terminal_id": str(t["terminal_id"]), "opening_float": "100.00"},
    )
    shift_id = shift_resp.json()["data"]["shift_id"]

    # Sale 1 (qty 3 @ GHS 12.00 = GHS 36.00) -> will be partially returned
    s1_resp = await client.post(
        "/sales",
        headers={**headers, "Idempotency-Key": str(uuid7())},
        json={
            "terminal_id": str(t["terminal_id"]),
            "shift_id": shift_id,
            "cashier_id": str(t["admin_id"]),
            "items": [
                {"variant_id": str(t["variant_id"]), "quantity": 3, "unit_price_minor": 1200}
            ],
            "payments": [{"method": "CASH", "amount_minor": 3600, "received_minor": 3600}],
        },
    )
    assert s1_resp.status_code == 201
    s1_id = s1_resp.json()["data"]["sale_id"]

    s1_detail = (await client.get(f"/sales/{s1_id}", headers=headers)).json()["data"]
    sale_item_id = s1_detail["items"][0]["id"]

    # Partial return of 1 unit
    ret_resp = await client.post(
        f"/sales/{s1_id}/returns",
        headers=headers,
        json={
            "reason": "Damaged seal",
            "refund_method": "CASH",
            "items": [{"sale_item_id": sale_item_id, "quantity": 1, "restock": True}],
        },
    )
    assert ret_resp.status_code == 201, ret_resp.text
    ret_data = ret_resp.json()["data"]
    assert ret_data["credit_note_number"].startswith("CN-RET01-T01-")
    assert ret_data["total_refund_minor"] == 1200
    assert ret_data["sale_status"] == "PARTIALLY_RETURNED"

    # Original sale totals remain immutable (3600)
    s1_after = (await client.get(f"/sales/{s1_id}", headers=headers)).json()["data"]
    assert s1_after["total_minor"] == 3600
    assert s1_after["status"] == "PARTIALLY_RETURNED"

    # Over-return (3 more when only 2 left) is rejected (409)
    bad_ret = await client.post(
        f"/sales/{s1_id}/returns",
        headers=headers,
        json={
            "reason": "Excess qty",
            "items": [{"sale_item_id": sale_item_id, "quantity": 3, "restock": True}],
        },
    )
    assert bad_ret.status_code == 409

    # Sale 2 (qty 2 @ GHS 12.00) -> will be voided
    s2_resp = await client.post(
        "/sales",
        headers={**headers, "Idempotency-Key": str(uuid7())},
        json={
            "terminal_id": str(t["terminal_id"]),
            "shift_id": shift_id,
            "cashier_id": str(t["admin_id"]),
            "items": [
                {"variant_id": str(t["variant_id"]), "quantity": 2, "unit_price_minor": 1200}
            ],
            "payments": [{"method": "CASH", "amount_minor": 2400, "received_minor": 2400}],
        },
    )
    assert s2_resp.status_code == 201
    s2_id = s2_resp.json()["data"]["sale_id"]

    void_resp = await client.post(
        f"/sales/{s2_id}/void",
        headers=headers,
        json={"reason": "Cashier mis-ring"},
    )
    assert void_resp.status_code == 200
    assert void_resp.json()["data"]["status"] == "VOIDED"

    # Double void rejected
    void_again = await client.post(
        f"/sales/{s2_id}/void",
        headers=headers,
        json={"reason": "Retry void"},
    )
    assert void_again.status_code == 409

    # Stock balance: 10 initial - 3 (s1) + 1 (return) - 2 (s2) + 2 (void) = 8
    bal = (
        await db_session.execute(
            select(StockBalance).where(
                StockBalance.tenant_id == t["tenant_id"],
                StockBalance.variant_id == t["variant_id"],
            )
        )
    ).scalar_one()
    assert Decimal(bal.quantity_on_hand) == Decimal("8.000")

    # Cash movement PAID_OUT 10.00 + close shift:
    # Expected cash = 100.00 opening + 36.00 (s1) - 12.00 (refund) - 10.00 (paid out) = 114.00
    mv_resp = await client.post(
        f"/shifts/{shift_id}/cash-movements",
        headers=headers,
        json={"movement_type": "PAID_OUT", "amount": "10.00", "reason": "Courier fee"},
    )
    assert mv_resp.status_code == 201

    close_resp = await client.post(
        f"/shifts/{shift_id}/close",
        headers=headers,
        json={"closing_cash": "114.00"},
    )
    assert close_resp.status_code == 200
    assert Decimal(close_resp.json()["data"]["expected_cash"]) == Decimal("114.00")
    assert Decimal(close_resp.json()["data"]["variance"]) == Decimal("0.00")

    # Audit trail records SALE_RETURN_CREATED and SALE_VOIDED
    audits = (
        (
            await db_session.execute(
                select(AuditEvent.action).where(AuditEvent.tenant_id == t["tenant_id"])
            )
        )
        .scalars()
        .all()
    )
    assert "SALE_RETURN_CREATED" in audits
    assert "SALE_VOIDED" in audits
