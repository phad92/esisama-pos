from decimal import Decimal

import pytest
from app.core.security import verify_entitlement_signature
from app.core.time import to_utc_iso, utc_now
from app.core.uuidv7 import uuid7
from app.modules.inventory.models import StockBalance
from app.modules.inventory.service import verify_ledger_sum_matches_balance
from app.modules.synchronisation.models import SyncConflict
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import create_tenant_fixture


@pytest.mark.asyncio
async def test_negative_stock_oversell_flagging_and_restock_clearance(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="stock-mart",
        name="Stock Mart",
        branch_code="STK01",
        term_code="T01",
        admin_email="admin@stock.test",
        cashier_email="cashier@stock.test",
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

    # Initial stock is 10. Sell 12 -> negative stock (-2) allowed with oversell warning & alert!
    sale_resp = await client.post(
        "/sales",
        headers={**headers, "Idempotency-Key": str(uuid7())},
        json={
            "terminal_id": str(t["terminal_id"]),
            "shift_id": shift_id,
            "cashier_id": str(t["admin_id"]),
            "items": [
                {"variant_id": str(t["variant_id"]), "quantity": 12, "unit_price_minor": 1200}
            ],
            "payments": [{"method": "CASH", "amount_minor": 14400, "received_minor": 14400}],
        },
    )
    assert sale_resp.status_code == 201
    sale_data = sale_resp.json()["data"]
    assert sale_data["oversell_warning"] is True

    bal = (
        await db_session.execute(
            select(StockBalance).where(
                StockBalance.tenant_id == t["tenant_id"],
                StockBalance.variant_id == t["variant_id"],
            )
        )
    ).scalar_one()
    assert Decimal(bal.quantity_on_hand) == Decimal("-2.000")
    assert bal.negative_flag is True

    alerts = (await client.get("/inventory/alerts?status=OPEN", headers=headers)).json()["data"]
    assert len(alerts) == 1
    assert alerts[0]["alert_type"] == "OVERSELL"

    ledger_sum, bal_qty = await verify_ledger_sum_matches_balance(
        db_session,
        tenant_id=t["tenant_id"],
        branch_id=t["branch_id"],
        variant_id=t["variant_id"],
    )
    assert ledger_sum == bal_qty == Decimal("-2.000")

    # Restock +5 -> balance = +3, negative_flag cleared!
    adj_resp = await client.post(
        "/inventory/movements",
        headers=headers,
        json={
            "branch_id": str(t["branch_id"]),
            "variant_id": str(t["variant_id"]),
            "movement_type": "RESTOCK",
            "quantity_delta": "5.000",
            "reason_code": "STOCK_COUNT_RECONCILIATION",
            "notes": "Found 5 units in backroom",
        },
    )
    assert adj_resp.status_code == 201
    assert Decimal(adj_resp.json()["data"]["quantity_on_hand"]) == Decimal("3.000")
    assert adj_resp.json()["data"]["negative_flag"] is False

    # Manager resolves alert
    res_alert = await client.post(
        f"/inventory/alerts/{alerts[0]['id']}/resolve",
        headers=headers,
        json={"status": "RESOLVED"},
    )
    assert res_alert.status_code == 200
    assert res_alert.json()["data"]["status"] == "RESOLVED"


@pytest.mark.asyncio
async def test_sync_bootstrap_changes_push_idempotency_and_quarantine_retry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="sync-mart",
        name="Sync Mart",
        branch_code="SYN01",
        term_code="T01",
        admin_email="admin@sync.test",
        cashier_email="cashier@sync.test",
    )
    term_headers = {
        "X-Esisama-Terminal-Id": str(t["terminal_id"]),
        "X-Esisama-Terminal-Secret": str(t["terminal_secret"]),
        "X-Esisama-Client-Version": "1.0.0",
        "X-Esisama-Schema-Version": "1",
    }

    # 1. Bootstrap sync returns catalogue, cashiers, tax configs, and Ed25519 entitlement snapshot
    boot = await client.get("/sync/bootstrap", headers=term_headers)
    assert boot.status_code == 200, boot.text
    b_data = boot.json()["data"]
    assert b_data["branch"]["register_id"] == str(t["register_id"])
    assert len(b_data["products"]) == 1
    assert len(b_data["cashiers"]) == 2
    assert b_data["cashiers"][0]["offline_verifier"].startswith("scrypt-v1:")
    snap = b_data["entitlement_snapshot"]
    assert verify_entitlement_signature(snap["payload"], snap["signature_b64"]) is True
    cursor_1 = b_data["pagination"]["next_cursor"]

    # 2. Push batch: SHIFT_OPENED + SALE_COMPLETED (100p mismatch) + poison-pill QUARANTINED
    shift_id = str(uuid7())
    sale_id = str(uuid7())
    poison_op_id = str(uuid7())
    now_iso = to_utc_iso(utc_now())

    push_body = {
        "terminal_id": str(t["terminal_id"]),
        "client_time_utc": now_iso,
        "operations": [
            {
                "operation_id": str(uuid7()),
                "idempotency_key": str(uuid7()),
                "event_type": "SHIFT_OPENED",
                "event_schema_version": 1,
                "occurred_at_utc": now_iso,
                "payload": {
                    "shift_id": shift_id,
                    "cashier_id": str(t["cashier_id"]),
                    "opening_float": "50.00",
                },
            },
            {
                "operation_id": str(uuid7()),
                "idempotency_key": str(uuid7()),
                "event_type": "SALE_COMPLETED",
                "event_schema_version": 1,
                "occurred_at_utc": now_iso,
                "payload": {
                    "sale_id": sale_id,
                    "branch_id": str(t["branch_id"]),
                    "register_id": str(t["register_id"]),
                    "shift_id": shift_id,
                    "cashier_id": str(t["cashier_id"]),
                    "receipt_number": "SYN01-T01-20261211-0001",
                    "terminal_seq": 1,
                    "prev_hash": "0" * 64,
                    "row_hash": "a" * 64,
                    "tax_configuration_id": str(t["tax_config_id"]),
                    "prices_include_tax": True,
                    "subtotal_minor": 1200,
                    "discount_minor": 0,
                    "net_minor": 1000,
                    "nhil_minor": 25,
                    "getfund_minor": 25,
                    "vat_minor": 150,
                    "total_minor": 1300,  # deliberate 100p mismatch vs 1200
                    "items": [
                        {
                            "sale_item_id": str(uuid7()),
                            "line_index": 0,
                            "variant_id": str(t["variant_id"]),
                            "quantity": 1,
                            "unit_price_minor": 1200,
                        }
                    ],
                    "payments": [
                        {"payment_id": str(uuid7()), "method": "CASH", "amount_minor": 1300}
                    ],
                },
            },
            {
                "operation_id": poison_op_id,
                "idempotency_key": str(uuid7()),
                "event_type": "UNKNOWN_BAD_EVENT",
                "event_schema_version": 1,
                "occurred_at_utc": now_iso,
                "payload": {"broken": True},
            },
        ],
    }

    push_r1 = await client.post(
        "/sync/push",
        headers={**term_headers, "Idempotency-Key": str(uuid7())},
        json=push_body,
    )
    assert push_r1.status_code == 200, push_r1.text
    res_list = push_r1.json()["data"]["results"]
    assert res_list[0]["status"] == "ACCEPTED"
    assert res_list[1]["status"] == "ACCEPTED"
    assert res_list[1]["conflicts"][0]["type"] == "TOTAL_MISMATCH"
    assert res_list[2]["status"] == "QUARANTINED"

    # Verify TOTAL_MISMATCH conflict was persisted without altering terminal total (1300)
    conflicts = (
        (
            await db_session.execute(
                select(SyncConflict).where(SyncConflict.tenant_id == t["tenant_id"])
            )
        )
        .scalars()
        .all()
    )
    assert len(conflicts) == 1
    assert conflicts[0].conflict_type == "TOTAL_MISMATCH"

    # Re-sending individual operations with a new batch key yields DUPLICATE for accepted items
    replay_body = {
        "terminal_id": str(t["terminal_id"]),
        "client_time_utc": now_iso,
        "operations": [push_body["operations"][1]],
    }
    push_r2 = await client.post(
        "/sync/push",
        headers={**term_headers, "Idempotency-Key": str(uuid7())},
        json=replay_body,
    )
    assert push_r2.status_code == 200
    assert push_r2.json()["data"]["results"][0]["status"] == "DUPLICATE"
    assert push_r2.json()["data"]["results"][0]["already_existed"] is True

    # 3. Quarantine list & manual retry preserves attempt history
    q_list = (await client.get("/sync/quarantine", headers=term_headers)).json()["data"]
    assert len(q_list) == 1
    assert q_list[0]["attempt_count"] == 1
    assert q_list[0]["terminal_code"] == "T01"
    assert q_list[0]["payload_json"]["payload"] == {"broken": True}

    retry_resp = await client.post(f"/sync/quarantine/{poison_op_id}/retry", headers=term_headers)
    assert retry_resp.status_code == 200
    r_data = retry_resp.json()["data"]
    assert r_data["status"] == "QUARANTINED"
    assert r_data["attempt_count"] == 2
    assert len(r_data["attempt_history"]) == 2

    # 4. Revoke cashier & verify /sync/changes propagates revocation immediately
    a_token = (
        await client.post(
            "/auth/login",
            json={"email": t["admin_email"], "password": "AdminPass!2026"},
        )
    ).json()["data"]["access_token"]
    rev_resp = await client.patch(
        f"/users/{t['cashier_id']}",
        headers={"Authorization": f"Bearer {a_token}"},
        json={"status": "revoked"},
    )
    assert rev_resp.status_code == 200

    changes = (await client.get(f"/sync/changes?cursor={cursor_1}", headers=term_headers)).json()[
        "data"
    ]
    revoked_cashiers = [c for c in changes["cashiers"] if c["user_id"] == str(t["cashier_id"])]
    assert len(revoked_cashiers) == 1
    assert revoked_cashiers[0]["status"] == "revoked"
    assert str(t["cashier_id"]) in changes["entitlement_snapshot"]["payload"]["revoked_user_ids"]

    # 5. Compatibility 426: old client blocked on bootstrap, STILL allowed to drain sync/push!
    old_headers = {**term_headers, "X-Esisama-Client-Version": "0.1.0"}
    old_boot = await client.get("/sync/bootstrap", headers=old_headers)
    assert old_boot.status_code == 426
    old_push = await client.post(
        "/sync/push",
        headers={**old_headers, "Idempotency-Key": str(uuid7())},
        json=replay_body,
    )
    assert old_push.status_code == 200

    # 6. Sync devices, conflicts enrichment, and stream_name ack alias
    a_headers = {"Authorization": f"Bearer {a_token}"}
    dev_resp = await client.get("/sync/devices", headers=a_headers)
    assert dev_resp.status_code == 200
    devs = dev_resp.json()["data"]
    assert len(devs) >= 1
    assert devs[0]["terminal_code"] == "T01"
    assert devs[0]["branch_code"] == "SYN01"
    assert devs[0]["compatibility_status"] in ("SUPPORTED", "UPGRADE_RECOMMENDED", "UNSUPPORTED")

    conf_resp = await client.get("/sync/conflicts", headers=a_headers)
    assert conf_resp.status_code == 200
    assert conf_resp.json()["data"][0]["terminal_code"] == "T01"

    ack_resp = await client.post(
        "/sync/ack",
        headers=term_headers,
        json={"stream_name": "changes", "cursor": cursor_1},
    )
    assert ack_resp.status_code == 200
    assert ack_resp.json()["data"]["stream"] == "changes"


@pytest.mark.asyncio
async def test_sync_push_minor_unit_shifts_and_catalogue_barcodes_prices(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="cat-sync-mart",
        name="Cat Sync Mart",
        branch_code="CS01",
        term_code="T01",
        admin_email="admin@catsync.test",
        cashier_email="cashier@catsync.test",
    )
    a_login = await client.post(
        "/auth/login",
        json={"email": t["admin_email"], "password": "AdminPass!2026"},
    )
    a_headers = {"Authorization": f"Bearer {a_login.json()['data']['access_token']}"}
    term_headers = {
        "X-Esisama-Terminal-Id": str(t["terminal_id"]),
        "X-Esisama-Terminal-Secret": str(t["terminal_secret"]),
        "X-Esisama-Client-Version": "1.0.0",
        "X-Esisama-Schema-Version": "1",
    }

    # Minor-unit sync push for shift open, cash movement, and shift close (cashier_id fallback)
    shift_id = str(uuid7())
    now_iso = to_utc_iso(utc_now())
    push_resp = await client.post(
        "/sync/push",
        headers={**term_headers, "Idempotency-Key": str(uuid7())},
        json={
            "terminal_id": str(t["terminal_id"]),
            "client_time_utc": now_iso,
            "operations": [
                {
                    "operation_id": str(uuid7()),
                    "idempotency_key": str(uuid7()),
                    "event_type": "SHIFT_OPENED",
                    "event_schema_version": 1,
                    "occurred_at_utc": now_iso,
                    "payload": {
                        "shift_id": shift_id,
                        "cashier_id": str(t["cashier_id"]),
                        "opening_float_minor": 5000,
                    },
                },
                {
                    "operation_id": str(uuid7()),
                    "idempotency_key": str(uuid7()),
                    "event_type": "CASH_MOVEMENT_RECORDED",
                    "event_schema_version": 1,
                    "occurred_at_utc": now_iso,
                    "payload": {
                        "shift_id": shift_id,
                        "movement_type": "PAID_OUT",
                        "amount_minor": 1500,
                        "reason": "Ice block",
                        "actor_id": str(t["cashier_id"]),
                    },
                },
                {
                    "operation_id": str(uuid7()),
                    "idempotency_key": str(uuid7()),
                    "event_type": "SHIFT_CLOSED",
                    "event_schema_version": 1,
                    "occurred_at_utc": now_iso,
                    "payload": {
                        "shift_id": shift_id,
                        "cashier_id": str(t["cashier_id"]),
                        "closing_cash_minor": 3500,
                    },
                },
            ],
        },
    )
    assert push_resp.status_code == 200, push_resp.text
    assert [r["status"] for r in push_resp.json()["data"]["results"]] == [
        "ACCEPTED",
        "ACCEPTED",
        "ACCEPTED",
    ]

    shifts = (await client.get("/shifts", headers=a_headers)).json()["data"]
    assert len(shifts) == 1
    assert shifts[0]["opening_float_minor"] == 5000
    assert shifts[0]["cash_paid_out_minor"] == 1500
    assert shifts[0]["closing_cash_minor"] == 3500
    assert shifts[0]["branch_code"] == "CS01"
    assert shifts[0]["terminal_code"] == "T01"

    # Catalogue barcodes & price lists / product prices
    bc_resp = await client.post(
        "/barcodes",
        headers=a_headers,
        json={"variant_id": str(t["variant_id"]), "barcode": "6001234567890", "is_primary": True},
    )
    assert bc_resp.status_code == 201
    assert bc_resp.json()["data"]["barcode"] == "6001234567890"

    pl_resp = await client.get("/price-lists", headers=a_headers)
    assert pl_resp.status_code == 200
    assert len(pl_resp.json()["data"]) >= 1

    pp_post = await client.post(
        "/product-prices",
        headers=a_headers,
        json={"variant_id": str(t["variant_id"]), "unit_price_minor": 1550},
    )
    assert pp_post.status_code == 201
    assert pp_post.json()["data"]["unit_price_minor"] == 1550

    pp_list = await client.get("/product-prices", headers=a_headers)
    assert pp_list.status_code == 200
    assert len(pp_list.json()["data"]) >= 2
