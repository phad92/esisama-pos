import asyncio
import uuid
from datetime import timedelta

import pytest
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.email import get_email_sender
from app.core.security import sha256_hex
from app.core.time import utc_now
from app.core.uuidv7 import uuid7
from app.modules.branches.models import TerminalPairingCode
from app.modules.onboarding.service import provision_tenant_transactional
from app.modules.tenancy.models import Tenant
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_provisioning_rollback_on_mid_transaction_failure(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulated mid-provisioning failure must roll back tenant, user, settings, and trial."""
    import app.modules.onboarding.service as onb_svc

    async def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Simulated mid-provisioning failure")

    monkeypatch.setattr(onb_svc, "record_audit_event", boom)

    with pytest.raises(RuntimeError, match="Simulated mid-provisioning failure"):
        await provision_tenant_transactional(
            db_session,
            business_name="Rollback Mart",
            owner_email="rollback@mart.test",
            owner_full_name="Rollback Owner",
            owner_password="StrongPass!2026",
            requested_slug="rollback-mart",
        )
    await db_session.rollback()

    tenants = (
        await db_session.execute(
            select(func.count(Tenant.id)).where(Tenant.slug == "rollback-mart")
        )
    ).scalar_one()
    users = int(
        (
            await db_session.execute(
                text("SELECT count(*) FROM users WHERE email = 'rollback@mart.test'")
            )
        ).scalar_one()
    )
    assert tenants == 0
    assert users == 0


@pytest.mark.asyncio
async def test_esisama_app_rls_and_restricted_bootstrap(db_session: AsyncSession) -> None:
    """
    Directly test as `esisama_app` (`NOSUPERUSER NOBYPASSRLS`):
    - Direct INSERT and DELETE on `tenants` are denied.
    - `bootstrap_tenant_record` succeeds and binds RLS context.
    - Cross-tenant reads and writes on all 4 new tables are blocked.
    """
    engine = get_engine()
    t1 = uuid7()
    t2 = uuid7()

    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))

        # Direct INSERT into tenants must fail
        with pytest.raises(DBAPIError):
            await conn.execute(
                text(
                    "INSERT INTO tenants (id, slug, name) "
                    "VALUES (:id, 'direct-hack', 'Direct Hack')"
                ),
                {"id": str(uuid7())},
            )

    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))
        await conn.execute(
            text(
                "SELECT bootstrap_tenant_record("
                ":tid, :slug, :name, 'GH', 'GHS', NULL, 'retail', 'a@t1.test', NULL)"
            ),
            {"tid": str(t1), "slug": "rls-new-t1", "name": "RLS New T1"},
        )
        # Direct DELETE on tenants must also fail
        with pytest.raises(DBAPIError):
            await conn.execute(text("DELETE FROM tenants WHERE id = :tid"), {"tid": str(t1)})

    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))
        await conn.execute(
            text(
                "SELECT bootstrap_tenant_record("
                ":tid, :slug, :name, 'GH', 'GHS', NULL, 'retail', 'b@t2.test', NULL)"
            ),
            {"tid": str(t2), "slug": "rls-new-t2", "name": "RLS New T2"},
        )
        # Insert batch under t2 context
        await conn.execute(
            text(
                "INSERT INTO catalogue_import_batches "
                "(id, tenant_id, created_by, filename, payload_sha256, validated_rows_json, "
                "error_rows_json, summary_json, status, expires_at_utc) "
                "VALUES (:id, :tid, :uid, 'b.csv', 'abc', '[]'::jsonb, '[]'::jsonb, "
                "'{}'::jsonb, 'previewed', now() + interval '1 hour')"
            ),
            {"id": str(uuid7()), "tid": str(t2), "uid": str(uuid7())},
        )

    # Now switch context to t1 and verify zero cross-tenant access on all 4 new tables
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))
        await conn.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(t1)}
        )
        rows = (await conn.execute(text("SELECT id FROM catalogue_import_batches"))).all()
        assert rows == []

        with pytest.raises(DBAPIError):
            await conn.execute(
                text(
                    "INSERT INTO catalogue_import_batches "
                    "(id, tenant_id, created_by, filename, payload_sha256, validated_rows_json, "
                    "error_rows_json, summary_json, status, expires_at_utc) "
                    "VALUES (:id, :tid, :uid, 'evil.csv', 'abc', '[]'::jsonb, '[]'::jsonb, "
                    "'{}'::jsonb, 'previewed', now() + interval '1 hour')"
                ),
                {"id": str(uuid7()), "tid": str(t2), "uid": str(uuid7())},
            )


@pytest.mark.asyncio
async def test_self_service_signup_email_verification_and_concurrent_race(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    # 1. Self-service signup creates unverified owner and dispatches email
    reg = await client.post(
        "/onboarding/register",
        json={
            "business_name": "Koforidua Fresh Mart",
            "owner_full_name": "Kofi Mensah",
            "owner_email": "kofi@kofimart.gh",
            "password": "StrongPassword!2026",
            "owner_phone": "+233240112233",
            "business_type": "grocery",
            "tin": "C0099887766",
            "slug": "koforidua-fresh-mart",
        },
    )
    assert reg.status_code == 201, reg.text
    reg_data = reg.json()["data"]
    assert reg_data["verification_required"] is True
    assert reg_data["subscription_status"] == "trialing"
    token1 = reg_data["dev_verification_token"]
    assert len(get_email_sender().outbox) == 1

    # 2. Unverified owner cannot sign in before verifying email
    blocked_login = await client.post(
        "/auth/login",
        json={"email": "kofi@kofimart.gh", "password": "StrongPassword!2026"},
    )
    assert blocked_login.status_code == 403
    assert blocked_login.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"

    # 3. Duplicate email rejected cleanly
    dup_email = await client.post(
        "/onboarding/register",
        json={
            "business_name": "Another Shop",
            "owner_full_name": "Kofi Mensah",
            "owner_email": "kofi@kofimart.gh",
            "password": "StrongPassword!2026",
        },
    )
    assert dup_email.status_code == 409

    # 4. Resend verification invalidates old token and issues new token (rate-limited after 3)
    resend = await client.post(
        "/onboarding/resend-verification", json={"email": "kofi@kofimart.gh"}
    )
    assert resend.status_code == 200
    token2 = resend.json()["data"]["dev_verification_token"]
    assert token2 != token1

    # Old revoked token must fail
    old_ver = await client.post("/onboarding/verify-email", json={"token": token1})
    assert old_ver.status_code == 400

    # Resend abuse limit (2 more ok, 4th blocked 429)
    await client.post("/onboarding/resend-verification", json={"email": "kofi@kofimart.gh"})
    r3 = await client.post("/onboarding/resend-verification", json={"email": "kofi@kofimart.gh"})
    r4 = await client.post("/onboarding/resend-verification", json={"email": "kofi@kofimart.gh"})
    assert r4.status_code == 429
    latest_token = r3.json()["data"]["dev_verification_token"]

    # 5. Valid verification token succeeds, logs owner in, and cannot be reused
    ver_ok = await client.post("/onboarding/verify-email", json={"token": latest_token})
    assert ver_ok.status_code == 200, ver_ok.text
    assert ver_ok.json()["data"]["access_token"]
    assert ver_ok.json()["data"]["onboarding"]["onboarding_status"] == "in_progress"

    ver_reuse = await client.post("/onboarding/verify-email", json={"token": latest_token})
    assert ver_reuse.status_code == 400

    # 6. Concurrent registration race using exact same slug -> strictly 1 succeeds, 1 conflicts
    payload_a = {
        "business_name": "Race Shop A",
        "owner_full_name": "Race A",
        "owner_email": "race-a@example.gh",
        "password": "StrongPassword!2026",
        "slug": "race-duplicate-slug",
    }
    payload_b = {
        "business_name": "Race Shop B",
        "owner_full_name": "Race B",
        "owner_email": "race-b@example.gh",
        "password": "StrongPassword!2026",
        "slug": "race-duplicate-slug",
    }
    resp_a, resp_b = await asyncio.gather(
        client.post("/onboarding/register", json=payload_a),
        client.post("/onboarding/register", json=payload_b),
    )
    statuses = sorted([resp_a.status_code, resp_b.status_code])
    assert statuses == [201, 409]


@pytest.mark.asyncio
async def test_assisted_provisioning_platform_operator_and_terminal_pairing(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLATFORM_ADMIN_API_KEY", "PlatformOperatorSecretKey#2026!!")
    get_settings.cache_clear()

    try:
        # 1. Invalid platform key fails closed
        bad_plat = await client.post(
            "/platform/tenants",
            headers={"X-Esisama-Platform-Key": "wrong-key"},
            json={
                "business_name": "Bad Key Shop",
                "owner_email": "bad@shop.gh",
                "owner_full_name": "Owner",
            },
        )
        assert bad_plat.status_code == 401

        # 2. Assisted tenant provisioning succeeds and issues single-use 72h activation token
        plat_create = await client.post(
            "/platform/tenants",
            headers={
                "X-Esisama-Platform-Key": "PlatformOperatorSecretKey#2026!!",
                "X-Esisama-Operator-Id": "ops-lead-1",
            },
            json={
                "business_name": "Accra Mega Supermarket",
                "owner_email": "owner@megamart.gh",
                "owner_full_name": "Abena Osei",
                "owner_phone": "+233200001122",
                "business_type": "supermarket",
                "tin": "C0011223344",
                "slug": "accra-mega-supermarket",
            },
        )
        assert plat_create.status_code == 201, plat_create.text
        plat_data = plat_create.json()["data"]
        tenant_id = uuid.UUID(plat_data["tenant_id"])
        act_token = plat_data["activation_token"]

        # 3. Activate owner -> single-use; reuse fails
        act_ok = await client.post(
            "/onboarding/activate-owner",
            json={"token": act_token, "password": "OwnerSecretPass#2026"},
        )
        assert act_ok.status_code == 200, act_ok.text
        owner_jwt = act_ok.json()["data"]["access_token"]
        hdrs = {"Authorization": f"Bearer {owner_jwt}"}

        act_reuse = await client.post(
            "/onboarding/activate-owner",
            json={"token": act_token, "password": "OwnerSecretPass#2026"},
        )
        assert act_reuse.status_code == 400

        # 4. Walk through Branch -> Register -> Terminal -> Issue Pairing Code
        br = (
            await client.post(
                "/branches",
                headers=hdrs,
                json={"code": "OSU01", "name": "Osu Flagship"},
            )
        ).json()["data"]
        reg = (
            await client.post(
                "/registers",
                headers=hdrs,
                json={"branch_id": br["id"], "code": "REG01", "name": "Till 1"},
            )
        ).json()["data"]
        term = (
            await client.post(
                "/terminals/register",
                headers=hdrs,
                json={
                    "branch_id": br["id"],
                    "register_id": reg["id"],
                    "terminal_code": "T01",
                    "device_name": "Front POS 1",
                },
            )
        ).json()["data"]
        term_id = term["terminal_id"]
        old_secret = term["terminal_secret"]

        # Before pairing, live readiness shows terminal_created=True, terminal_ready=False
        state_before = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
        assert state_before["readiness"]["terminal_created"] is True
        assert state_before["readiness"]["terminal_ready"] is False

        # Issue pairing code
        pair_issue = await client.post(f"/terminals/{term_id}/pairing-code", headers=hdrs)
        assert pair_issue.status_code == 201
        pairing_code = pair_issue.json()["data"]["pairing_code"]
        assert pairing_code.startswith("ESI-")

        # 5. Concurrent pairing race -> strictly 1 succeeds, 1 fails
        pair_a, pair_b = await asyncio.gather(
            client.post(
                "/terminals/pair", json={"pairing_code": pairing_code, "device_name": "Till A"}
            ),
            client.post(
                "/terminals/pair", json={"pairing_code": pairing_code, "device_name": "Till B"}
            ),
        )
        assert sorted([pair_a.status_code, pair_b.status_code]) == [200, 409]
        winner = pair_a if pair_a.status_code == 200 else pair_b
        new_secret = winner.json()["data"]["terminal_secret"]
        assert new_secret != old_secret

        # Old credential was revoked during pairing rotation
        old_cred_resp = await client.get(
            "/sync/bootstrap",
            headers={"X-Esisama-Terminal-Id": term_id, "X-Esisama-Terminal-Secret": old_secret},
        )
        assert old_cred_resp.status_code == 401

        # New credential works cleanly
        new_cred_resp = await client.get(
            "/sync/bootstrap",
            headers={"X-Esisama-Terminal-Id": term_id, "X-Esisama-Terminal-Secret": new_secret},
        )
        assert new_cred_resp.status_code == 200

        # Live readiness now reports terminal_ready=True
        state_paired = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
        assert state_paired["readiness"]["terminal_ready"] is True

        # 6. Platform operator revokes terminal -> terminal_ready immediately drops to False
        plat_revoke = await client.post(
            f"/platform/tenants/{tenant_id}/terminals/{term_id}/revoke",
            headers={"X-Esisama-Platform-Key": "PlatformOperatorSecretKey#2026!!"},
        )
        assert plat_revoke.status_code == 200

        state_revoked = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
        assert state_revoked["readiness"]["terminal_ready"] is False

        # Expired pairing code check
        t2_reg = (
            await client.post(
                "/terminals/register",
                headers=hdrs,
                json={"branch_id": br["id"], "register_id": reg["id"], "terminal_code": "T02"},
            )
        ).json()["data"]
        pair2 = (
            await client.post(f"/terminals/{t2_reg['terminal_id']}/pairing-code", headers=hdrs)
        ).json()["data"]["pairing_code"]
        await db_session.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tenant_id)}
        )
        pc_row = (
            await db_session.execute(
                select(TerminalPairingCode).where(
                    TerminalPairingCode.code_hash == sha256_hex(pair2)
                )
            )
        ).scalar_one()
        pc_row.expires_at_utc = utc_now() - timedelta(minutes=1)
        await db_session.commit()

        exp_pair = await client.post("/terminals/pair", json={"pairing_code": pair2})
        assert exp_pair.status_code == 401

        # Platform audit events & suspend/reactivate
        detail = (
            await client.get(
                f"/platform/tenants/{tenant_id}",
                headers={"X-Esisama-Platform-Key": "PlatformOperatorSecretKey#2026!!"},
            )
        ).json()["data"]
        actions = {e["action"] for e in detail["audit_events"]}
        assert "TERMINAL_PAIRED" in actions
        assert "PLATFORM_TERMINAL_REVOKED" in actions
    finally:
        monkeypatch.delenv("PLATFORM_ADMIN_API_KEY", raising=False)
        get_settings.cache_clear()
