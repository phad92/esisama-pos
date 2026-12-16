import uuid
from datetime import datetime
from decimal import Decimal

from app.core.errors import ConflictError, NotFoundError
from app.core.money import decimal_to_minor
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.modules.access.dependencies import assert_subscription_allows_write
from app.modules.audit.service import record_audit_event
from app.modules.catalogue.models import (
    Category,
    PriceList,
    Product,
    ProductBarcode,
    ProductPrice,
    ProductVariant,
    TaxConfiguration,
)
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession


async def ensure_default_price_list(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    currency: str = "GHS",
) -> PriceList:
    pl = (
        await session.execute(
            select(PriceList).where(
                PriceList.tenant_id == tenant_id, PriceList.is_default.is_(True)
            )
        )
    ).scalar_one_or_none()
    if pl is None:
        pl = PriceList(
            tenant_id=tenant_id,
            branch_id=None,
            name="Default Retail Price List",
            currency=currency,
            is_default=True,
        )
        session.add(pl)
        await session.flush()
    return pl


async def get_next_catalogue_version(session: AsyncSession, tenant_id: uuid.UUID) -> int:
    max_prod = (
        await session.execute(
            select(func.coalesce(func.max(Product.version), 0)).where(
                Product.tenant_id == tenant_id
            )
        )
    ).scalar_one()
    max_var = (
        await session.execute(
            select(func.coalesce(func.max(ProductVariant.version), 0)).where(
                ProductVariant.tenant_id == tenant_id
            )
        )
    ).scalar_one()
    return int(max(int(max_prod), int(max_var)) + 1)


async def create_category(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    name: str,
    parent_id: uuid.UUID | None = None,
    sort_order: int = 0,
) -> Category:
    await assert_subscription_allows_write(session, tenant_id)
    cat = Category(
        tenant_id=tenant_id,
        parent_id=parent_id,
        name=name.strip(),
        sort_order=sort_order,
        version=1,
    )
    session.add(cat)
    await session.flush()
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="CATEGORY_CREATED",
        entity_type="category",
        entity_id=cat.id,
        metadata={"name": cat.name},
    )
    return cat


async def create_product_with_variant(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    name: str,
    sku: str,
    unit_price: Decimal,
    tax_class: str = "standard",
    track_inventory: bool = True,
    status: str = "active",
    category_id: uuid.UUID | None = None,
    description: str | None = None,
    variant_name: str | None = None,
    cost_price: Decimal = Decimal("0.00"),
    barcodes: list[str] | None = None,
) -> dict[str, object]:
    await assert_subscription_allows_write(session, tenant_id)
    norm_sku = sku.strip().upper()
    existing_sku = (
        await session.execute(
            select(ProductVariant).where(
                ProductVariant.tenant_id == tenant_id, ProductVariant.sku == norm_sku
            )
        )
    ).scalar_one_or_none()
    if existing_sku:
        raise ConflictError("SKU_ALREADY_EXISTS", f"SKU '{norm_sku}' already exists.")

    version = await get_next_catalogue_version(session, tenant_id)
    now = utc_now()

    product = Product(
        tenant_id=tenant_id,
        category_id=category_id,
        name=name.strip(),
        description=description,
        status=status,
        tax_class=tax_class,
        track_inventory=track_inventory,
        version=version,
        updated_at=now,
    )
    session.add(product)
    await session.flush()

    variant = ProductVariant(
        tenant_id=tenant_id,
        product_id=product.id,
        sku=norm_sku,
        name=(variant_name or name).strip(),
        cost_price=cost_price,
        is_active=True,
        version=version,
        updated_at=now,
    )
    session.add(variant)
    await session.flush()

    clean_barcodes = [b.strip() for b in (barcodes or []) if b.strip()]
    for idx, bc in enumerate(clean_barcodes):
        bc_exists = (
            await session.execute(
                select(ProductBarcode).where(
                    ProductBarcode.tenant_id == tenant_id, ProductBarcode.barcode == bc
                )
            )
        ).scalar_one_or_none()
        if bc_exists:
            raise ConflictError("BARCODE_ALREADY_EXISTS", f"Barcode '{bc}' already exists.")
        session.add(
            ProductBarcode(
                tenant_id=tenant_id,
                variant_id=variant.id,
                barcode=bc,
                is_primary=(idx == 0),
                updated_at=now,
            )
        )

    price_list = await ensure_default_price_list(session, tenant_id=tenant_id)
    price_row = ProductPrice(
        tenant_id=tenant_id,
        price_list_id=price_list.id,
        variant_id=variant.id,
        unit_price=unit_price,
        effective_from_utc=now,
        version=version,
        updated_at=now,
    )
    session.add(price_row)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="PRODUCT_CREATED",
        entity_type="product",
        entity_id=product.id,
        metadata={"sku": variant.sku, "unit_price": str(unit_price)},
    )

    return {
        "product_id": str(product.id),
        "variant_id": str(variant.id),
        "sku": variant.sku,
        "name": product.name,
        "variant_name": variant.name,
        "tax_class": product.tax_class,
        "track_inventory": product.track_inventory,
        "status": product.status,
        "unit_price": str(unit_price),
        "unit_price_minor": decimal_to_minor(unit_price),
        "barcodes": clean_barcodes,
        "version": version,
        "updated_at_utc": to_utc_iso(now),
    }


async def update_product(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    product_id: uuid.UUID,
    name: str | None = None,
    description: str | None = None,
    status: str | None = None,
    tax_class: str | None = None,
    track_inventory: bool | None = None,
    unit_price: Decimal | None = None,
) -> dict[str, object]:
    await assert_subscription_allows_write(session, tenant_id)
    product = (
        await session.execute(
            select(Product).where(Product.id == product_id, Product.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if not product:
        raise NotFoundError("PRODUCT_NOT_FOUND", "Product not found.")

    version = await get_next_catalogue_version(session, tenant_id)
    now = utc_now()

    if name is not None:
        product.name = name.strip()
    if description is not None:
        product.description = description
    if status is not None:
        product.status = status
    if tax_class is not None:
        product.tax_class = tax_class
    if track_inventory is not None:
        product.track_inventory = track_inventory
    product.version = version
    product.updated_at = now

    variants = (
        (
            await session.execute(
                select(ProductVariant).where(
                    ProductVariant.tenant_id == tenant_id, ProductVariant.product_id == product.id
                )
            )
        )
        .scalars()
        .all()
    )
    for var in variants:
        var.version = version
        var.updated_at = now

    if unit_price is not None and variants:
        pl = await ensure_default_price_list(session, tenant_id=tenant_id)
        for var in variants:
            # Close out previous open effective price
            active_prices = (
                (
                    await session.execute(
                        select(ProductPrice).where(
                            ProductPrice.tenant_id == tenant_id,
                            ProductPrice.price_list_id == pl.id,
                            ProductPrice.variant_id == var.id,
                            ProductPrice.effective_to_utc.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for ap in active_prices:
                ap.effective_to_utc = now
                ap.updated_at = now
            session.add(
                ProductPrice(
                    tenant_id=tenant_id,
                    price_list_id=pl.id,
                    variant_id=var.id,
                    unit_price=unit_price,
                    effective_from_utc=now,
                    version=version,
                    updated_at=now,
                )
            )

    await session.flush()
    await record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="PRODUCT_UPDATED",
        entity_type="product",
        entity_id=product.id,
        metadata={"version": version},
    )

    return {
        "product_id": str(product.id),
        "name": product.name,
        "status": product.status,
        "tax_class": product.tax_class,
        "track_inventory": product.track_inventory,
        "version": product.version,
        "updated_at_utc": to_utc_iso(product.updated_at),
    }


async def list_catalogue_variants(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    at_utc: datetime | None = None,
    min_version: int = 0,
    limit: int = 200,
) -> list[dict[str, object]]:
    ref_time = ensure_utc(at_utc or utc_now())
    stmt = (
        select(ProductVariant, Product)
        .join(Product, Product.id == ProductVariant.product_id)
        .where(
            ProductVariant.tenant_id == tenant_id,
            ProductVariant.version > min_version,
        )
        .order_by(ProductVariant.version.asc(), ProductVariant.id.asc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        return []

    variant_ids = [v.id for v, _ in rows]
    barcodes_rows = (
        (
            await session.execute(
                select(ProductBarcode).where(
                    ProductBarcode.tenant_id == tenant_id,
                    ProductBarcode.variant_id.in_(variant_ids),
                )
            )
        )
        .scalars()
        .all()
    )
    bc_map: dict[uuid.UUID, list[str]] = {}
    for bc in barcodes_rows:
        bc_map.setdefault(bc.variant_id, []).append(bc.barcode)

    price_rows = (
        (
            await session.execute(
                select(ProductPrice)
                .where(
                    ProductPrice.tenant_id == tenant_id,
                    ProductPrice.variant_id.in_(variant_ids),
                    ProductPrice.effective_from_utc <= ref_time,
                    or_(
                        ProductPrice.effective_to_utc.is_(None),
                        ProductPrice.effective_to_utc > ref_time,
                    ),
                )
                .order_by(ProductPrice.effective_from_utc.desc())
            )
        )
        .scalars()
        .all()
    )
    price_map: dict[uuid.UUID, Decimal] = {}
    for pr in price_rows:
        if pr.variant_id not in price_map:
            price_map[pr.variant_id] = pr.unit_price

    results: list[dict[str, object]] = []
    for variant, product in rows:
        unit_price = price_map.get(variant.id, Decimal("0.00"))
        results.append(
            {
                "product_id": str(product.id),
                "variant_id": str(variant.id),
                "sku": variant.sku,
                "barcodes": bc_map.get(variant.id, []),
                "name": product.name,
                "variant_name": variant.name,
                "unit_price": str(unit_price),
                "unit_price_minor": decimal_to_minor(unit_price),
                "tax_class": product.tax_class,
                "track_inventory": product.track_inventory,
                "status": product.status,
                "version": variant.version,
                "updated_at_utc": to_utc_iso(variant.updated_at),
            }
        )
    return results


async def list_effective_tax_configs(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
) -> list[TaxConfiguration]:
    rows = (
        (
            await session.execute(
                select(TaxConfiguration)
                .where(
                    TaxConfiguration.is_active.is_(True),
                    or_(
                        TaxConfiguration.tenant_id.is_(None),
                        TaxConfiguration.tenant_id == tenant_id,
                    ),
                )
                .order_by(TaxConfiguration.effective_from_utc.desc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)
