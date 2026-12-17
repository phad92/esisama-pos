import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.core.config import get_settings
from app.core.db import bootstrap_tenant_record, set_tenant_rls
from app.core.errors import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.security import (
    generate_opaque_token,
    hash_password,
    sha256_hex,
)
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.modules.access.constants import ensure_rbac_seeded
from app.modules.access.models import TenantMembership, UserRole
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Branch, Register, Terminal
from app.modules.catalogue.models import PriceList, Product, TaxConfiguration
from app.modules.identity.models import User
from app.modules.identity.service import issue_user_session_for_tenant
from app.modules.inventory.models import StockMovement
from app.modules.onboarding.email_outbox import enqueue_email
from app.modules.onboarding.models import EmailVerificationToken, OwnerActivationToken
from app.modules.subscriptions.models import Plan, Subscription, SubscriptionEvent
from app.modules.synchronisation.models import SyncDevice
from app.modules.tenancy.models import Tenant, TenantSettings
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

ONBOARDING_STEP_KEYS = [
    "business_profile",
    "operations_tax",
    "first_branch",
    "register_terminal",
    "team_setup",
    "products_setup",
    "opening_stock",
    "ready_to_sell",
]
_VALID_STEPS = set(ONBOARDING_STEP_KEYS)
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def normalize_slug(raw: str) -> str:
    cleaned = _SLUG_RE.sub("-", raw.strip().lower()).strip("-")
    return cleaned[:72] or "esisama-shop"


async def ensure_default_trial_plan(session: AsyncSession) -> Plan:
    plan = (
        await session.execute(select(Plan).where(Plan.code == "retail-trial-gh"))
    ).scalar_one_or_none()
    if plan is not None:
        return plan
    plan = Plan(
        code="retail-trial-gh",
        name="Esisama 14-Day Free Trial (Ghana)",
        currency="GHS",
        price_amount=Decimal("0.00"),
        billing_interval="trial",
        limits_json={"max_branches": 1, "max_terminals": 2, "max_users": 10},
        features_json={
            "gra_evat_enabled": True,
            "momo_enabled": True,
            "woocommerce_sync": False,
        },
        is_active=True,
    )
    session.add(plan)
    await session.flush()
    return plan


async def ensure_global_act1151_tax_config(session: AsyncSession) -> TaxConfiguration:
    tax_cfg = (
        await session.execute(
            select(TaxConfiguration).where(
                TaxConfiguration.tenant_id.is_(None),
                TaxConfiguration.code == "GH_ACT_1151_2026",
            )
        )
    ).scalar_one_or_none()
    if tax_cfg is not None:
        return tax_cfg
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
    return tax_cfg


async def provision_tenant_transactional(
    session: AsyncSession,
    *,
    business_name: str,
    owner_email: str,
    owner_full_name: str,
    owner_password: str | None = None,
    owner_phone: str | None = None,
    business_type: str | None = None,
    tin: str | None = None,
    requested_slug: str | None = None,
    country_code: str = "GH",
    currency_code: str = "GHS",
    acquisition_mode: str = "self_service",
    operator_id: str | None = None,
) -> dict[str, Any]:
    """
    Transactionally provision a new tenant, owner stub, 14-day trialing subscription,
    and onboarding/verification token inside a single database transaction.
    Uses restricted SECURITY DEFINER `bootstrap_tenant_record` to create the tenant and bind RLS.
    """
    settings = get_settings()
    now = utc_now()
    norm_email = owner_email.strip().lower()

    existing_user = (
        await session.execute(select(User).where(func.lower(User.email) == norm_email))
    ).scalar_one_or_none()
    if existing_user is not None:
        raise ConflictError(
            "EMAIL_ALREADY_REGISTERED",
            "An account with this email address already exists.",
        )

    if requested_slug:
        slug = normalize_slug(requested_slug)
        existing_slug = (
            await session.execute(select(Tenant.id).where(Tenant.slug == slug))
        ).scalar_one_or_none()
        if existing_slug is not None:
            raise ConflictError("TENANT_SLUG_EXISTS", f"Business slug '{slug}' is already taken.")
    else:
        base_slug = normalize_slug(business_name)
        slug = base_slug
        existing_slug = (
            await session.execute(select(Tenant.id).where(Tenant.slug == slug))
        ).scalar_one_or_none()
        if existing_slug is not None:
            slug = f"{base_slug[:58]}-{generate_opaque_token(4).lower()}"

    roles = await ensure_rbac_seeded(session)
    tax_cfg = await ensure_global_act1151_tax_config(session)
    trial_plan = await ensure_default_trial_plan(session)

    try:
        tenant_id = await bootstrap_tenant_record(
            session,
            slug=slug,
            name=business_name.strip(),
            country_code=country_code.strip().upper() or "GH",
            currency_code=currency_code.strip().upper() or "GHS",
            tin=tin.strip() if tin else None,
            business_type=business_type.strip() if business_type else None,
            contact_email=norm_email,
            contact_phone=owner_phone.strip() if owner_phone else None,
        )
    except IntegrityError as exc:
        raise ConflictError(
            "TENANT_SLUG_EXISTS",
            f"Business slug '{slug}' is already registered.",
        ) from exc

    t_settings = TenantSettings(
        tenant_id=tenant_id,
        prices_include_tax=True,
        default_tax_config_id=tax_cfg.id,
        receipt_footer=f"Thank you for shopping at {business_name.strip()}!",
        allow_momo_supervisor_override=True,
        onboarding_status="in_progress",
        onboarding_current_step="business_profile",
        onboarding_completed_steps_json=[],
        inventory_tracking_enabled=True,
    )
    session.add(t_settings)

    trial_end = now + timedelta(days=settings.onboarding_trial_days)
    sub = Subscription(
        tenant_id=tenant_id,
        plan_id=trial_plan.id,
        status="trialing",
        current_period_start=now,
        current_period_end=trial_end,
        grace_until=trial_end,
    )
    session.add(sub)
    await session.flush()

    session.add(
        SubscriptionEvent(
            tenant_id=tenant_id,
            subscription_id=sub.id,
            event_type="TRIAL_STARTED",
            payload_json={
                "trial_days": settings.onboarding_trial_days,
                "acquisition_mode": acquisition_mode,
            },
            actor_id=None,
        )
    )

    placeholder_secret = owner_password if owner_password else generate_opaque_token(32)
    owner = User(
        email=norm_email,
        phone=owner_phone.strip() if owner_phone else None,
        full_name=owner_full_name.strip(),
        password_hash=hash_password(placeholder_secret),
        is_active=False,
        email_verified_at=None,
    )
    session.add(owner)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ConflictError(
            "EMAIL_ALREADY_REGISTERED",
            "An account with this email address already exists.",
        ) from exc

    member = TenantMembership(
        tenant_id=tenant_id,
        user_id=owner.id,
        status="active",
        pin_hash=None,
        pin_salt=None,
        pin_version=1,
    )
    session.add(member)
    await session.flush()
    session.add(
        UserRole(
            tenant_id=tenant_id,
            membership_id=member.id,
            role_id=roles["owner"].id,
            branch_id=None,
        )
    )

    session.add(
        PriceList(
            tenant_id=tenant_id,
            name="Default Retail Price List",
            currency=currency_code.strip().upper() or "GHS",
            is_default=True,
        )
    )

    raw_token = generate_opaque_token(32)
    token_hash = sha256_hex(raw_token)
    action_url: str

    if acquisition_mode == "assisted":
        act = OwnerActivationToken(
            tenant_id=tenant_id,
            user_id=owner.id,
            token_hash=token_hash,
            expires_at_utc=now + timedelta(hours=72),
            created_by_operator=operator_id or "platform-operator",
        )
        session.add(act)
        action_url = f"{settings.app_web_base_url.rstrip('/')}/activate?token={raw_token}"
        await enqueue_email(
            session,
            tenant_id=tenant_id,
            recipient_email=norm_email,
            template_type="owner_activation",
            subject="Activate your Esisama POS account",
            text_body=(
                f"Your Esisama POS workspace for {business_name.strip()} is ready. "
                f"Activate your owner account and set a password: {action_url}"
            ),
            action_url=action_url,
        )
    else:
        ver = EmailVerificationToken(
            tenant_id=tenant_id,
            user_id=owner.id,
            token_hash=token_hash,
            expires_at_utc=now + timedelta(hours=24),
        )
        session.add(ver)
        action_url = f"{settings.app_web_base_url.rstrip('/')}/verify-email?token={raw_token}"
        await enqueue_email(
            session,
            tenant_id=tenant_id,
            recipient_email=norm_email,
            template_type="email_verification",
            subject="Verify your email for Esisama POS",
            text_body=(
                f"Welcome to Esisama POS ({business_name.strip()}). "
                f"Verify your email to begin business setup: {action_url}"
            ),
            action_url=action_url,
        )

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=None,
        action="TENANT_PROVISIONED",
        entity_type="tenant",
        entity_id=tenant_id,
        metadata={
            "slug": slug,
            "acquisition_mode": acquisition_mode,
            "operator_id": operator_id,
        },
    )
    await session.flush()

    return {
        "tenant_id": str(tenant_id),
        "slug": slug,
        "name": business_name.strip(),
        "user_id": str(owner.id),
        "owner_email": norm_email,
        "subscription_status": "trialing",
        "trial_ends_at_utc": to_utc_iso(trial_end),
        "raw_token": raw_token,
        "action_url": action_url,
    }


async def verify_email_token_and_login(
    session: AsyncSession,
    *,
    raw_token: str,
) -> dict[str, Any]:
    token_hash = sha256_hex(raw_token.strip())
    resolved = (
        await session.execute(
            text("SELECT token_id, tenant_id, user_id FROM resolve_email_verification_token(:th)"),
            {"th": token_hash},
        )
    ).first()
    if resolved is None:
        raise AppError(
            "INVALID_OR_EXPIRED_TOKEN",
            "Verification link is invalid, expired, or has already been used.",
            status_code=400,
        )

    token_id = uuid.UUID(str(resolved.token_id))
    tenant_id = uuid.UUID(str(resolved.tenant_id))
    user_id = uuid.UUID(str(resolved.user_id))
    await set_tenant_rls(session, tenant_id)

    tok_row = (
        await session.execute(
            select(EmailVerificationToken)
            .where(
                EmailVerificationToken.id == token_id,
                EmailVerificationToken.tenant_id == tenant_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    now = utc_now()
    if (
        tok_row is None
        or tok_row.consumed_at_utc is not None
        or tok_row.revoked_at_utc is not None
        or ensure_utc(tok_row.expires_at_utc) <= now
    ):
        raise AppError(
            "INVALID_OR_EXPIRED_TOKEN",
            "Verification link is invalid, expired, or has already been used.",
            status_code=400,
        )

    user = (
        await session.execute(select(User).where(User.id == user_id).with_for_update())
    ).scalar_one()
    membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == user_id,
            )
        )
    ).scalar_one()

    tok_row.consumed_at_utc = now
    user.email_verified_at = now
    user.is_active = True

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=user.id,
        action="OWNER_EMAIL_VERIFIED",
        entity_type="user",
        entity_id=user.id,
    )
    await session.flush()

    auth_payload = await issue_user_session_for_tenant(
        session,
        user=user,
        tenant_id=tenant_id,
        membership_id=membership.id,
        audit_action="AUTH_VERIFIED_LOGIN",
    )
    onboarding_state = await compute_onboarding_state(session, tenant_id=tenant_id)
    return {**auth_payload, "onboarding": onboarding_state}


async def resend_verification_email(
    session: AsyncSession,
    *,
    email: str,
) -> dict[str, Any]:
    """Revoke prior unused tokens and resend verification for unverified pending accounts."""
    norm_email = email.strip().lower()
    user = (
        await session.execute(select(User).where(func.lower(User.email) == norm_email))
    ).scalar_one_or_none()
    if user is None or user.email_verified_at is not None:
        return {"sent": True, "dev_verification_token": None}

    memberships = (
        await session.execute(
            text("SELECT id, tenant_id, status FROM resolve_user_memberships(:uid)"),
            {"uid": str(user.id)},
        )
    ).all()
    if not memberships:
        return {"sent": True, "dev_verification_token": None}

    tenant_id = uuid.UUID(str(memberships[0].tenant_id))
    await set_tenant_rls(session, tenant_id)
    now = utc_now()

    old_tokens = (
        (
            await session.execute(
                select(EmailVerificationToken).where(
                    EmailVerificationToken.tenant_id == tenant_id,
                    EmailVerificationToken.user_id == user.id,
                    EmailVerificationToken.consumed_at_utc.is_(None),
                    EmailVerificationToken.revoked_at_utc.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for t in old_tokens:
        t.revoked_at_utc = now

    raw_token = generate_opaque_token(32)
    session.add(
        EmailVerificationToken(
            tenant_id=tenant_id,
            user_id=user.id,
            token_hash=sha256_hex(raw_token),
            expires_at_utc=now + timedelta(hours=24),
        )
    )
    await session.flush()

    settings = get_settings()
    action_url = f"{settings.app_web_base_url.rstrip('/')}/verify-email?token={raw_token}"
    await enqueue_email(
        session,
        tenant_id=tenant_id,
        recipient_email=norm_email,
        template_type="email_verification",
        subject="Verify your email for Esisama POS",
        text_body=f"Verify your email to begin Esisama POS setup: {action_url}",
        action_url=action_url,
    )
    await session.flush()
    return {
        "sent": True,
        "dev_verification_token": raw_token
        if settings.app_env in ("development", "test")
        else None,
    }


async def activate_assisted_owner(
    session: AsyncSession,
    *,
    raw_token: str,
    password: str,
    full_name: str | None = None,
) -> dict[str, Any]:
    token_hash = sha256_hex(raw_token.strip())
    resolved = (
        await session.execute(
            text("SELECT token_id, tenant_id, user_id FROM resolve_owner_activation_token(:th)"),
            {"th": token_hash},
        )
    ).first()
    if resolved is None:
        raise AppError(
            "INVALID_OR_EXPIRED_ACTIVATION_TOKEN",
            "Owner activation link is invalid, expired, or has already been used.",
            status_code=400,
        )

    token_id = uuid.UUID(str(resolved.token_id))
    tenant_id = uuid.UUID(str(resolved.tenant_id))
    user_id = uuid.UUID(str(resolved.user_id))
    await set_tenant_rls(session, tenant_id)

    tok_row = (
        await session.execute(
            select(OwnerActivationToken)
            .where(
                OwnerActivationToken.id == token_id,
                OwnerActivationToken.tenant_id == tenant_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    now = utc_now()
    if (
        tok_row is None
        or tok_row.consumed_at_utc is not None
        or tok_row.revoked_at_utc is not None
        or ensure_utc(tok_row.expires_at_utc) <= now
    ):
        raise AppError(
            "INVALID_OR_EXPIRED_ACTIVATION_TOKEN",
            "Owner activation link is invalid, expired, or has already been used.",
            status_code=400,
        )

    tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
    if tenant.status != "active":
        raise ForbiddenError("TENANT_SUSPENDED", "This business account is currently suspended.")

    user = (
        await session.execute(select(User).where(User.id == user_id).with_for_update())
    ).scalar_one()
    membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == user_id,
            )
        )
    ).scalar_one()

    tok_row.consumed_at_utc = now
    user.password_hash = hash_password(password)
    if full_name and full_name.strip():
        user.full_name = full_name.strip()
    user.email_verified_at = now
    user.is_active = True

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=user.id,
        action="ASSISTED_OWNER_ACTIVATED",
        entity_type="user",
        entity_id=user.id,
        metadata={"operator": tok_row.created_by_operator},
    )
    await session.flush()

    auth_payload = await issue_user_session_for_tenant(
        session,
        user=user,
        tenant_id=tenant_id,
        membership_id=membership.id,
        audit_action="AUTH_ASSISTED_ACTIVATE_LOGIN",
    )
    onboarding_state = await compute_onboarding_state(session, tenant_id=tenant_id)
    return {**auth_payload, "onboarding": onboarding_state}


async def compute_onboarding_state(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
) -> dict[str, Any]:
    """
    Compute live onboarding readiness from actual database rows alongside persisted step progress.
    Revoking a terminal or deleting a product immediately flips the live check false.
    """
    tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
    t_settings = (
        await session.execute(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    ).scalar_one_or_none()
    if t_settings is None:
        raise NotFoundError("TENANT_SETTINGS_NOT_FOUND", "Tenant settings not found.")

    active_branches = int(
        (
            await session.execute(
                select(func.count(Branch.id)).where(
                    Branch.tenant_id == tenant_id, Branch.is_active.is_(True)
                )
            )
        ).scalar_one()
    )
    active_registers = int(
        (
            await session.execute(
                select(func.count(Register.id)).where(
                    Register.tenant_id == tenant_id, Register.is_active.is_(True)
                )
            )
        ).scalar_one()
    )
    total_active_terminals = int(
        (
            await session.execute(
                select(func.count(Terminal.id)).where(
                    Terminal.tenant_id == tenant_id, Terminal.status == "active"
                )
            )
        ).scalar_one()
    )
    paired_terminals = (
        (
            await session.execute(
                select(Terminal)
                .join(Register, Register.id == Terminal.register_id)
                .join(Branch, Branch.id == Terminal.branch_id)
                .where(
                    Terminal.tenant_id == tenant_id,
                    Terminal.status == "active",
                    Terminal.paired_at.is_not(None),
                    Register.tenant_id == tenant_id,
                    Register.is_active.is_(True),
                    Branch.tenant_id == tenant_id,
                    Branch.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    paired_active_terminals = len(paired_terminals)
    staff_with_pin_count = int(
        (
            await session.execute(
                select(func.count(TenantMembership.id)).where(
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.status == "active",
                    TenantMembership.pin_hash.is_not(None),
                )
            )
        ).scalar_one()
    )
    active_products = int(
        (
            await session.execute(
                select(func.count(Product.id)).where(
                    Product.tenant_id == tenant_id, Product.status == "active"
                )
            )
        ).scalar_one()
    )
    stock_movements_count = int(
        (
            await session.execute(
                select(func.count(StockMovement.id)).where(
                    StockMovement.tenant_id == tenant_id,
                    StockMovement.movement_type == "RESTOCK",
                    StockMovement.quantity_delta > Decimal("0"),
                    or_(
                        StockMovement.reference_type == "OPENING_STOCK",
                        StockMovement.reference_type == "CSV_IMPORT",
                        StockMovement.reference_type == "csv_import_batch",
                        StockMovement.reason.ilike("%OPENING%"),
                    ),
                )
            )
        ).scalar_one()
    )

    settings = get_settings()
    now = utc_now()
    sync_cutoff = now - timedelta(hours=settings.onboarding_terminal_sync_max_age_hours)
    paired_ids = [tm.id for tm in paired_terminals]
    synced_terminals_count = 0
    last_terminal_sync_at: datetime | None = None
    if paired_ids:
        sync_devices = (
            (
                await session.execute(
                    select(SyncDevice).where(
                        SyncDevice.tenant_id == tenant_id,
                        SyncDevice.terminal_id.in_(paired_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        for dev in sync_devices:
            seen_utc = ensure_utc(dev.last_seen_at) if dev.last_seen_at is not None else None
            if seen_utc is not None and (
                last_terminal_sync_at is None or seen_utc > last_terminal_sync_at
            ):
                last_terminal_sync_at = seen_utc
            if (
                dev.last_successful_bootstrap_at is not None
                and dev.last_catalogue_sync_at is not None
                and dev.last_cashier_sync_at is not None
                and dev.last_sync_status == "ok"
                and seen_utc is not None
                and seen_utc >= sync_cutoff
            ):
                synced_terminals_count += 1

    completed_steps = set(t_settings.onboarding_completed_steps_json or [])
    is_completed_status = t_settings.onboarding_status == "completed"
    inventory_enabled = bool(t_settings.inventory_tracking_enabled)

    business_ready = bool(
        (tenant.name or "").strip()
        and (tenant.business_type or "").strip()
        and ((tenant.tin or "").strip() or (tenant.contact_phone or "").strip())
        and ("business_profile" in completed_steps or is_completed_status)
    )

    active_tax_id = None
    if t_settings.default_tax_config_id is not None:
        active_tax_id = (
            await session.execute(
                select(TaxConfiguration.id).where(
                    TaxConfiguration.id == t_settings.default_tax_config_id,
                    TaxConfiguration.is_active.is_(True),
                    (TaxConfiguration.tenant_id.is_(None))
                    | (TaxConfiguration.tenant_id == tenant_id),
                )
            )
        ).scalar_one_or_none()
    operations_ready = bool(
        active_tax_id is not None
        and (tenant.currency_code or "").strip()
        and ("operations_tax" in completed_steps or is_completed_status)
    )

    branch_ready = active_branches >= 1
    terminal_paired = paired_active_terminals >= 1
    terminal_synced = synced_terminals_count >= 1
    terminal_ready = terminal_paired and terminal_synced
    team_ready = staff_with_pin_count >= 1
    products_ready = active_products >= 1
    stock_ready = (not inventory_enabled) or (stock_movements_count >= 1)

    readiness = {
        "business_ready": business_ready,
        "operations_ready": operations_ready,
        "branch_ready": branch_ready,
        "terminal_created": active_registers >= 1 and total_active_terminals >= 1,
        "terminal_paired": terminal_paired,
        "terminal_synced": terminal_synced,
        "terminal_ready": terminal_ready,
        "team_ready": team_ready,
        "products_ready": products_ready,
        "stock_ready": stock_ready,
        "inventory_tracking_enabled": inventory_enabled,
        "last_terminal_sync_at_utc": (
            to_utc_iso(last_terminal_sync_at) if last_terminal_sync_at else None
        ),
        "ready_to_sell": all(
            [
                business_ready,
                operations_ready,
                branch_ready,
                terminal_ready,
                team_ready,
                products_ready,
                stock_ready,
            ]
        ),
        "counts": {
            "branches": active_branches,
            "registers": active_registers,
            "terminals": total_active_terminals,
            "paired_terminals": paired_active_terminals,
            "synced_terminals": synced_terminals_count,
            "staff_with_pin": staff_with_pin_count,
            "products": active_products,
            "stock_movements": stock_movements_count,
        },
    }

    return {
        "onboarding_status": t_settings.onboarding_status,
        "onboarding_current_step": t_settings.onboarding_current_step,
        "onboarding_completed_steps": list(t_settings.onboarding_completed_steps_json or []),
        "onboarding_completed_at_utc": (
            to_utc_iso(t_settings.onboarding_completed_at)
            if t_settings.onboarding_completed_at
            else None
        ),
        "inventory_tracking_enabled": inventory_enabled,
        "readiness": readiness,
    }


async def update_onboarding_state(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    current_step: str | None = None,
    completed_steps: list[str] | None = None,
    inventory_tracking_enabled: bool | None = None,
    mark_complete: bool | None = None,
) -> dict[str, Any]:
    t_settings = (
        await session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == tenant_id).with_for_update()
        )
    ).scalar_one()

    if current_step is not None:
        if current_step not in _VALID_STEPS:
            raise AppError(
                "INVALID_ONBOARDING_STEP",
                f"Unknown onboarding step '{current_step}'.",
                status_code=422,
            )
        t_settings.onboarding_current_step = current_step

    if completed_steps is not None:
        filtered = [s for s in completed_steps if s in _VALID_STEPS]
        t_settings.onboarding_completed_steps_json = list(dict.fromkeys(filtered))

    if inventory_tracking_enabled is not None:
        t_settings.inventory_tracking_enabled = inventory_tracking_enabled

    await session.flush()

    if mark_complete is True:
        state = await compute_onboarding_state(session, tenant_id=tenant_id)
        if not state["readiness"]["ready_to_sell"]:
            raise AppError(
                "ONBOARDING_NOT_READY",
                "All required business, branch, terminal pairing, staff, product, and stock checks "
                "must pass before marking onboarding complete.",
                status_code=409,
                details={"readiness": state["readiness"]},
            )
        t_settings.onboarding_status = "completed"
        t_settings.onboarding_completed_at = utc_now()
        t_settings.onboarding_current_step = "ready_to_sell"
        await record_audit_event(
            session,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            action="ONBOARDING_COMPLETED",
            entity_type="tenant",
            entity_id=tenant_id,
        )
    elif t_settings.onboarding_status == "not_started":
        t_settings.onboarding_status = "in_progress"

    await session.flush()
    return await compute_onboarding_state(session, tenant_id=tenant_id)
