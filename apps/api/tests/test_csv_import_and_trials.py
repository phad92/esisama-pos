import uuid
from datetime import datetime, timedelta

import pytest
from app.core.time import utc_now
from app.core.uuidv7 import uuid7
from app.modules.catalogue.import_service import escape_csv_cell
from app.modules.catalogue.models import CatalogueImportBatch
from app.modules.subscriptions.models import Subscription
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import create_tenant_fixture


def test_csv_formula_injection_sanitization() -> None:
    assert escape_csv_cell("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert escape_csv_cell("+SUM(A1:A2)") == "'+SUM(A1:A2)"
    assert escape_csv_cell("-10+5") == "'-10+5"
    assert escape_csv_cell("@SUM(1,2)") == "'@SUM(1,2)"
    assert escape_csv_cell("\t=1+1") == "'\t=1+1"
    assert escape_csv_cell("Safe Value 12.50") == "Safe Value 12.50"


@pytest.mark.asyncio
async def test_csv_import_preview_formula_safety_stale_conflict_and_rollback(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="csv-mart",
        name="CSV Mart",
        branch_code="CSV01",
        term_code="T01",
        admin_email="admin@csvmart.test",
        cashier_email="cashier@csvmart.test",
    )
    token = (
        await client.post(
            "/auth/login",
            json={"email": t["admin_email"], "password": "AdminPass!2026"},
        )
    ).json()["data"]["access_token"]
    hdrs = {"Authorization": f"Bearer {token}"}

    # 1. Template endpoint works
    tpl = await client.get("/catalogue/import/template", headers=hdrs)
    assert tpl.status_code == 200
    assert "sku,name,variant_name" in tpl.text

    # 2. Mixed valid + invalid rows (including formula injection payload in error SKU)
    csv_mixed = "\n".join(
        [
            "sku,name,variant_name,category,barcode,unit_price,cost_price,"
            "tax_class,track_inventory,opening_stock",
            "CSV-MILO-400,Milo 400g Tin,400g Tin,Beverages,6031110000011,45.50,33.25,"
            "standard,true,12",
            "CSV-WATER-1L,Voltic 1L,1L Bottle,Beverages,6031110000028,7.00,4.50,exempt,true,24",
            "=EVIL-FORMULA,Bad Price Product,Pack,Pantry,,12.345,5.00,standard,true,1",
        ]
    )
    prev = await client.post(
        "/catalogue/import/preview",
        headers=hdrs,
        json={"csv_text": csv_mixed, "filename": "mix.csv", "branch_id": str(t["branch_id"])},
    )
    assert prev.status_code == 200, prev.text
    pdata = prev.json()["data"]
    assert pdata["summary"]["valid_count"] == 2
    assert pdata["summary"]["error_count"] == 1
    assert "'=EVIL-FORMULA" in pdata["error_report_csv"]

    # Tampered hash rejected
    bad_hash = await client.post(
        "/catalogue/import/commit",
        headers={**hdrs, "Idempotency-Key": str(uuid7())},
        json={"batch_id": pdata["batch_id"], "payload_sha256": "0" * 64},
    )
    assert bad_hash.status_code == 409

    # 3. Stale preview detection: insert conflicting SKU after preview; commit must roll back
    await client.post(
        "/products",
        headers=hdrs,
        json={"name": "Racing Milo", "sku": "CSV-MILO-400", "unit_price": "45.50"},
    )
    stale_commit = await client.post(
        "/catalogue/import/commit",
        headers={**hdrs, "Idempotency-Key": str(uuid7())},
        json={"batch_id": pdata["batch_id"], "payload_sha256": pdata["payload_sha256"]},
    )
    assert stale_commit.status_code == 409
    assert stale_commit.json()["error"]["code"] == "STALE_IMPORT_CONFLICT"

    # Verify CSV-WATER-1L was NOT partially committed either!
    prods = (await client.get("/products", headers=hdrs)).json()["data"]
    assert all(p["sku"] != "CSV-WATER-1L" for p in prods)

    # 4. Clean preview + commit + idempotent replay
    csv_clean = "\n".join(
        [
            "sku,name,variant_name,category,barcode,unit_price,cost_price,"
            "tax_class,track_inventory,opening_stock",
            "CSV-CLEAN-01,Sugar 1kg,1kg,Pantry,6032220000011,22.50,17.00,standard,true,15",
            "CSV-CLEAN-02,Salt 500g,500g,Pantry,6032220000028,6.25,4.00,exempt,true,30",
        ]
    )
    prev2 = (
        await client.post(
            "/catalogue/import/preview",
            headers=hdrs,
            json={"csv_text": csv_clean, "branch_id": str(t["branch_id"])},
        )
    ).json()["data"]

    commit_key = str(uuid7())
    c1 = await client.post(
        "/catalogue/import/commit",
        headers={**hdrs, "Idempotency-Key": commit_key},
        json={"batch_id": prev2["batch_id"], "payload_sha256": prev2["payload_sha256"]},
    )
    assert c1.status_code == 200, c1.text
    assert c1.json()["data"]["already_committed"] is False
    assert c1.json()["data"]["summary"]["imported_count"] == 2
    assert c1.json()["data"]["summary"]["stocked_count"] == 2

    c_replay = await client.post(
        "/catalogue/import/commit",
        headers={**hdrs, "Idempotency-Key": commit_key},
        json={"batch_id": prev2["batch_id"], "payload_sha256": prev2["payload_sha256"]},
    )
    assert c_replay.status_code == 200
    assert c_replay.json()["data"]["already_committed"] is True

    # 5. Expired preview batch rejected (410)
    await db_session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": str(t["tenant_id"])},
    )
    b_row = (
        await db_session.execute(
            select(CatalogueImportBatch).where(
                CatalogueImportBatch.id == uuid.UUID(pdata["batch_id"])
            )
        )
    ).scalar_one()
    b_row.expires_at_utc = utc_now() - timedelta(minutes=5)
    await db_session.commit()

    exp_resp = await client.post(
        "/catalogue/import/commit",
        headers={**hdrs, "Idempotency-Key": str(uuid7())},
        json={"batch_id": pdata["batch_id"], "payload_sha256": pdata["payload_sha256"]},
    )
    assert exp_resp.status_code == 410


@pytest.mark.asyncio
async def test_trial_expiry_strict_no_bonus_and_optional_inventory_readiness(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """
    Verify strict trial & entitlement rules and optional inventory opt-out:
    - Trial active allows online writes & snapshot `trialing` capped to period end.
    - Expired trial fails online writes with `TRIAL_EXPIRED` (no +7d online grace).
    - `inventory_tracking_enabled = False` satisfies `stock_ready` without stock.
    """
    reg = (
        await client.post(
            "/onboarding/register",
            json={
                "business_name": "Trial Policy Shop",
                "owner_full_name": "Trial Owner",
                "owner_email": "trial@policy.gh",
                "password": "StrongPassword!2026",
                "owner_phone": "+233240998877",
                "business_type": "services",
            },
        )
    ).json()["data"]
    ver = await client.post(
        "/onboarding/verify-email", json={"token": reg["dev_verification_token"]}
    )
    vdata = ver.json()["data"]
    hdrs = {"Authorization": f"Bearer {vdata['access_token']}"}
    tenant_id = uuid.UUID(reg["tenant_id"])

    await client.patch(
        "/onboarding/state",
        headers=hdrs,
        json={"completed_steps": ["business_profile", "operations_tax"]},
    )

    # Create branch, register, terminal, pair, bootstrap sync, staff PIN, and product
    br = (
        await client.post("/branches", headers=hdrs, json={"code": "TR01", "name": "Main"})
    ).json()["data"]
    rg = (
        await client.post(
            "/registers", headers=hdrs, json={"branch_id": br["id"], "code": "R1", "name": "R1"}
        )
    ).json()["data"]
    tm = (
        await client.post(
            "/terminals/register",
            headers=hdrs,
            json={"branch_id": br["id"], "register_id": rg["id"], "terminal_code": "T1"},
        )
    ).json()["data"]
    pcode = (
        await client.post(f"/terminals/{tm['terminal_id']}/pairing-code", headers=hdrs)
    ).json()["data"]["pairing_code"]
    pair_res = (await client.post("/terminals/pair", json={"pairing_code": pcode})).json()["data"]
    term_hdrs = {
        "X-Esisama-Terminal-Id": pair_res["terminal_id"],
        "X-Esisama-Terminal-Secret": pair_res["terminal_secret"],
    }

    await client.post(
        "/users",
        headers=hdrs,
        json={
            "email": "cashier@policy.gh",
            "full_name": "Cashier One",
            "password": "CashierPass!2026",
            "role": "cashier",
            "branch_id": br["id"],
            "pin": "4321",
        },
    )
    await client.post(
        "/products",
        headers=hdrs,
        json={
            "name": "Service Fee Item",
            "sku": "SRV-01",
            "unit_price": "20.00",
            "track_inventory": False,
        },
    )
    boot_resp = await client.get("/sync/bootstrap", headers=term_hdrs)
    assert boot_resp.status_code == 200

    # With inventory_tracking_enabled=True and 0 stock movements -> stock_ready is False
    st1 = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
    assert st1["readiness"]["stock_ready"] is False
    assert st1["readiness"]["ready_to_sell"] is False

    # Opt out of inventory tracking -> stock_ready and ready_to_sell become True
    st2 = (
        await client.patch(
            "/onboarding/state",
            headers=hdrs,
            json={"inventory_tracking_enabled": False, "mark_complete": True},
        )
    ).json()["data"]
    assert st2["onboarding_status"] == "completed"
    assert st2["readiness"]["stock_ready"] is True
    assert st2["readiness"]["ready_to_sell"] is True

    # While trial is active, snapshot status is `trialing` and grace_expires <= trial_end
    snap_active = (await client.get("/entitlements/snapshot", headers=term_hdrs)).json()["data"]
    assert snap_active["payload"]["subscription_status"] == "trialing"

    # Expire the trial period (1 second past period end — NOT 7 days later!)
    await db_session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.tenant_id == tenant_id))
    ).scalar_one()
    sub.current_period_end = utc_now() - timedelta(seconds=1)
    sub.grace_until = utc_now() + timedelta(days=7)  # Must NOT extend a trial online!
    await db_session.commit()

    blocked = await client.post(
        "/products",
        headers=hdrs,
        json={"name": "Blocked After Trial", "sku": "BLK-01", "unit_price": "10.00"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "TRIAL_EXPIRED"

    snap_exp = (await client.get("/entitlements/snapshot", headers=term_hdrs)).json()["data"]
    assert snap_exp["payload"]["subscription_status"] == "expired"


@pytest.mark.asyncio
async def test_trial_day_1_10_14_and_7_day_offline_entitlement_boundaries(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """
    Verify exact Day 1, Day 10, Day 14+1s trial boundaries and 7-day (168h) offline grace cap.
    """
    reg = (
        await client.post(
            "/onboarding/register",
            json={
                "business_name": "Boundary Trial Shop",
                "owner_full_name": "Boundary Owner",
                "owner_email": "boundary@trial.gh",
                "password": "StrongPassword!2026",
                "owner_phone": "+233240776655",
                "business_type": "grocery",
            },
        )
    ).json()["data"]
    ver = (
        await client.post("/onboarding/verify-email", json={"token": reg["dev_verification_token"]})
    ).json()["data"]
    hdrs = {"Authorization": f"Bearer {ver['access_token']}"}
    tenant_id = uuid.UUID(reg["tenant_id"])

    br = (
        await client.post("/branches", headers=hdrs, json={"code": "BND1", "name": "Main"})
    ).json()["data"]
    rg = (
        await client.post(
            "/registers", headers=hdrs, json={"branch_id": br["id"], "code": "R1", "name": "Till 1"}
        )
    ).json()["data"]
    tm = (
        await client.post(
            "/terminals/register",
            headers=hdrs,
            json={"branch_id": br["id"], "register_id": rg["id"], "terminal_code": "T1"},
        )
    ).json()["data"]
    pcode = (
        await client.post(f"/terminals/{tm['terminal_id']}/pairing-code", headers=hdrs)
    ).json()["data"]["pairing_code"]
    pair_res = (await client.post("/terminals/pair", json={"pairing_code": pcode})).json()["data"]
    term_hdrs = {
        "X-Esisama-Terminal-Id": pair_res["terminal_id"],
        "X-Esisama-Terminal-Secret": pair_res["terminal_secret"],
    }

    await db_session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.tenant_id == tenant_id))
    ).scalar_one()

    # Day 1 (13 days remaining): online write allowed, offline grace capped at 7 days (168h)
    now = utc_now()
    sub.current_period_start = now - timedelta(days=1)
    sub.current_period_end = now + timedelta(days=13)
    sub.grace_until = sub.current_period_end
    await db_session.commit()

    p_day1 = await client.post(
        "/products",
        headers=hdrs,
        json={"name": "Day1 Item", "sku": "DAY1-01", "unit_price": "10.00"},
    )
    assert p_day1.status_code == 201
    snap1 = (await client.get("/entitlements/snapshot", headers=term_hdrs)).json()["data"][
        "payload"
    ]
    assert snap1["subscription_status"] == "trialing"
    issued1 = datetime.fromisoformat(snap1["issued_at_utc"].replace("Z", "+00:00"))
    grace1 = datetime.fromisoformat(snap1["grace_expires_at_utc"].replace("Z", "+00:00"))
    assert abs((grace1 - issued1) - timedelta(hours=168)) <= timedelta(seconds=5)

    # Day 10 (4 days remaining): offline grace strictly capped at trial_end (4d), NOT 7d!
    day10_end = utc_now() + timedelta(days=4)
    await db_session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )
    sub.current_period_start = day10_end - timedelta(days=14)
    sub.current_period_end = day10_end
    sub.grace_until = day10_end
    await db_session.commit()

    p_day10 = await client.post(
        "/products",
        headers=hdrs,
        json={"name": "Day10 Item", "sku": "DAY10-01", "unit_price": "12.00"},
    )
    assert p_day10.status_code == 201
    snap10 = (await client.get("/entitlements/snapshot", headers=term_hdrs)).json()["data"][
        "payload"
    ]
    assert snap10["subscription_status"] == "trialing"
    grace10 = datetime.fromisoformat(snap10["grace_expires_at_utc"].replace("Z", "+00:00"))
    assert abs(grace10 - day10_end) <= timedelta(seconds=2)

    # Day 14 + 1 second: online writes immediately fail closed with TRIAL_EXPIRED
    await db_session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )
    sub.current_period_end = utc_now() - timedelta(seconds=1)
    sub.grace_until = utc_now() + timedelta(days=7)
    await db_session.commit()

    p_day14_exp = await client.post(
        "/products",
        headers=hdrs,
        json={"name": "Day14 Expired Item", "sku": "DAY14-EXP", "unit_price": "15.00"},
    )
    assert p_day14_exp.status_code == 403
    assert p_day14_exp.json()["error"]["code"] == "TRIAL_EXPIRED"

    snap14 = (await client.get("/entitlements/snapshot", headers=term_hdrs)).json()["data"][
        "payload"
    ]
    assert snap14["subscription_status"] == "expired"
    issued14 = datetime.fromisoformat(snap14["issued_at_utc"].replace("Z", "+00:00"))
    grace14 = datetime.fromisoformat(snap14["grace_expires_at_utc"].replace("Z", "+00:00"))
    assert grace14 <= issued14 + timedelta(seconds=1)

    # Active paid subscription with 30 days left caps offline entitlement window at 168h
    await db_session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )
    sub.status = "active"
    sub.current_period_start = utc_now()
    sub.current_period_end = utc_now() + timedelta(days=30)
    sub.grace_until = sub.current_period_end + timedelta(days=7)
    await db_session.commit()

    snap_paid = (await client.get("/entitlements/snapshot", headers=term_hdrs)).json()["data"][
        "payload"
    ]
    assert snap_paid["subscription_status"] == "active"
    issued_paid = datetime.fromisoformat(snap_paid["issued_at_utc"].replace("Z", "+00:00"))
    grace_paid = datetime.fromisoformat(snap_paid["grace_expires_at_utc"].replace("Z", "+00:00"))
    assert abs((grace_paid - issued_paid) - timedelta(hours=168)) <= timedelta(seconds=5)
