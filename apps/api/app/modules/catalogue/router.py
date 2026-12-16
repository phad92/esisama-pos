import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.money import decimal_to_minor, minor_to_decimal
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.modules.access.dependencies import (
    ActorContext,
    AuthPrincipal,
    assert_subscription_allows_write,
    get_actor_context,
    require_permissions,
)
from app.modules.audit.service import record_audit_event
from app.modules.catalogue.import_service import (
    build_csv_template,
    commit_catalogue_import,
    preview_catalogue_csv,
    render_error_report_csv,
)
from app.modules.catalogue.models import (
    CatalogueImportBatch,
    Category,
    PriceList,
    Product,
    ProductBarcode,
    ProductPrice,
    ProductVariant,
    TaxConfiguration,
)
from app.modules.catalogue.service import (
    create_category,
    create_product_with_variant,
    ensure_default_price_list,
    get_next_catalogue_version,
    list_catalogue_variants,
    list_effective_tax_configs,
    update_product,
)
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["Catalogue & Tax"])


class CreateCategoryRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    parent_id: uuid.UUID | None = None
    sort_order: int = 0


class CreateProductRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    sku: str = Field(min_length=1, max_length=64)
    unit_price: Decimal = Field(ge=Decimal("0.00"))
    tax_class: Literal["standard", "zero-rate", "exempt"] = "standard"
    track_inventory: bool = True
    status: Literal["active", "draft", "archived"] = "active"
    category_id: uuid.UUID | None = None
    description: str | None = None
    variant_name: str | None = None
    cost_price: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    barcodes: list[str] = Field(default_factory=list)


class UpdateProductRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    status: Literal["active", "draft", "archived"] | None = None
    tax_class: Literal["standard", "zero-rate", "exempt"] | None = None
    track_inventory: bool | None = None
    unit_price: Decimal | None = Field(default=None, ge=Decimal("0.00"))


class CreateTaxConfigRequest(BaseModel):
    jurisdiction: str = Field(default="GH", min_length=2, max_length=2)
    code: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=2, max_length=128)
    vat_rate_bps: int = Field(ge=0, le=10000)
    nhil_rate_bps: int = Field(ge=0, le=10000)
    getfund_rate_bps: int = Field(ge=0, le=10000)


class CreateBarcodeRequest(BaseModel):
    variant_id: uuid.UUID
    barcode: str = Field(min_length=1, max_length=128)
    is_primary: bool = False


class UpsertProductPriceRequest(BaseModel):
    price_list_id: uuid.UUID | None = None
    variant_id: uuid.UUID
    unit_price: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    unit_price_minor: int | None = Field(default=None, ge=0)
    effective_from_utc: datetime | None = None
    effective_to_utc: datetime | None = None


@router.get("/categories", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def get_categories(
    request: Request,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    rows = (
        (
            await session.execute(
                select(Category)
                .where(Category.tenant_id == actor.tenant_id)
                .order_by(Category.sort_order.asc(), Category.name.asc())
            )
        )
        .scalars()
        .all()
    )
    return success_response(
        [
            {
                "id": str(c.id),
                "name": c.name,
                "parent_id": str(c.parent_id) if c.parent_id else None,
                "sort_order": c.sort_order,
                "version": c.version,
            }
            for c in rows
        ],
        request,
    )


@router.post("/categories", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_category(
    request: Request,
    body: CreateCategoryRequest,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    cat = await create_category(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        name=body.name,
        parent_id=body.parent_id,
        sort_order=body.sort_order,
    )
    return success_response(
        {"id": str(cat.id), "name": cat.name, "sort_order": cat.sort_order},
        request,
    )


@router.get("/products", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def get_products(
    request: Request,
    limit: int = Query(default=200, ge=1, le=500),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    items = await list_catalogue_variants(session, tenant_id=actor.tenant_id, limit=limit)
    return success_response(items, request)


@router.post("/products", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def post_product(
    request: Request,
    body: CreateProductRequest,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    created = await create_product_with_variant(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        name=body.name,
        sku=body.sku,
        unit_price=body.unit_price,
        tax_class=body.tax_class,
        track_inventory=body.track_inventory,
        status=body.status,
        category_id=body.category_id,
        description=body.description,
        variant_name=body.variant_name,
        cost_price=body.cost_price,
        barcodes=body.barcodes,
    )
    return success_response(created, request)


@router.patch("/products/{product_id}", response_model=ApiSuccessEnvelope[dict[str, object]])
async def patch_product(
    request: Request,
    product_id: uuid.UUID,
    body: UpdateProductRequest,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    updated = await update_product(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        product_id=product_id,
        name=body.name,
        description=body.description,
        status=body.status,
        tax_class=body.tax_class,
        track_inventory=body.track_inventory,
        unit_price=body.unit_price,
    )
    return success_response(updated, request)


@router.get("/tax-configurations", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def get_tax_configurations(
    request: Request,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    configs = await list_effective_tax_configs(session, tenant_id=actor.tenant_id)
    return success_response(
        [
            {
                "id": str(c.id),
                "jurisdiction": c.jurisdiction,
                "code": c.code,
                "name": c.name,
                "vat_rate_bps": c.vat_rate_bps,
                "nhil_rate_bps": c.nhil_rate_bps,
                "getfund_rate_bps": c.getfund_rate_bps,
                "effective_from_utc": to_utc_iso(c.effective_from_utc),
                "effective_to_utc": to_utc_iso(c.effective_to_utc) if c.effective_to_utc else None,
            }
            for c in configs
        ],
        request,
    )


@router.post(
    "/tax-configurations",
    status_code=201,
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def create_tax_configuration(
    request: Request,
    body: CreateTaxConfigRequest,
    principal: AuthPrincipal = Depends(require_permissions("settings:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    cfg = TaxConfiguration(
        tenant_id=principal.tenant_id,
        jurisdiction=body.jurisdiction.upper(),
        code=body.code.strip().upper(),
        name=body.name.strip(),
        vat_rate_bps=body.vat_rate_bps,
        nhil_rate_bps=body.nhil_rate_bps,
        getfund_rate_bps=body.getfund_rate_bps,
        effective_from_utc=utc_now(),
        is_active=True,
    )
    session.add(cfg)
    await session.flush()
    return success_response(
        {
            "id": str(cfg.id),
            "code": cfg.code,
            "vat_rate_bps": cfg.vat_rate_bps,
            "nhil_rate_bps": cfg.nhil_rate_bps,
            "getfund_rate_bps": cfg.getfund_rate_bps,
        },
        request,
    )


@router.post("/barcodes", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]])
async def create_barcode(
    request: Request,
    body: CreateBarcodeRequest,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    await assert_subscription_allows_write(session, principal.tenant_id)
    variant = (
        await session.execute(
            select(ProductVariant).where(
                ProductVariant.id == body.variant_id,
                ProductVariant.tenant_id == principal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not variant:
        raise NotFoundError("VARIANT_NOT_FOUND", "Product variant not found.")

    clean_barcode = body.barcode.strip()
    existing = (
        await session.execute(
            select(ProductBarcode).where(
                ProductBarcode.tenant_id == principal.tenant_id,
                ProductBarcode.barcode == clean_barcode,
            )
        )
    ).scalar_one_or_none()
    if existing:
        raise ConflictError("BARCODE_EXISTS", f"Barcode '{clean_barcode}' already exists.")

    now = utc_now()
    if body.is_primary:
        current_barcodes = (
            (
                await session.execute(
                    select(ProductBarcode).where(
                        ProductBarcode.tenant_id == principal.tenant_id,
                        ProductBarcode.variant_id == variant.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        for existing_bc in current_barcodes:
            existing_bc.is_primary = False
            existing_bc.updated_at = now

    version = await get_next_catalogue_version(session, principal.tenant_id)
    variant.version = version
    variant.updated_at = now

    bc = ProductBarcode(
        tenant_id=principal.tenant_id,
        variant_id=variant.id,
        barcode=clean_barcode,
        is_primary=body.is_primary,
        updated_at=now,
    )
    session.add(bc)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        action="BARCODE_ADDED",
        entity_type="product_barcode",
        entity_id=bc.id,
        metadata={"variant_id": str(variant.id), "barcode": clean_barcode},
    )
    return success_response(
        {
            "id": str(bc.id),
            "variant_id": str(bc.variant_id),
            "barcode": bc.barcode,
            "is_primary": bc.is_primary,
        },
        request,
    )


@router.get("/price-lists", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_price_lists(
    request: Request,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    rows = (
        (
            await session.execute(
                select(PriceList)
                .where(PriceList.tenant_id == actor.tenant_id)
                .order_by(PriceList.is_default.desc(), PriceList.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    return success_response(
        [
            {
                "id": str(pl.id),
                "branch_id": str(pl.branch_id) if pl.branch_id else None,
                "name": pl.name,
                "currency": pl.currency,
                "is_default": pl.is_default,
                "created_at_utc": to_utc_iso(pl.created_at),
            }
            for pl in rows
        ],
        request,
    )


@router.get("/product-prices", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_product_prices(
    request: Request,
    price_list_id: uuid.UUID | None = Query(default=None),
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    stmt = (
        select(ProductPrice, ProductVariant.sku, Product.name, PriceList.name)
        .join(ProductVariant, ProductVariant.id == ProductPrice.variant_id)
        .join(Product, Product.id == ProductVariant.product_id)
        .join(PriceList, PriceList.id == ProductPrice.price_list_id)
        .where(ProductPrice.tenant_id == actor.tenant_id)
        .order_by(ProductPrice.effective_from_utc.desc())
    )
    if price_list_id is not None:
        stmt = stmt.where(ProductPrice.price_list_id == price_list_id)
    rows = (await session.execute(stmt)).all()
    return success_response(
        [
            {
                "id": str(pp.id),
                "price_list_id": str(pp.price_list_id),
                "price_list_name": pl_name,
                "variant_id": str(pp.variant_id),
                "sku": sku,
                "product_name": product_name,
                "unit_price": str(pp.unit_price),
                "unit_price_minor": decimal_to_minor(pp.unit_price),
                "effective_from_utc": to_utc_iso(pp.effective_from_utc),
                "effective_to_utc": (
                    to_utc_iso(pp.effective_to_utc) if pp.effective_to_utc else None
                ),
                "version": pp.version,
            }
            for pp, sku, product_name, pl_name in rows
        ],
        request,
    )


@router.post(
    "/product-prices", status_code=201, response_model=ApiSuccessEnvelope[dict[str, object]]
)
async def create_product_price(
    request: Request,
    body: UpsertProductPriceRequest,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    await assert_subscription_allows_write(session, principal.tenant_id)
    if body.unit_price is None and body.unit_price_minor is None:
        raise AppError(
            "INVALID_PRICE",
            "Either unit_price or unit_price_minor is required.",
            status_code=422,
        )
    price_dec = (
        body.unit_price
        if body.unit_price is not None
        else minor_to_decimal(int(body.unit_price_minor or 0))
    )

    variant = (
        await session.execute(
            select(ProductVariant).where(
                ProductVariant.id == body.variant_id,
                ProductVariant.tenant_id == principal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not variant:
        raise NotFoundError("VARIANT_NOT_FOUND", "Product variant not found.")

    if body.price_list_id is not None:
        pl = (
            await session.execute(
                select(PriceList).where(
                    PriceList.id == body.price_list_id,
                    PriceList.tenant_id == principal.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if not pl:
            raise NotFoundError("PRICE_LIST_NOT_FOUND", "Price list not found.")
    else:
        pl = await ensure_default_price_list(session, tenant_id=principal.tenant_id)

    now = utc_now()
    eff_from = ensure_utc(body.effective_from_utc) if body.effective_from_utc else now
    eff_to = ensure_utc(body.effective_to_utc) if body.effective_to_utc else None

    active_prices = (
        (
            await session.execute(
                select(ProductPrice).where(
                    ProductPrice.tenant_id == principal.tenant_id,
                    ProductPrice.price_list_id == pl.id,
                    ProductPrice.variant_id == variant.id,
                    ProductPrice.effective_to_utc.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for ap in active_prices:
        ap.effective_to_utc = eff_from
        ap.updated_at = now

    version = await get_next_catalogue_version(session, principal.tenant_id)
    variant.version = version
    variant.updated_at = now

    pp = ProductPrice(
        tenant_id=principal.tenant_id,
        price_list_id=pl.id,
        variant_id=variant.id,
        unit_price=price_dec,
        effective_from_utc=eff_from,
        effective_to_utc=eff_to,
        version=version,
        updated_at=now,
    )
    session.add(pp)
    await session.flush()

    await record_audit_event(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        action="PRODUCT_PRICE_UPDATED",
        entity_type="product_price",
        entity_id=pp.id,
        metadata={
            "price_list_id": str(pl.id),
            "variant_id": str(variant.id),
            "unit_price": str(pp.unit_price),
        },
    )
    return success_response(
        {
            "id": str(pp.id),
            "price_list_id": str(pp.price_list_id),
            "variant_id": str(pp.variant_id),
            "unit_price": str(pp.unit_price),
            "unit_price_minor": decimal_to_minor(pp.unit_price),
            "effective_from_utc": to_utc_iso(pp.effective_from_utc),
            "effective_to_utc": to_utc_iso(pp.effective_to_utc) if pp.effective_to_utc else None,
            "version": pp.version,
        },
        request,
    )


class CsvImportPreviewRequest(BaseModel):
    csv_text: str = Field(min_length=1)
    filename: str = Field(default="products.csv", max_length=255)
    branch_id: uuid.UUID | None = None


class CsvImportCommitRequest(BaseModel):
    batch_id: uuid.UUID
    payload_sha256: str = Field(min_length=64, max_length=64)
    branch_id: uuid.UUID | None = None


@router.get("/catalogue/import/template")
async def download_catalogue_csv_template(
    _principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
) -> PlainTextResponse:
    return PlainTextResponse(
        content=build_csv_template(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="esisama-products-template.csv"'},
    )


@router.post("/catalogue/import/preview", response_model=ApiSuccessEnvelope[dict[str, object]])
async def preview_catalogue_import_endpoint(
    request: Request,
    body: CsvImportPreviewRequest,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    res = await preview_catalogue_csv(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        csv_text=body.csv_text,
        filename=body.filename,
        branch_id=body.branch_id,
    )
    return success_response(res, request)


@router.post("/catalogue/import/commit", response_model=ApiSuccessEnvelope[dict[str, object]])
async def commit_catalogue_import_endpoint(
    request: Request,
    body: CsvImportCommitRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    if not idempotency_key or not idempotency_key.strip():
        raise AppError(
            "MISSING_IDEMPOTENCY_KEY",
            "Idempotency-Key header is required when committing a CSV import batch.",
            status_code=400,
        )
    res = await commit_catalogue_import(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        batch_id=body.batch_id,
        payload_sha256=body.payload_sha256,
        idempotency_key=idempotency_key.strip(),
        branch_id=body.branch_id,
    )
    return success_response(res, request)


@router.get("/catalogue/import/batches/{batch_id}/errors.csv")
async def download_import_error_csv(
    batch_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require_permissions("catalogue:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> PlainTextResponse:
    batch = (
        await session.execute(
            select(CatalogueImportBatch).where(
                CatalogueImportBatch.id == batch_id,
                CatalogueImportBatch.tenant_id == principal.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not batch:
        raise NotFoundError("IMPORT_BATCH_NOT_FOUND", "Catalogue import preview batch not found.")
    return PlainTextResponse(
        content=render_error_report_csv(list(batch.error_rows_json or [])),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="esisama-import-errors-{batch_id}.csv"'
        },
    )
