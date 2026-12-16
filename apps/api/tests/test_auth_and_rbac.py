import pytest
from app.core.config import get_settings
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import create_tenant_fixture


@pytest.mark.asyncio
async def test_auth_refresh_rotation_and_reuse_detection(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="auth-mart",
        name="Auth Mart",
        branch_code="AUTH1",
        term_code="T01",
        admin_email="admin@auth.test",
        cashier_email="cashier@auth.test",
    )

    login_resp = await client.post(
        "/auth/login",
        json={"email": t["admin_email"], "password": "AdminPass!2026"},
    )
    assert login_resp.status_code == 200
    data = login_resp.json()["data"]
    access_1 = data["access_token"]
    refresh_1 = data["refresh_token"]

    me_resp = await client.get("/auth/me", headers={"Authorization": f"Bearer {access_1}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["data"]["tenant"]["id"] == str(t["tenant_id"])

    # Rotate refresh token once
    rot_resp = await client.post("/auth/refresh", json={"refresh_token": refresh_1})
    assert rot_resp.status_code == 200
    refresh_2 = rot_resp.json()["data"]["refresh_token"]
    assert refresh_2 != refresh_1

    # Replay revoked refresh_1 -> reuse detected, entire token family revoked
    replay_resp = await client.post("/auth/refresh", json={"refresh_token": refresh_1})
    assert replay_resp.status_code == 401
    assert replay_resp.json()["error"]["code"] == "AUTH_TOKEN_REUSE_DETECTED"

    # Now even refresh_2 from the same family is revoked
    after_replay = await client.post("/auth/refresh", json={"refresh_token": refresh_2})
    assert after_replay.status_code == 401


@pytest.mark.asyncio
async def test_rbac_blocks_cashier_privileged_actions_and_rate_limits_login(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t = await create_tenant_fixture(
        db_session,
        slug="rbac-mart",
        name="RBAC Mart",
        branch_code="RBAC1",
        term_code="T01",
        admin_email="admin@rbac.test",
        cashier_email="cashier@rbac.test",
    )

    c_login = await client.post(
        "/auth/login",
        json={"email": t["cashier_email"], "password": "CashierPass!2026"},
    )
    assert c_login.status_code == 200
    c_headers = {"Authorization": f"Bearer {c_login.json()['data']['access_token']}"}

    # Cashier cannot create products, adjust inventory, or view audit logs
    prod_resp = await client.post(
        "/products",
        headers=c_headers,
        json={"name": "Blocked", "sku": "BLK-1", "unit_price": "10.00"},
    )
    assert prod_resp.status_code == 403
    assert prod_resp.json()["error"]["code"] == "FORBIDDEN_MISSING_PERMISSION"

    adj_resp = await client.post(
        "/inventory/movements",
        headers=c_headers,
        json={
            "branch_id": str(t["branch_id"]),
            "variant_id": str(t["variant_id"]),
            "movement_type": "ADJUSTMENT",
            "quantity_delta": "5.000",
            "reason_code": "COUNT",
        },
    )
    assert adj_resp.status_code == 403

    audit_resp = await client.get("/audit/events", headers=c_headers)
    assert audit_resp.status_code == 403

    # Rate limiter triggers 429 on excessive login attempts
    limit = get_settings().rate_limit_auth_requests
    for _ in range(limit):
        await client.post(
            "/auth/login",
            json={"email": "wrong@rbac.test", "password": "WrongPassword123"},
        )
    blocked = await client.post(
        "/auth/login",
        json={"email": "wrong@rbac.test", "password": "WrongPassword123"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "RATE_LIMITED"
