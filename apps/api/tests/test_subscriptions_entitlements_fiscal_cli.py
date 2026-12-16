import copy
from datetime import timedelta

import pytest
from app.cli import seed_pilot_data
from app.core.config import Settings
from app.core.security import (
    load_entitlement_signing_keys,
    sign_entitlement_payload,
    verify_entitlement_signature,
)
from app.core.time import to_utc_iso, utc_now
from app.core.uuidv7 import uuid7
from app.modules.fiscalisation.adapter import MockGraEvatAdapter
from app.modules.fiscalisation.service import submit_fiscal_document
from app.modules.subscriptions.models import EntitlementSnapshot, Subscription
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import create_tenant_fixture


@pytest.mark.asyncio
async def test_entitlement_signing_limits_momo_renewal_and_non_destructive_expiry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="ent-mart",
        name="Entitlement Mart",
        branch_code="ENT01",
        term_code="T01",
        admin_email="admin@ent.test",
        cashier_email="cashier@ent.test",
        max_branches=1,
        max_terminals=1,
        max_users=2,
    )
    a_token = (
        await client.post(
            "/auth/login",
            json={"email": t["admin_email"], "password": "AdminPass!2026"},
        )
    ).json()["data"]["access_token"]
    headers = {"Authorization": f"Bearer {a_token}"}
    term_headers = {
        "X-Esisama-Terminal-Id": str(t["terminal_id"]),
        "X-Esisama-Terminal-Secret": str(t["terminal_secret"]),
    }

    # 1. Limits enforced (max_branches=1, max_terminals=1, max_users=2 already used)
    b_limit = await client.post(
        "/branches",
        headers=headers,
        json={"code": "ENT02", "name": "Blocked Branch"},
    )
    assert b_limit.status_code == 403
    assert b_limit.json()["error"]["code"] == "ENTITLEMENT_LIMIT_EXCEEDED"

    t_limit = await client.post(
        "/terminals/register",
        headers=headers,
        json={
            "branch_id": str(t["branch_id"]),
            "register_id": str(t["register_id"]),
            "terminal_code": "T02",
        },
    )
    assert t_limit.status_code == 403
    assert t_limit.json()["error"]["code"] == "ENTITLEMENT_LIMIT_EXCEEDED"

    # 2. Ed25519 entitlement snapshot verification & 1-byte tamper rejection
    snap_resp = await client.get("/entitlements/snapshot", headers=term_headers)
    assert snap_resp.status_code == 200
    snap = snap_resp.json()["data"]
    assert snap["payload"]["monotonic_seq"] == 1
    assert verify_entitlement_signature(snap["payload"], snap["signature_b64"]) is True

    tampered = copy.deepcopy(snap["payload"])
    tampered["limits"]["max_branches"] = 99
    assert verify_entitlement_signature(tampered, snap["signature_b64"]) is False

    # 3. Record manual MoMo renewal payment (pending) -> period is NOT extended yet
    sub_before = (
        await db_session.execute(
            select(Subscription).where(Subscription.tenant_id == t["tenant_id"])
        )
    ).scalar_one()
    end_before = sub_before.current_period_end

    momo_rec = await client.post(
        "/subscriptions/momo-payments",
        headers=headers,
        json={
            "provider": "mtn_momo",
            "provider_ref": "MTN-SUB-99001",
            "amount": "250.00",
            "period_days": 30,
            "phone_masked": "024****001",
        },
    )
    assert momo_rec.status_code == 201
    pay_id = momo_rec.json()["data"]["payment_id"]

    await db_session.refresh(sub_before)
    assert sub_before.current_period_end == end_before

    # Reconcile payment -> period extends by 30 days
    rec_resp = await client.post(
        f"/subscriptions/momo-payments/{pay_id}/reconcile",
        headers=headers,
        json={"approve": True, "notes": "Verified on MTN merchant portal"},
    )
    assert rec_resp.status_code == 200
    assert rec_resp.json()["data"]["payment_status"] == "reconciled"
    await db_session.refresh(sub_before)
    assert sub_before.current_period_end > end_before + timedelta(days=25)

    # 4. Non-destructive expiry: expired blocks writes, read/export & sync drain allowed
    exp_resp = await client.post(
        "/subscriptions/status",
        headers=headers,
        json={"status": "expired"},
    )
    assert exp_resp.status_code == 200

    blocked_prod = await client.post(
        "/products",
        headers=headers,
        json={"name": "Cannot Add While Expired", "sku": "EXP-1", "unit_price": "10.00"},
    )
    assert blocked_prod.status_code == 403
    assert blocked_prod.json()["error"]["code"] == "ENTITLEMENT_EXPIRED"

    # Read-only report export works
    report_json = await client.get("/reports/daily-summary", headers=headers)
    assert report_json.status_code == 200
    report_csv = await client.get("/reports/daily-summary?format=csv", headers=headers)
    assert report_csv.status_code == 200
    assert "gross_sales_minor" in report_csv.text

    # Queued offline outbox drain via sync/push STILL works!
    now_iso = to_utc_iso(utc_now())
    drain_resp = await client.post(
        "/sync/push",
        headers={**term_headers, "Idempotency-Key": str(uuid7())},
        json={
            "terminal_id": str(t["terminal_id"]),
            "client_time_utc": now_iso,
            "operations": [
                {
                    "operation_id": str(uuid7()),
                    "idempotency_key": str(uuid7()),
                    "event_type": "AUDIT_EVENT_RECORDED",
                    "event_schema_version": 1,
                    "occurred_at_utc": now_iso,
                    "payload": {"action": "OFFLINE_EXPORT_CHECK"},
                }
            ],
        },
    )
    assert drain_resp.status_code == 200
    assert drain_resp.json()["data"]["results"][0]["status"] == "ACCEPTED"

    # Verify entitlement snapshots are persisted with strictly increasing monotonic_seq
    snaps = (
        (
            await db_session.execute(
                select(EntitlementSnapshot)
                .where(EntitlementSnapshot.tenant_id == t["tenant_id"])
                .order_by(EntitlementSnapshot.monotonic_seq.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [s.monotonic_seq for s in snaps] == [1, 2]


@pytest.mark.asyncio
async def test_gra_evat_mock_uncertain_reconciliation_and_seed_cli(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    # 1. Seed CLI idempotency
    seed_1 = await seed_pilot_data(db_session)
    await db_session.commit()
    seed_2 = await seed_pilot_data(db_session)
    await db_session.commit()
    assert seed_1["tenant_id"] == seed_2["tenant_id"]

    # Login as seeded pilot admin & check daily summary
    login_r = await client.post(
        "/auth/login",
        json={"email": "admin@esisama.local", "password": "EsisamaAdmin!2026"},
    )
    assert login_r.status_code == 200
    a_headers = {"Authorization": f"Bearer {login_r.json()['data']['access_token']}"}
    summary = await client.get("/reports/daily-summary", headers=a_headers)
    assert summary.status_code == 200

    # 2. GRA E-VAT mock uncertain -> UNKNOWN -> reconcile -> SIGNED
    tenant_id = seed_1["tenant_id"]
    import uuid

    from app.core.db import set_tenant_rls

    await set_tenant_rls(db_session, uuid.UUID(tenant_id))
    adapter = MockGraEvatAdapter(scenario="uncertain")
    ref = f"GRA-INV-{uuid7()}"
    sub_uncertain = await submit_fiscal_document(
        db_session,
        tenant_id=uuid.UUID(tenant_id),
        document_type="INVOICE",
        submission_ref=ref,
        payload={"receipt_number": "ACC01-T01-20261211-0001"},
        adapter=adapter,
    )
    assert sub_uncertain.status == "UNKNOWN"
    assert sub_uncertain.is_simulation is True

    # Reconcile succeeds using remote record from adapter
    adapter.scenario = "accepted"
    sub_reconciled = await submit_fiscal_document(
        db_session,
        tenant_id=uuid.UUID(tenant_id),
        document_type="INVOICE",
        submission_ref=ref,
        payload={"receipt_number": "ACC01-T01-20261211-0001"},
        adapter=adapter,
    )
    assert sub_reconciled.status == "SIGNED"
    assert sub_reconciled.sdc_id is not None
    assert sub_reconciled.is_simulation is True


@pytest.mark.asyncio
async def test_entitlement_snapshot_issue_auth_me_and_terminal_revoke(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="ent-rev-mart",
        name="Entitlement Revoke Mart",
        branch_code="ERV01",
        term_code="T01",
        admin_email="admin@entrev.test",
        cashier_email="cashier@entrev.test",
    )
    login_resp = await client.post(
        "/auth/login",
        json={"email": t["admin_email"], "password": "AdminPass!2026"},
    )
    assert login_resp.status_code == 200
    login_data = login_resp.json()["data"]
    assert login_data["role"] == "owner"
    assert login_data["tenant"]["prices_include_tax"] is True
    headers = {"Authorization": f"Bearer {login_data['access_token']}"}
    term_headers = {
        "X-Esisama-Terminal-Id": str(t["terminal_id"]),
        "X-Esisama-Terminal-Secret": str(t["terminal_secret"]),
        "X-Esisama-Client-Version": "1.0.0",
        "X-Esisama-Schema-Version": "1",
    }

    me_resp = await client.get("/auth/me", headers=headers)
    assert me_resp.status_code == 200
    me_data = me_resp.json()["data"]
    assert me_data["role"] == "owner"
    assert me_data["default_branch_id"] == str(t["branch_id"])
    assert me_data["tenant"]["prices_include_tax"] is True

    snap_issue = await client.post(
        "/entitlements/snapshot/issue",
        headers=headers,
        json={"terminal_id": str(t["terminal_id"])},
    )
    assert snap_issue.status_code == 200
    assert snap_issue.json()["data"]["payload"]["monotonic_seq"] >= 1

    terms_resp = await client.get("/terminals", headers=headers)
    assert terms_resp.status_code == 200
    term_item = terms_resp.json()["data"][0]
    assert term_item["branch_code"] == "ERV01"
    assert term_item["key_prefix"] is not None

    ok_boot = await client.get("/sync/bootstrap", headers=term_headers)
    assert ok_boot.status_code == 200

    rev_term = await client.post(f"/terminals/{t['terminal_id']}/revoke", headers=headers)
    assert rev_term.status_code == 200
    assert rev_term.json()["data"]["status"] == "revoked"
    revoked_boot = await client.get("/sync/bootstrap", headers=term_headers)
    assert revoked_boot.status_code == 401


def test_entitlement_pem_escaped_newline_normalization() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = (
        priv.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    cfg = Settings(
        entitlement_ed25519_private_key_pem=priv_pem.replace("\n", "\\n"),
        entitlement_ed25519_public_key_pem=pub_pem.replace("\n", "\\n"),
    )
    loaded_priv, loaded_pub = load_entitlement_signing_keys(cfg)
    payload = {"plan_code": "PRO", "monotonic_seq": 1}
    sig = sign_entitlement_payload(payload, settings=cfg)
    assert verify_entitlement_signature(payload, sig, public_key=loaded_pub, settings=cfg) is True
    assert loaded_priv.public_key().public_bytes_raw() == loaded_pub.public_bytes_raw()
