import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db_registry  # noqa: F401
from app.core.config import get_settings
from app.core.db import bootstrap_tenant_record, get_session_factory, set_tenant_rls
from app.core.security import (
    generate_opaque_token,
    hash_password,
    hash_pin_offline_scrypt,
)
from app.core.time import utc_now
from app.modules.access.constants import ensure_rbac_seeded
from app.modules.access.models import TenantMembership, UserRole
from app.modules.branches.models import Branch, Register, Terminal, TerminalCredential
from app.modules.catalogue.models import (
    Category,
    PriceList,
    Product,
    ProductBarcode,
    ProductPrice,
    ProductVariant,
    TaxConfiguration,
)
from app.modules.identity.models import User
from app.modules.inventory.service import apply_stock_movement
from app.modules.onboarding.email_outbox import process_email_outbox_once
from app.modules.onboarding.service import ONBOARDING_STEP_KEYS, provision_tenant_transactional
from app.modules.platform.models import PlatformOperator
from app.modules.platform.service import VALID_PLATFORM_ROLES, create_platform_operator
from app.modules.subscriptions.models import Plan, Subscription
from app.modules.synchronisation.models import SyncDevice
from app.modules.tenancy.models import Tenant, TenantSettings


async def seed_pilot_data(session: AsyncSession) -> dict[str, str]:
    """
    Idempotently bootstrap an initial Ghanaian pilot tenant with:
    - Ghana Act 1151 tax config (15% VAT, 2.5% NHIL, 2.5% GETFund)
    - Prepaid active plan & subscription
    - Pilot tenant, branch ACC01, register REG01, terminal T01 + API credential
    - Admin user + Cashier user with PIN
    - Sample categories, products, variants, barcodes, prices, and opening stock
    """
    roles = await ensure_rbac_seeded(session)
    now = utc_now()

    # 1. Global Ghana Act 1151 tax configuration
    tax_cfg = (
        await session.execute(
            select(TaxConfiguration).where(
                TaxConfiguration.tenant_id.is_(None),
                TaxConfiguration.code == "GH_ACT_1151_2026",
            )
        )
    ).scalar_one_or_none()
    if tax_cfg is None:
        tax_cfg = TaxConfiguration(
            tenant_id=None,
            jurisdiction="GH",
            code="GH_ACT_1151_2026",
            name="Ghana Act 1151 Standard Levy & VAT (15% VAT + 2.5% NHIL + 2.5% GETFund)",
            vat_rate_bps=1500,
            nhil_rate_bps=250,
            getfund_rate_bps=250,
            effective_from_utc=datetime(2026, 1, 1, tzinfo=UTC),
            effective_to_utc=None,
            is_active=True,
        )
        session.add(tax_cfg)
        await session.flush()

    # 2. Prepaid Pilot Plan
    plan = (
        await session.execute(select(Plan).where(Plan.code == "retail-pilot-gh"))
    ).scalar_one_or_none()
    if plan is None:
        plan = Plan(
            code="retail-pilot-gh",
            name="Esisama Retail Pilot (Ghana)",
            currency="GHS",
            price_amount=Decimal("250.00"),
            billing_interval="monthly",
            limits_json={"max_branches": 2, "max_terminals": 4, "max_users": 15},
            features_json={
                "gra_evat_enabled": True,
                "momo_enabled": True,
                "woocommerce_sync": False,
            },
            is_active=True,
        )
        session.add(plan)
        await session.flush()

    # 3. Pilot Tenant
    tenant = (
        await session.execute(select(Tenant).where(Tenant.slug == "accra-pilot-mart"))
    ).scalar_one_or_none()
    if tenant is None:
        tid = await bootstrap_tenant_record(
            session,
            slug="accra-pilot-mart",
            name="Accra Pilot Mart Ltd",
            country_code="GH",
            currency_code="GHS",
            tin="C0001234567",
            business_type="general_retail",
            contact_email="admin@esisama.local",
            contact_phone="+233240000001",
        )
        tenant = (await session.execute(select(Tenant).where(Tenant.id == tid))).scalar_one()

    await set_tenant_rls(session, tenant.id)

    t_settings = (
        await session.execute(select(TenantSettings).where(TenantSettings.tenant_id == tenant.id))
    ).scalar_one_or_none()
    if t_settings is None:
        t_settings = TenantSettings(
            tenant_id=tenant.id,
            prices_include_tax=True,
            default_tax_config_id=tax_cfg.id,
            receipt_footer="Thank you for shopping at Accra Pilot Mart!",
            allow_momo_supervisor_override=True,
            onboarding_status="completed",
            onboarding_current_step="ready_to_sell",
            onboarding_completed_steps_json=list(ONBOARDING_STEP_KEYS),
            onboarding_completed_at=now,
            inventory_tracking_enabled=True,
        )
        session.add(t_settings)

    sub = (
        await session.execute(
            select(Subscription).where(Subscription.tenant_id == tenant.id).limit(1)
        )
    ).scalar_one_or_none()
    if sub is None:
        period_end = now + timedelta(days=30)
        sub = Subscription(
            tenant_id=tenant.id,
            plan_id=plan.id,
            status="active",
            current_period_start=now,
            current_period_end=period_end,
            grace_until=period_end + timedelta(days=7),
        )
        session.add(sub)

    # 4. Branch, Register, Terminal
    branch = (
        await session.execute(
            select(Branch).where(Branch.tenant_id == tenant.id, Branch.code == "ACC01")
        )
    ).scalar_one_or_none()
    if branch is None:
        branch = Branch(
            tenant_id=tenant.id,
            code="ACC01",
            name="Osu Oxford Street Branch",
            address="Oxford Street, Osu, Accra",
            phone="+233200000001",
        )
        session.add(branch)
        await session.flush()

    register = (
        await session.execute(
            select(Register).where(
                Register.tenant_id == tenant.id,
                Register.branch_id == branch.id,
                Register.code == "REG01",
            )
        )
    ).scalar_one_or_none()
    if register is None:
        register = Register(
            tenant_id=tenant.id,
            branch_id=branch.id,
            code="REG01",
            name="Front Counter Till 1",
        )
        session.add(register)
        await session.flush()

    terminal = (
        await session.execute(
            select(Terminal).where(
                Terminal.tenant_id == tenant.id,
                Terminal.branch_id == branch.id,
                Terminal.code == "T01",
            )
        )
    ).scalar_one_or_none()
    terminal_secret = "already-provisioned"
    if terminal is None:
        terminal = Terminal(
            tenant_id=tenant.id,
            branch_id=branch.id,
            register_id=register.id,
            code="T01",
            device_name="Osu Counter Desktop 01",
            status="active",
            paired_at=now,
            last_seen_at=now,
        )
        session.add(terminal)
        await session.flush()

        terminal_secret = f"est_{generate_opaque_token(24)}"
        session.add(
            TerminalCredential(
                tenant_id=tenant.id,
                terminal_id=terminal.id,
                key_prefix=terminal_secret[:12],
                secret_hash=hash_password(terminal_secret),
                status="active",
            )
        )
    elif terminal.last_seen_at is None:
        terminal.last_seen_at = now

    sync_dev = (
        await session.execute(
            select(SyncDevice).where(
                SyncDevice.tenant_id == tenant.id,
                SyncDevice.terminal_id == terminal.id,
            )
        )
    ).scalar_one_or_none()
    if sync_dev is None:
        session.add(
            SyncDevice(
                tenant_id=tenant.id,
                terminal_id=terminal.id,
                client_version="1.0.0",
                schema_version=1,
                last_sync_at=now,
                last_successful_bootstrap_at=now,
                last_catalogue_sync_at=now,
                last_cashier_sync_at=now,
                last_sync_status="ok",
                last_seen_at=now,
            )
        )
    elif sync_dev.last_sync_status != "ok":
        sync_dev.last_sync_at = now
        sync_dev.last_successful_bootstrap_at = sync_dev.last_successful_bootstrap_at or now
        sync_dev.last_catalogue_sync_at = sync_dev.last_catalogue_sync_at or now
        sync_dev.last_cashier_sync_at = sync_dev.last_cashier_sync_at or now
        sync_dev.last_sync_status = "ok"
        sync_dev.last_seen_at = sync_dev.last_seen_at or now

    # 5. Admin User & Cashier User with PIN
    admin_email = "admin@esisama.local"
    admin_user = (
        await session.execute(select(User).where(func.lower(User.email) == admin_email))
    ).scalar_one_or_none()
    if admin_user is None:
        admin_user = User(
            email=admin_email,
            phone="+233240000001",
            full_name="Kwame Mensah (Owner)",
            password_hash=hash_password("EsisamaAdmin!2026"),
            is_active=True,
            email_verified_at=now,
        )
        session.add(admin_user)
        await session.flush()

    admin_member = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant.id,
                TenantMembership.user_id == admin_user.id,
            )
        )
    ).scalar_one_or_none()
    if admin_member is None:
        p_hash, p_salt = hash_pin_offline_scrypt("9999")
        admin_member = TenantMembership(
            tenant_id=tenant.id,
            user_id=admin_user.id,
            status="active",
            pin_hash=p_hash,
            pin_salt=p_salt,
            pin_version=1,
        )
        session.add(admin_member)
        await session.flush()
        session.add(
            UserRole(
                tenant_id=tenant.id,
                membership_id=admin_member.id,
                role_id=roles["owner"].id,
                branch_id=None,
            )
        )

    cashier_email = "cashier@esisama.local"
    cashier_user = (
        await session.execute(select(User).where(func.lower(User.email) == cashier_email))
    ).scalar_one_or_none()
    if cashier_user is None:
        cashier_user = User(
            email=cashier_email,
            phone="+233240000002",
            full_name="Ama Boateng (Cashier)",
            password_hash=hash_password("EsisamaCashier!2026"),
            is_active=True,
            email_verified_at=now,
        )
        session.add(cashier_user)
        await session.flush()

    cashier_member = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant.id,
                TenantMembership.user_id == cashier_user.id,
            )
        )
    ).scalar_one_or_none()
    if cashier_member is None:
        c_hash, c_salt = hash_pin_offline_scrypt("1234")
        cashier_member = TenantMembership(
            tenant_id=tenant.id,
            user_id=cashier_user.id,
            status="active",
            pin_hash=c_hash,
            pin_salt=c_salt,
            pin_version=1,
        )
        session.add(cashier_member)
        await session.flush()
        session.add(
            UserRole(
                tenant_id=tenant.id,
                membership_id=cashier_member.id,
                role_id=roles["cashier"].id,
                branch_id=branch.id,
            )
        )

    # 6. Sample Catalogue, Barcodes, Prices & Initial Stock
    cat = (
        await session.execute(
            select(Category).where(Category.tenant_id == tenant.id, Category.name == "Beverages")
        )
    ).scalar_one_or_none()
    if cat is None:
        cat = Category(tenant_id=tenant.id, name="Beverages", sort_order=1)
        session.add(cat)
        await session.flush()

    pl = (
        await session.execute(
            select(PriceList).where(
                PriceList.tenant_id == tenant.id, PriceList.is_default.is_(True)
            )
        )
    ).scalar_one_or_none()
    if pl is None:
        pl = PriceList(
            tenant_id=tenant.id, name="Default Retail Price List", currency="GHS", is_default=True
        )
        session.add(pl)
        await session.flush()

    samples = [
        (
            "MLT-500",
            "Malta Guinness 330ml Can",
            "6034000000011",
            Decimal("12.00"),
            "standard",
            Decimal("50.000"),
        ),
        (
            "WTR-1500",
            "Voltic Mineral Water 1.5L",
            "6034000000028",
            Decimal("8.50"),
            "standard",
            Decimal("100.000"),
        ),
        (
            "RICE-5KG",
            "Royal Aroma Jasmine Rice 5kg",
            "6034000000035",
            Decimal("145.00"),
            "exempt",
            Decimal("25.000"),
        ),
    ]
    for idx, (sku, name, barcode, price, tax_class, qty) in enumerate(samples, start=1):
        var = (
            await session.execute(
                select(ProductVariant).where(
                    ProductVariant.tenant_id == tenant.id, ProductVariant.sku == sku
                )
            )
        ).scalar_one_or_none()
        if var is None:
            prod = Product(
                tenant_id=tenant.id,
                category_id=cat.id,
                name=name,
                status="active",
                tax_class=tax_class,
                track_inventory=True,
                version=idx,
            )
            session.add(prod)
            await session.flush()

            var = ProductVariant(
                tenant_id=tenant.id,
                product_id=prod.id,
                sku=sku,
                name=name,
                cost_price=price * Decimal("0.70"),
                is_active=True,
                version=idx,
            )
            session.add(var)
            await session.flush()

            session.add(
                ProductBarcode(
                    tenant_id=tenant.id,
                    variant_id=var.id,
                    barcode=barcode,
                    is_primary=True,
                )
            )
            session.add(
                ProductPrice(
                    tenant_id=tenant.id,
                    price_list_id=pl.id,
                    variant_id=var.id,
                    unit_price=price,
                    effective_from_utc=now,
                    version=idx,
                )
            )
            await apply_stock_movement(
                session,
                tenant_id=tenant.id,
                branch_id=branch.id,
                variant_id=var.id,
                movement_type="RESTOCK",
                quantity_delta=qty,
                reference_type="OPENING_STOCK",
                reference_id=tenant.id,
                reason="Initial opening pilot stock",
                actor_id=admin_user.id,
            )

    settings = get_settings()
    if settings.app_env in ("development", "test"):
        ops_email = "ops@esisama.local"
        existing_ops = (
            await session.execute(
                select(PlatformOperator).where(func.lower(PlatformOperator.email) == ops_email)
            )
        ).scalar_one_or_none()
        if existing_ops is None:
            session.add(
                PlatformOperator(
                    email=ops_email,
                    full_name="Esisama Platform Admin",
                    password_hash=hash_password("EsisamaOps!2026"),
                    role="super_admin",
                    is_active=True,
                )
            )

    await session.flush()
    return {
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "branch_id": str(branch.id),
        "branch_code": branch.code,
        "register_id": str(register.id),
        "terminal_id": str(terminal.id),
        "terminal_code": terminal.code,
        "terminal_secret": terminal_secret,
        "admin_email": admin_email,
        "cashier_email": cashier_email,
        "tax_config_id": str(tax_cfg.id),
    }


async def _run_seed() -> None:
    _ = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        result = await seed_pilot_data(session)
        await session.commit()
    print(json.dumps(result, indent=2))


async def _run_provision_tenant(args: argparse.Namespace) -> None:
    _ = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        result = await provision_tenant_transactional(
            session,
            business_name=args.business_name,
            owner_email=args.owner_email,
            owner_full_name=args.owner_name,
            owner_phone=args.owner_phone,
            business_type=args.business_type,
            tin=args.tin,
            requested_slug=args.slug,
            acquisition_mode="assisted",
            operator_id="cli-operator",
        )
        await session.commit()
    print(json.dumps({k: v for k, v in result.items() if k != "raw_token"}, indent=2))


async def _run_process_email_outbox(limit: int) -> None:
    _ = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        summary = await process_email_outbox_once(session, limit=limit)
        await session.commit()
    print(json.dumps(summary, indent=2))


async def _run_create_platform_operator(args: argparse.Namespace) -> None:
    _ = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        result = await create_platform_operator(
            session,
            email=args.email,
            full_name=args.full_name,
            password=args.password,
            role=args.role,
        )
        await session.commit()
    print(json.dumps(result, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Esisama Backend CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="Seed initial Ghanaian pilot tenant, RBAC, and Act 1151 tax config")
    prov = sub.add_parser(
        "provision-tenant",
        help="Assisted tenant provisioning emitting a single-use 72h owner activation link",
    )
    prov.add_argument("--business-name", required=True)
    prov.add_argument("--owner-email", required=True)
    prov.add_argument("--owner-name", required=True)
    prov.add_argument("--owner-phone", default=None)
    prov.add_argument("--business-type", default="general_retail")
    prov.add_argument("--tin", default=None)
    prov.add_argument("--slug", default=None)

    outbox_cmd = sub.add_parser(
        "process-email-outbox",
        help="Claim and deliver due transactional email outbox batches",
    )
    outbox_cmd.add_argument("--limit", type=int, default=50)

    op_cmd = sub.add_parser(
        "create-platform-operator",
        help="Create a dedicated Esisama platform operator account",
    )
    op_cmd.add_argument("--email", required=True)
    op_cmd.add_argument("--full-name", required=True)
    op_cmd.add_argument("--password", required=True)
    op_cmd.add_argument("--role", choices=list(VALID_PLATFORM_ROLES), default="super_admin")

    args = parser.parse_args(argv)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    if args.command == "seed":
        asyncio.run(_run_seed())
        return 0
    if args.command == "provision-tenant":
        asyncio.run(_run_provision_tenant(args))
        return 0
    if args.command == "process-email-outbox":
        asyncio.run(_run_process_email_outbox(args.limit))
        return 0
    if args.command == "create-platform-operator":
        asyncio.run(_run_create_platform_operator(args))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
