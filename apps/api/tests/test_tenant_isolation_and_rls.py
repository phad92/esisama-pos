import uuid

import pytest
from app.core.db import get_engine
from app.core.uuidv7 import uuid7
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import create_tenant_fixture


async def _login(
    client: AsyncClient, email: str, password: str, tenant_id: uuid.UUID | None = None
) -> str:
    payload: dict[str, object] = {"email": email, "password": password}
    if tenant_id is not None:
        payload["tenant_id"] = str(tenant_id)
    resp = await client.post("/auth/login", json=payload)
    assert resp.status_code == 200, resp.text
    return str(resp.json()["data"]["access_token"])


@pytest.mark.asyncio
async def test_cross_tenant_api_isolation_attacks(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    t_a = await create_tenant_fixture(
        db_session,
        slug="alpha",
        name="Alpha Mart",
        branch_code="ALP01",
        term_code="T01",
        admin_email="admin@alpha.test",
        cashier_email="cashier@alpha.test",
    )
    t_b = await create_tenant_fixture(
        db_session,
        slug="beta",
        name="Beta Mart",
        branch_code="BET01",
        term_code="T01",
        admin_email="admin@beta.test",
        cashier_email="cashier@beta.test",
    )

    # 1. Forged tenant_id on login is rejected (403)
    forged_login = await client.post(
        "/auth/login",
        json={
            "email": t_a["admin_email"],
            "password": "AdminPass!2026",
            "tenant_id": str(t_b["tenant_id"]),
        },
    )
    assert forged_login.status_code == 403
    assert forged_login.json()["error"]["code"] == "TENANT_ACCESS_DENIED"

    token_a = await _login(client, t_a["admin_email"], "AdminPass!2026")
    token_b = await _login(client, t_b["admin_email"], "AdminPass!2026")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # 2. Tenant B opens shift and completes a sale
    shift_b_resp = await client.post(
        "/shifts/open",
        headers=headers_b,
        json={"terminal_id": str(t_b["terminal_id"]), "opening_float": "100.00"},
    )
    assert shift_b_resp.status_code == 201
    shift_b_id = shift_b_resp.json()["data"]["shift_id"]

    sale_b_resp = await client.post(
        "/sales",
        headers={**headers_b, "Idempotency-Key": str(uuid7())},
        json={
            "terminal_id": str(t_b["terminal_id"]),
            "shift_id": shift_b_id,
            "cashier_id": str(t_b["admin_id"]),
            "items": [
                {"variant_id": str(t_b["variant_id"]), "quantity": 1, "unit_price_minor": 1200}
            ],
            "payments": [{"method": "CASH", "amount_minor": 1200, "received_minor": 1200}],
        },
    )
    assert sale_b_resp.status_code == 201
    sale_b_id = sale_b_resp.json()["data"]["sale_id"]

    # 3. Tenant A tries to read Tenant B's product list (sees only Alpha product)
    prods_a = await client.get("/products", headers=headers_a)
    assert prods_a.status_code == 200
    assert all(p["product_id"] != str(t_b["product_id"]) for p in prods_a.json()["data"])

    # 4. Tenant A tries to read Tenant B's sale by guessed ID -> 404
    read_sale_b = await client.get(f"/sales/{sale_b_id}", headers=headers_a)
    assert read_sale_b.status_code == 404

    # 5. Tenant A tries to update Tenant B's product -> 404
    patch_prod_b = await client.patch(
        f"/products/{t_b['product_id']}",
        headers=headers_a,
        json={"name": "Hijacked Product"},
    )
    assert patch_prod_b.status_code == 404

    # 6. Tenant A tries to void or return Tenant B's sale -> 404
    void_b = await client.post(
        f"/sales/{sale_b_id}/void",
        headers=headers_a,
        json={"reason": "Cross-tenant void attempt"},
    )
    assert void_b.status_code == 404

    # 7. Tenant A tries to rotate Tenant B's terminal secret -> 404
    rotate_b = await client.post(
        f"/terminals/{t_b['terminal_id']}/rotate-secret",
        headers=headers_a,
    )
    assert rotate_b.status_code == 404

    # 8. Tenant A passing Tenant B's sale_id into POST /sales -> 409 ID_COLLISION_OR_TENANT_MISMATCH
    forged_sale = await client.post(
        "/sales",
        headers={**headers_a, "Idempotency-Key": str(uuid7())},
        json={
            "sale_id": sale_b_id,
            "terminal_id": str(t_a["terminal_id"]),
            "shift_id": str(uuid7()),
            "cashier_id": str(t_a["admin_id"]),
            "items": [
                {"variant_id": str(t_a["variant_id"]), "quantity": 1, "unit_price_minor": 1200}
            ],
            "payments": [{"method": "CASH", "amount_minor": 1200, "received_minor": 1200}],
        },
    )
    assert forged_sale.status_code == 409
    assert forged_sale.json()["error"]["code"] == "ID_COLLISION_OR_TENANT_MISMATCH"


@pytest.mark.asyncio
async def test_postgresql_rls_enforced_for_esisama_app_role(db_session: AsyncSession) -> None:
    """Directly verify PostgreSQL FORCE ROW LEVEL SECURITY blocks cross-tenant reads & writes."""
    t_a = await create_tenant_fixture(
        db_session,
        slug="rls-a",
        name="RLS A",
        branch_code="RLSA1",
        term_code="T01",
        admin_email="a@rls.test",
        cashier_email="ca@rls.test",
    )
    t_b = await create_tenant_fixture(
        db_session,
        slug="rls-b",
        name="RLS B",
        branch_code="RLSB1",
        term_code="T01",
        admin_email="b@rls.test",
        cashier_email="cb@rls.test",
    )

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL ROLE esisama_app"))

        # Without tenant context, products query returns 0 rows
        rows_none = (await conn.execute(text("SELECT id FROM products"))).all()
        assert rows_none == []

        # With Tenant A context, only Tenant A products are visible
        await conn.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"),
            {"tid": str(t_a["tenant_id"])},
        )
        rows_a = (await conn.execute(text("SELECT id, tenant_id FROM products"))).all()
        assert len(rows_a) == 1
        assert str(rows_a[0].tenant_id) == str(t_a["tenant_id"])

        # Attempting to insert a row for Tenant B while context is Tenant A fails RLS WITH CHECK
        with pytest.raises(DBAPIError):
            await conn.execute(
                text(
                    "INSERT INTO categories (id, tenant_id, name, sort_order, version) "
                    "VALUES (:id, :tid, 'Evil', 0, 1)"
                ),
                {"id": str(uuid7()), "tid": str(t_b["tenant_id"])},
            )
