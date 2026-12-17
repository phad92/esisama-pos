import asyncio
import uuid
from datetime import timedelta

import pytest
from app.cli import seed_pilot_data
from app.core.config import get_settings
from app.core.db import get_engine, set_tenant_rls
from app.core.email import InMemoryEmailSender, get_email_sender
from app.core.security import sha256_hex
from app.core.time import utc_now
from app.core.uuidv7 import uuid7
from app.modules.branches.models import TerminalPairingCode
from app.modules.onboarding.email_outbox import enqueue_email, process_email_outbox_once
from app.modules.onboarding.models import EmailDeliveryAttempt, EmailOutbox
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
    """Simulated mid-provisioning failure rolls back tenant, user, settings, trial, and outbox."""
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
    outbox_rows = int(
        (
            await db_session.execute(
                text(
                    "SELECT count(*) FROM email_outbox WHERE recipient_email = 'rollback@mart.test'"
                )
            )
        ).scalar_one()
    )
    assert tenants == 0
    assert users == 0
    assert outbox_rows == 0
    sender = get_email_sender()
    assert isinstance(sender, InMemoryEmailSender)
    assert len(sender.outbox) == 0


@pytest.mark.asyncio
async def test_esisama_app_rls_and_restricted_bootstrap(db_session: AsyncSession) -> None:
    """
    Directly test as `esisama_app` (`NOSUPERUSER NOBYPASSRLS`):
    - Direct INSERT and DELETE on `tenants` are denied.
    - `bootstrap_tenant_record` succeeds and binds RLS context.
    - Cross-tenant reads and writes on tenant-scoped tables are blocked.
    """
    engine = get_engine()
    t1 = uuid7()
    t2 = uuid7()

    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))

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
async def test_security_definer_search_path_and_temp_table_shadowing_rejected(
    db_session: AsyncSession,
) -> None:
    """
    Verify P1 SECURITY DEFINER hardening:
    - All SECURITY DEFINER functions pin `search_path = pg_catalog, public, pg_temp`.
    - `esisama_app` cannot create objects in `public` schema.
    - Temp-table shadowing in `pg_temp` under `esisama_app` cannot hijack lookups.
    """
    expected_funcs = {
        "resolve_terminal_tenant",
        "resolve_user_memberships",
        "resolve_payment_tenant",
        "resolve_sale_tenant",
        "bootstrap_tenant_record",
        "resolve_email_verification_token",
        "resolve_owner_activation_token",
        "resolve_pairing_code_tenant",
        "claim_pending_email_outbox_batch",
        "finalize_email_outbox_attempt",
    }
    proc_rows = (
        await db_session.execute(
            text(
                "SELECT p.proname, p.prosecdef, p.proconfig "
                "FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname = ANY(:names)"
            ),
            {"names": list(expected_funcs)},
        )
    ).all()
    found_names = {r[0] for r in proc_rows}
    assert found_names == expected_funcs
    for name, prosecdef, proconfig in proc_rows:
        assert prosecdef is True, f"{name} must be SECURITY DEFINER"
        assert isinstance(proconfig, list) and (
            "search_path=pg_catalog, public, pg_temp" in proconfig
        ), f"{name} missing hardened search_path: {proconfig}"

    engine = get_engine()
    spoofed_tenant_id = uuid7()
    spoofed_term_id = uuid7()

    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))

        # Schema-create denial in public
        with pytest.raises(DBAPIError):
            await conn.execute(text("CREATE TABLE public.evil_shadow (id uuid)"))

    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))

        # Temp-table shadowing attempt in pg_temp
        await conn.execute(
            text("CREATE TEMP TABLE terminals (id uuid, tenant_id uuid) ON COMMIT DROP")
        )
        await conn.execute(
            text("INSERT INTO pg_temp.terminals (id, tenant_id) VALUES (:term_id, :tid)"),
            {"term_id": str(spoofed_term_id), "tid": str(spoofed_tenant_id)},
        )
        await conn.execute(
            text(
                "CREATE TEMP TABLE email_verification_tokens "
                "(id uuid, tenant_id uuid, user_id uuid, token_hash text, "
                "expires_at_utc timestamptz, consumed_at_utc timestamptz, "
                "revoked_at_utc timestamptz) ON COMMIT DROP"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO pg_temp.email_verification_tokens "
                "VALUES (:id, :tid, :uid, 'spoof-hash', now() + interval '1 day', NULL, NULL)"
            ),
            {"id": str(uuid7()), "tid": str(spoofed_tenant_id), "uid": str(uuid7())},
        )

        # SECURITY DEFINER functions MUST resolve against public.*, ignoring pg_temp.*
        resolved_term = (
            await conn.execute(
                text("SELECT resolve_terminal_tenant(:term_id)"),
                {"term_id": str(spoofed_term_id)},
            )
        ).scalar_one_or_none()
        assert resolved_term is None

        resolved_tok = (
            await conn.execute(
                text("SELECT token_id FROM resolve_email_verification_token('spoof-hash')")
            )
        ).all()
        assert resolved_tok == []


@pytest.mark.asyncio
async def test_email_outbox_worker_delivery_retry_and_dead_letter(
    db_session: AsyncSession,
) -> None:
    """Verify outbox delivery, retry backoff, attempt logging, and dead-letter transition."""
    t_id = uuid7()
    async with get_engine().begin() as conn:
        await conn.execute(
            text(
                "SELECT bootstrap_tenant_record("
                ":tid, :slug, :name, 'GH', 'GHS', NULL, 'retail', 'outbox@test.gh', NULL)"
            ),
            {"tid": str(t_id), "slug": f"outbox-{str(t_id)[:8]}", "name": "Outbox Test Shop"},
        )
    await db_session.commit()

    await set_tenant_rls(db_session, t_id)
    fail_row = await enqueue_email(
        db_session,
        tenant_id=t_id,
        recipient_email="dl@test.gh",
        template_type="email_verification",
        subject="Verify",
        text_body="Body",
        action_url="https://app.esisama.example.com/verify?token=1",
        max_attempts=2,
    )
    retry_row = await enqueue_email(
        db_session,
        tenant_id=t_id,
        recipient_email="ok@test.gh",
        template_type="owner_activation",
        subject="Activate",
        text_body="Body",
        action_url="https://app.esisama.example.com/activate?token=2",
        max_attempts=3,
    )
    await db_session.commit()

    class FailingSender:
        async def send_email(
            self, *, to_email: str, subject: str, text_body: str, action_url: str
        ) -> str:
            raise RuntimeError("SMTP transient 421")

    res1 = await process_email_outbox_once(db_session, limit=10, sender=FailingSender())
    await db_session.commit()
    assert res1 == {"claimed": 2, "sent": 0, "failed": 2, "dead_lettered": 0}

    await set_tenant_rls(db_session, t_id)
    await db_session.refresh(fail_row)
    await db_session.refresh(retry_row)
    assert fail_row.status == "failed"
    assert fail_row.attempt_count == 1
    assert fail_row.last_error is not None and "SMTP transient 421" in fail_row.last_error
    assert fail_row.next_attempt_at_utc > utc_now()

    # Fast-forward next_attempt_at_utc to simulate retry due
    past = utc_now() - timedelta(seconds=5)
    fail_row.next_attempt_at_utc = past
    retry_row.next_attempt_at_utc = past
    await db_session.commit()

    # Second attempt: dead-letter `fail_row` (`max_attempts=2`) while still failing
    res2 = await process_email_outbox_once(db_session, limit=1, sender=FailingSender())
    await db_session.commit()
    assert res2 == {"claimed": 1, "sent": 0, "failed": 0, "dead_lettered": 1}

    await set_tenant_rls(db_session, t_id)
    await db_session.refresh(fail_row)
    assert fail_row.status == "dead_letter"
    assert fail_row.attempt_count == 2

    # Succeed `retry_row` on second attempt with memory sender
    mem_sender = InMemoryEmailSender()
    res3 = await process_email_outbox_once(db_session, limit=10, sender=mem_sender)
    await db_session.commit()
    assert res3 == {"claimed": 1, "sent": 1, "failed": 0, "dead_lettered": 0}

    await set_tenant_rls(db_session, t_id)
    await db_session.refresh(retry_row)
    assert retry_row.status == "sent"
    assert retry_row.sent_at_utc is not None
    assert retry_row.provider_message_id is not None
    assert len(mem_sender.outbox) == 1
    assert mem_sender.outbox[0].to_email == "ok@test.gh"

    attempts = (
        (
            await db_session.execute(
                select(EmailDeliveryAttempt)
                .where(EmailDeliveryAttempt.outbox_id == retry_row.id)
                .order_by(EmailDeliveryAttempt.attempt_no.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [(a.attempt_no, a.status) for a in attempts] == [(1, "failed"), (2, "sent")]


@pytest.mark.asyncio
async def test_self_service_signup_email_verification_and_concurrent_race(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    # 1. Self-service signup creates unverified owner and enqueues email in DB outbox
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

    # Outbox message is persisted inside DB, NOT sent synchronously pre-commit
    sender = get_email_sender()
    assert isinstance(sender, InMemoryEmailSender)
    assert len(sender.outbox) == 0
    await set_tenant_rls(db_session, uuid.UUID(reg_data["tenant_id"]))
    queued = (
        await db_session.execute(
            select(EmailOutbox).where(EmailOutbox.recipient_email == "kofi@kofimart.gh")
        )
    ).scalar_one()
    assert queued.status == "pending"
    assert queued.template_type == "email_verification"

    # Worker drains outbox after commit
    drain = await process_email_outbox_once(db_session)
    await db_session.commit()
    assert drain["sent"] == 1
    assert len(sender.outbox) == 1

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

    old_ver = await client.post("/onboarding/verify-email", json={"token": token1})
    assert old_ver.status_code == 400

    await client.post("/onboarding/resend-verification", json={"email": "kofi@kofimart.gh"})
    r3 = await client.post("/onboarding/resend-verification", json={"email": "kofi@kofimart.gh"})
    r4 = await client.post("/onboarding/resend-verification", json={"email": "kofi@kofimart.gh"})
    assert r4.status_code == 429
    latest_token = r3.json()["data"]["dev_verification_token"]

    # 5. Valid verification token succeeds, logs owner in, and checks strict initial readiness
    ver_ok = await client.post("/onboarding/verify-email", json={"token": latest_token})
    assert ver_ok.status_code == 200, ver_ok.text
    assert ver_ok.json()["data"]["access_token"]
    assert ver_ok.json()["data"]["onboarding"]["onboarding_status"] == "in_progress"
    # Business & operations readiness still require explicit step confirmation
    assert ver_ok.json()["data"]["onboarding"]["readiness"]["business_ready"] is False
    assert ver_ok.json()["data"]["onboarding"]["readiness"]["operations_ready"] is False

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
async def test_strict_readiness_blocks_default_profile_unsynced_terminal_and_bad_stock(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """
    Verify P1 strict readiness:
    - Default registration profile has business_ready=False, operations_ready=False.
    - Paired-not-synced terminal keeps terminal_paired=True, terminal_synced=False.
    - DAMAGED / ADJUSTMENT / negative stock movements do NOT satisfy stock_ready.
    - Only qualifying opening RESTOCK (> 0) + /sync/bootstrap unlocks ready_to_sell.
    """
    reg = (
        await client.post(
            "/onboarding/register",
            json={
                "business_name": "Strict Readiness Shop",
                "owner_full_name": "Ama Serwaa",
                "owner_email": "ama@strict.gh",
                "password": "StrongPassword!2026",
            },
        )
    ).json()["data"]
    ver = (
        await client.post("/onboarding/verify-email", json={"token": reg["dev_verification_token"]})
    ).json()["data"]
    hdrs = {"Authorization": f"Bearer {ver['access_token']}"}
    assert ver["onboarding"]["readiness"]["business_ready"] is False
    assert ver["onboarding"]["readiness"]["operations_ready"] is False

    # Saving business_profile without tin or phone still fails business_ready
    await client.patch(
        "/onboarding/state",
        headers=hdrs,
        json={"completed_steps": ["business_profile"]},
    )
    st_no_contact = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
    assert st_no_contact["readiness"]["business_ready"] is False

    # Provide business_type + phone and confirm business_profile + operations_tax
    await client.patch(
        "/tenant/settings",
        headers=hdrs,
        json={"business_type": "pharmacy", "contact_phone": "+233241112233"},
    )
    st_profile_ok = (
        await client.patch(
            "/onboarding/state",
            headers=hdrs,
            json={"completed_steps": ["business_profile", "operations_tax"]},
        )
    ).json()["data"]
    assert st_profile_ok["readiness"]["business_ready"] is True
    assert st_profile_ok["readiness"]["operations_ready"] is True

    # Setup branch, register, terminal, staff PIN, product
    br = (
        await client.post("/branches", headers=hdrs, json={"code": "STR01", "name": "Main"})
    ).json()["data"]
    rg = (
        await client.post(
            "/registers",
            headers=hdrs,
            json={"branch_id": br["id"], "code": "R1", "name": "Till 1"},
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
            "email": "cashier@strict.gh",
            "full_name": "Cashier Strict",
            "password": "CashierPass!2026",
            "role": "cashier",
            "branch_id": br["id"],
            "pin": "2468",
        },
    )
    prod = (
        await client.post(
            "/products",
            headers=hdrs,
            json={"name": "Paracetamol 500mg", "sku": "PARA-500", "unit_price": "15.00"},
        )
    ).json()["data"]

    # Non-qualifying movements: DAMAGED, ADJUSTMENT, negative RESTOCK must be rejected
    for bad_mv in (
        {"movement_type": "DAMAGED", "quantity_delta": "-2", "reason_code": "OPENING_STOCK"},
        {"movement_type": "ADJUSTMENT", "quantity_delta": "5", "reason_code": "OPENING_STOCK"},
        {"movement_type": "RESTOCK", "quantity_delta": "-5", "reason_code": "OPENING_STOCK"},
        {"movement_type": "RESTOCK", "quantity_delta": "5", "reason_code": "LATER_DELIVERY"},
    ):
        mv_resp = await client.post(
            "/inventory/movements",
            headers=hdrs,
            json={"branch_id": br["id"], "variant_id": prod["variant_id"], **bad_mv},
        )
        assert mv_resp.status_code == 201

    st_bad = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
    assert st_bad["readiness"]["stock_ready"] is False
    assert st_bad["readiness"]["counts"]["stock_movements"] == 0
    assert st_bad["readiness"]["terminal_paired"] is True
    assert st_bad["readiness"]["terminal_synced"] is False
    assert st_bad["readiness"]["terminal_ready"] is False
    assert st_bad["readiness"]["last_terminal_sync_at_utc"] is None
    assert st_bad["readiness"]["ready_to_sell"] is False

    # Qualifying opening stock movement satisfies stock_ready
    good_mv = await client.post(
        "/inventory/movements",
        headers=hdrs,
        json={
            "branch_id": br["id"],
            "variant_id": prod["variant_id"],
            "movement_type": "RESTOCK",
            "quantity_delta": "25",
            "reason_code": "OPENING_STOCK",
            "notes": "Initial opening stock count",
        },
    )
    assert good_mv.status_code == 201

    # Still blocked on mark_complete until terminal runs bootstrap sync!
    blocked_complete = await client.patch(
        "/onboarding/state",
        headers=hdrs,
        json={"mark_complete": True},
    )
    assert blocked_complete.status_code == 409

    # Calling sync/ack alone (without bootstrap) must NOT satisfy terminal_synced
    ack_only = await client.post(
        "/sync/ack",
        headers=term_hdrs,
        json={"stream": "changes", "cursor": "eyJjdXJzb3IiOiIwIn0="},
    )
    assert ack_only.status_code == 200
    st_ack_only = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
    assert st_ack_only["readiness"]["terminal_synced"] is False
    assert st_ack_only["readiness"]["ready_to_sell"] is False

    # Now terminal runs real /sync/bootstrap -> terminal_synced & ready_to_sell turn True
    boot = await client.get("/sync/bootstrap", headers=term_hdrs)
    assert boot.status_code == 200
    st_ready = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
    assert st_ready["readiness"]["terminal_paired"] is True
    assert st_ready["readiness"]["terminal_synced"] is True
    assert st_ready["readiness"]["terminal_ready"] is True
    assert st_ready["readiness"]["counts"]["synced_terminals"] == 1
    assert st_ready["readiness"]["last_terminal_sync_at_utc"] is not None
    assert st_ready["readiness"]["ready_to_sell"] is True

    done_resp = await client.patch(
        "/onboarding/state",
        headers=hdrs,
        json={"mark_complete": True},
    )
    assert done_resp.status_code == 200
    assert done_resp.json()["data"]["onboarding_status"] == "completed"


@pytest.mark.asyncio
async def test_assisted_provisioning_platform_key_rotation_and_terminal_pairing(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    current_key = "PlatformOperatorSecretKey#2026!!"
    previous_key = "PreviousOperatorSecretKey#2025!!"
    monkeypatch.setenv("PLATFORM_ADMIN_API_KEY", current_key)
    monkeypatch.setenv("PLATFORM_ADMIN_API_KEY_PREVIOUS", previous_key)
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

        # 2. Assisted provisioning ignores X-Esisama-Operator-ID and derives identity server-side
        plat_create = await client.post(
            "/platform/tenants",
            headers={
                "X-Esisama-Platform-Key": current_key,
                "X-Esisama-Operator-Id": "spoofed-evil-operator",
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

        state_before = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
        assert state_before["readiness"]["terminal_created"] is True
        assert state_before["readiness"]["terminal_paired"] is False
        assert state_before["readiness"]["terminal_ready"] is False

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

        # Paired but not synced yet -> terminal_paired=True, terminal_synced=False
        state_paired_only = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
        assert state_paired_only["readiness"]["terminal_paired"] is True
        assert state_paired_only["readiness"]["terminal_synced"] is False
        assert state_paired_only["readiness"]["terminal_ready"] is False

        # New credential completes bootstrap sync -> terminal_ready=True
        new_cred_resp = await client.get(
            "/sync/bootstrap",
            headers={"X-Esisama-Terminal-Id": term_id, "X-Esisama-Terminal-Secret": new_secret},
        )
        assert new_cred_resp.status_code == 200

        state_synced = (await client.get("/onboarding/state", headers=hdrs)).json()["data"]
        assert state_synced["readiness"]["terminal_ready"] is True

        # 6. Previous rotated key works and derives its own server-side identity
        plat_revoke = await client.post(
            f"/platform/tenants/{tenant_id}/terminals/{term_id}/revoke",
            headers={
                "X-Esisama-Platform-Key": previous_key,
                "X-Esisama-Operator-Id": "another-spoof-attempt",
            },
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
        await set_tenant_rls(db_session, tenant_id)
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

        # Verify audit events recorded server-derived key identities and NEVER the spoofed header
        detail = (
            await client.get(
                f"/platform/tenants/{tenant_id}",
                headers={"X-Esisama-Platform-Key": current_key},
            )
        ).json()["data"]
        actions = {e["action"]: e for e in detail["audit_events"]}
        assert "TERMINAL_PAIRED" in actions
        assert "PLATFORM_TERMINAL_REVOKED" in actions
        assert (
            actions["TENANT_PROVISIONED"]["metadata"]["operator_id"]
            == f"service:key_{sha256_hex(current_key)[:8]}"
        )
        assert (
            actions["PLATFORM_TERMINAL_REVOKED"]["metadata"]["operator_id"]
            == f"service:key_{sha256_hex(previous_key)[:8]}"
        )
    finally:
        monkeypatch.delenv("PLATFORM_ADMIN_API_KEY", raising=False)
        monkeypatch.delenv("PLATFORM_ADMIN_API_KEY_PREVIOUS", raising=False)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_platform_operator_jwt_auth_logout_rbac_and_anti_spoofing(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """
    Verify dedicated platform operator identity:
    - `cli.py seed` seeds `ops@esisama.local` (`super_admin`) and genuine pilot readiness.
    - JWT login/me/logout + session revocation.
    - RBAC: `support_readonly` forbidden on writes; `onboarding_operator` forbidden on operators.
    - Anti-spoofing: `X-Esisama-Operator-ID` is ignored; audit records operator email.
    """
    seed_res = await seed_pilot_data(db_session)
    await db_session.commit()

    # Seeded pilot tenant should have genuine readiness=True
    pilot_login = await client.post(
        "/auth/login",
        json={"email": seed_res["admin_email"], "password": "EsisamaAdmin!2026"},
    )
    assert pilot_login.status_code == 200
    pilot_hdrs = {"Authorization": f"Bearer {pilot_login.json()['data']['access_token']}"}
    pilot_onb = (await client.get("/onboarding/state", headers=pilot_hdrs)).json()["data"]
    assert pilot_onb["readiness"]["terminal_paired"] is True
    assert pilot_onb["readiness"]["terminal_synced"] is True
    assert pilot_onb["readiness"]["ready_to_sell"] is True

    # Tenant user JWT must be rejected by platform endpoints (token_type isolation)
    tenant_on_plat = await client.get("/platform/auth/me", headers=pilot_hdrs)
    assert tenant_on_plat.status_code == 401

    # Login as seeded super_admin operator
    ops_login = await client.post(
        "/platform/auth/login",
        json={"email": "ops@esisama.local", "password": "EsisamaOps!2026"},
    )
    assert ops_login.status_code == 200, ops_login.text
    ops_token = ops_login.json()["data"]["access_token"]
    assert ops_login.json()["data"]["operator"]["role"] == "super_admin"
    super_hdrs = {"Authorization": f"Bearer {ops_token}"}

    me_resp = await client.get("/platform/auth/me", headers=super_hdrs)
    assert me_resp.status_code == 200
    assert me_resp.json()["data"]["operator"]["email"] == "ops@esisama.local"

    # super_admin creates onboarding_operator & support_readonly
    onb_op_resp = await client.post(
        "/platform/operators",
        headers=super_hdrs,
        json={
            "email": "onboarding@esisama.local",
            "full_name": "Onboarding Ops",
            "password": "OnboardingPass!2026",
            "role": "onboarding_operator",
        },
    )
    assert onb_op_resp.status_code == 201

    ro_op_resp = await client.post(
        "/platform/operators",
        headers=super_hdrs,
        json={
            "email": "support@esisama.local",
            "full_name": "Support Readonly",
            "password": "SupportPass!2026",
            "role": "support_readonly",
        },
    )
    assert ro_op_resp.status_code == 201

    onb_token = (
        await client.post(
            "/platform/auth/login",
            json={"email": "onboarding@esisama.local", "password": "OnboardingPass!2026"},
        )
    ).json()["data"]["access_token"]
    onb_hdrs = {"Authorization": f"Bearer {onb_token}"}

    ro_token = (
        await client.post(
            "/platform/auth/login",
            json={"email": "support@esisama.local", "password": "SupportPass!2026"},
        )
    ).json()["data"]["access_token"]
    ro_hdrs = {"Authorization": f"Bearer {ro_token}"}

    # onboarding_operator cannot create operators (super_admin only)
    forbid_op = await client.post(
        "/platform/operators",
        headers=onb_hdrs,
        json={
            "email": "rogue@esisama.local",
            "full_name": "Rogue",
            "password": "RoguePass!2026",
            "role": "super_admin",
        },
    )
    assert forbid_op.status_code == 403

    # onboarding_operator provisions tenant with spoofed X-Esisama-Operator-Id header -> ignored!
    created = await client.post(
        "/platform/tenants",
        headers={**onb_hdrs, "X-Esisama-Operator-Id": "spoofed-super-admin"},
        json={
            "business_name": "Kumasi Assisted Mart",
            "owner_email": "owner@kumasiassisted.gh",
            "owner_full_name": "Yaw Boateng",
            "owner_phone": "+233244556677",
        },
    )
    assert created.status_code == 201
    created_tid = created.json()["data"]["tenant_id"]

    # support_readonly CAN read tenant list & detail, but is FORBIDDEN on all write operations
    ro_list = await client.get("/platform/tenants", headers=ro_hdrs)
    assert ro_list.status_code == 200
    ro_detail = await client.get(f"/platform/tenants/{created_tid}", headers=ro_hdrs)
    assert ro_detail.status_code == 200

    # Verify audit event recorded `onboarding@esisama.local`, NOT `spoofed-super-admin`
    prov_event = next(
        e for e in ro_detail.json()["data"]["audit_events"] if e["action"] == "TENANT_PROVISIONED"
    )
    assert prov_event["metadata"]["operator_id"] == "onboarding@esisama.local"

    for method, path, body in (
        (
            "POST",
            "/platform/tenants",
            {
                "business_name": "Blocked Shop",
                "owner_email": "blocked@ro.gh",
                "owner_full_name": "Blocked",
            },
        ),
        ("POST", f"/platform/tenants/{created_tid}/activation-link", None),
        ("POST", f"/platform/tenants/{created_tid}/suspend", None),
        ("POST", f"/platform/tenants/{created_tid}/reactivate", None),
        ("POST", f"/platform/tenants/{created_tid}/terminals/{uuid7()}/revoke", None),
        (
            "POST",
            "/platform/operators",
            {
                "email": "x@esisama.local",
                "full_name": "X",
                "password": "Password!2026",
                "role": "support_readonly",
            },
        ),
    ):
        resp = await client.request(method, path, headers=ro_hdrs, json=body)
        assert resp.status_code == 403, f"support_readonly should be forbidden on {method} {path}"

    # Logout revokes session immediately
    logout_resp = await client.post("/platform/auth/logout", headers=super_hdrs)
    assert logout_resp.status_code == 200
    assert logout_resp.json()["data"]["logged_out"] is True

    after_logout = await client.get("/platform/auth/me", headers=super_hdrs)
    assert after_logout.status_code == 401
