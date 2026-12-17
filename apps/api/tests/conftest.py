import asyncio
import os
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from app.core.config import get_settings
from app.core.db import (
    bootstrap_tenant_record,
    get_engine,
    get_session_factory,
    reset_db_engine,
)
from app.core.email import reset_email_outbox
from app.core.middleware import rate_limiter
from app.core.security import hash_password, hash_pin_offline_scrypt
from app.core.time import utc_now
from app.main import create_app
from app.modules.access.constants import ensure_rbac_seeded
from app.modules.access.models import TenantMembership, UserRole
from app.modules.branches.models import Branch, Register, Terminal, TerminalCredential
from app.modules.catalogue.models import (
    PriceList,
    Product,
    ProductBarcode,
    ProductPrice,
    ProductVariant,
    TaxConfiguration,
)
from app.modules.identity.models import User
from app.modules.inventory.service import apply_stock_movement
from app.modules.subscriptions.models import Plan, Subscription
from app.modules.tenancy.models import Tenant, TenantSettings
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

API_ROOT = Path(__file__).resolve().parents[1]

TRUNCATE_TABLES = [
    "email_delivery_attempts",
    "email_outbox",
    "platform_operator_sessions",
    "platform_operators",
    "catalogue_import_batches",
    "terminal_pairing_codes",
    "owner_activation_tokens",
    "email_verification_tokens",
    "audit_events",
    "idempotency_records",
    "sync_quarantine",
    "sync_conflicts",
    "sync_operations",
    "sync_cursors",
    "sync_sessions",
    "sync_devices",
    "fiscal_submission_attempts",
    "fiscal_submissions",
    "webhook_deliveries",
    "payment_allocations",
    "payment_reconciliations",
    "payment_events",
    "payments",
    "voids",
    "refunds",
    "return_items",
    "returns",
    "sale_taxes",
    "sale_discounts",
    "sale_items",
    "sales",
    "cash_movements",
    "cash_shifts",
    "customers",
    "inventory_reconciliation_alerts",
    "stock_adjustments",
    "stock_balances",
    "stock_movements",
    "tax_configurations",
    "product_prices",
    "price_lists",
    "product_barcodes",
    "product_variants",
    "products",
    "categories",
    "entitlement_snapshots",
    "subscription_momo_payments",
    "subscription_events",
    "subscriptions",
    "plans",
    "terminal_credentials",
    "terminals",
    "registers",
    "user_roles",
    "branches",
    "role_permissions",
    "permissions",
    "roles",
    "tenant_memberships",
    "refresh_tokens",
    "users",
    "tenant_settings",
    "tenants",
]


def get_alembic_config() -> Config:
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_ROOT / "alembic"))
    return cfg


@pytest.fixture(scope="session", autouse=True)
def run_alembic_migrations() -> None:
    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault(
        "DATABASE_URL",
        "postgresql+psycopg://esisama:esisama_dev_password@127.0.0.1:5432/esisama_test",
    )
    get_settings.cache_clear()
    reset_db_engine()
    command.upgrade(get_alembic_config(), "head")


@pytest_asyncio.fixture(autouse=True)
async def clean_database() -> AsyncIterator[None]:
    await rate_limiter.reset()
    reset_email_outbox()
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.execute(
            text(f"TRUNCATE TABLE {', '.join(TRUNCATE_TABLES)} RESTART IDENTITY CASCADE")
        )
    yield
    await rate_limiter.reset()
    reset_email_outbox()


@pytest_asyncio.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


@pytest_asyncio.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver/api/v1") as ac:
        yield ac


async def create_tenant_fixture(
    session: AsyncSession,
    *,
    slug: str,
    name: str,
    branch_code: str,
    term_code: str,
    admin_email: str,
    cashier_email: str,
    cashier_pin: str = "1234",
    max_branches: int = 2,
    max_terminals: int = 4,
    max_users: int = 15,
) -> dict[str, Any]:
    roles = await ensure_rbac_seeded(session)
    now = utc_now()

    tax_cfg = (
        await session.execute(
            text(
                "SELECT id FROM tax_configurations "
                "WHERE tenant_id IS NULL AND code = 'GH_ACT_1151_2026' LIMIT 1"
            )
        )
    ).scalar_one_or_none()
    if tax_cfg is None:
        tc = TaxConfiguration(
            tenant_id=None,
            jurisdiction="GH",
            code="GH_ACT_1151_2026",
            name="Ghana Act 1151 Standard",
            vat_rate_bps=1500,
            nhil_rate_bps=250,
            getfund_rate_bps=250,
            effective_from_utc=datetime(2026, 1, 1, tzinfo=UTC),
            is_active=True,
        )
        session.add(tc)
        await session.flush()
        tax_cfg_id = tc.id
    else:
        tax_cfg_id = uuid.UUID(str(tax_cfg))

    plan_code = f"plan-{slug}"
    plan = Plan(
        code=plan_code,
        name=f"Plan {slug}",
        currency="GHS",
        price_amount=Decimal("250.00"),
        billing_interval="monthly",
        limits_json={
            "max_branches": max_branches,
            "max_terminals": max_terminals,
            "max_users": max_users,
        },
        features_json={"gra_evat_enabled": True, "momo_enabled": True, "woocommerce_sync": False},
        is_active=True,
    )
    session.add(plan)
    await session.flush()

    tenant_id = await bootstrap_tenant_record(
        session, slug=slug, name=name, country_code="GH", currency_code="GHS"
    )
    tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()

    session.add(
        TenantSettings(
            tenant_id=tenant.id,
            prices_include_tax=True,
            default_tax_config_id=tax_cfg_id,
            allow_momo_supervisor_override=True,
        )
    )
    session.add(
        Subscription(
            tenant_id=tenant.id,
            plan_id=plan.id,
            status="active",
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
            grace_until=now + timedelta(days=37),
        )
    )

    branch = Branch(tenant_id=tenant.id, code=branch_code, name=f"{name} Main")
    session.add(branch)
    await session.flush()

    reg = Register(tenant_id=tenant.id, branch_id=branch.id, code="REG01", name="Till 1")
    session.add(reg)
    await session.flush()

    term = Terminal(
        tenant_id=tenant.id,
        branch_id=branch.id,
        register_id=reg.id,
        code=term_code,
        device_name=f"{name} POS",
        status="active",
        paired_at=now,
    )
    session.add(term)
    await session.flush()

    term_secret = f"est_test_{slug}_secret_123456"
    session.add(
        TerminalCredential(
            tenant_id=tenant.id,
            terminal_id=term.id,
            key_prefix=term_secret[:12],
            secret_hash=hash_password(term_secret),
            status="active",
        )
    )

    admin = User(
        email=admin_email,
        full_name=f"Admin {slug}",
        password_hash=hash_password("AdminPass!2026"),
        is_active=True,
        email_verified_at=now,
    )
    session.add(admin)
    await session.flush()
    admin_pin_hash, admin_pin_salt = hash_pin_offline_scrypt("9999")
    admin_mem = TenantMembership(
        tenant_id=tenant.id,
        user_id=admin.id,
        status="active",
        pin_hash=admin_pin_hash,
        pin_salt=admin_pin_salt,
    )
    session.add(admin_mem)
    await session.flush()
    session.add(
        UserRole(tenant_id=tenant.id, membership_id=admin_mem.id, role_id=roles["owner"].id)
    )

    cashier = User(
        email=cashier_email,
        full_name=f"Cashier {slug}",
        password_hash=hash_password("CashierPass!2026"),
        is_active=True,
        email_verified_at=now,
    )
    session.add(cashier)
    await session.flush()
    c_pin_hash, c_pin_salt = hash_pin_offline_scrypt(cashier_pin)
    cashier_mem = TenantMembership(
        tenant_id=tenant.id,
        user_id=cashier.id,
        status="active",
        pin_hash=c_pin_hash,
        pin_salt=c_pin_salt,
    )
    session.add(cashier_mem)
    await session.flush()
    session.add(
        UserRole(
            tenant_id=tenant.id,
            membership_id=cashier_mem.id,
            role_id=roles["cashier"].id,
            branch_id=branch.id,
        )
    )

    pl = PriceList(tenant_id=tenant.id, name="Default", currency="GHS", is_default=True)
    session.add(pl)
    await session.flush()

    prod = Product(
        tenant_id=tenant.id,
        name=f"Malta Guinness ({slug})",
        status="active",
        tax_class="standard",
        track_inventory=True,
        version=1,
    )
    session.add(prod)
    await session.flush()
    var = ProductVariant(
        tenant_id=tenant.id,
        product_id=prod.id,
        sku=f"SKU-{slug.upper()}-01",
        name="330ml Can",
        cost_price=Decimal("8.00"),
        version=1,
    )
    session.add(var)
    await session.flush()
    session.add(
        ProductBarcode(
            tenant_id=tenant.id,
            variant_id=var.id,
            barcode=f"6034000{slug[:4].upper()}1",
            is_primary=True,
        )
    )
    session.add(
        ProductPrice(
            tenant_id=tenant.id,
            price_list_id=pl.id,
            variant_id=var.id,
            unit_price=Decimal("12.00"),
            effective_from_utc=now,
            version=1,
        )
    )
    await apply_stock_movement(
        session,
        tenant_id=tenant.id,
        branch_id=branch.id,
        variant_id=var.id,
        movement_type="RESTOCK",
        quantity_delta=Decimal("10.000"),
        reference_type="seed",
        reference_id=tenant.id,
        reason="Initial stock",
        actor_id=admin.id,
    )
    await session.commit()

    return {
        "tenant_id": tenant.id,
        "branch_id": branch.id,
        "branch_code": branch.code,
        "register_id": reg.id,
        "terminal_id": term.id,
        "terminal_code": term.code,
        "terminal_secret": term_secret,
        "admin_id": admin.id,
        "admin_email": admin_email,
        "cashier_id": cashier.id,
        "cashier_email": cashier_email,
        "product_id": prod.id,
        "variant_id": var.id,
        "tax_config_id": tax_cfg_id,
    }
