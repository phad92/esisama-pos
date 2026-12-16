import csv
import hmac
import io
import json
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.security import sha256_hex
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.modules.access.dependencies import assert_subscription_allows_write
from app.modules.audit.service import record_audit_event
from app.modules.branches.models import Branch
from app.modules.catalogue.models import (
    CatalogueImportBatch,
    Category,
    ProductBarcode,
    ProductVariant,
)
from app.modules.catalogue.service import (
    create_category,
    create_product_with_variant,
    ensure_default_price_list,
)
from app.modules.inventory.service import apply_stock_movement
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

MAX_IMPORT_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_IMPORT_ROWS = 1000
VALID_TAX_CLASSES = frozenset({"standard", "zero-rate", "exempt"})
TEMPLATE_HEADERS = [
    "sku",
    "name",
    "variant_name",
    "category",
    "barcode",
    "unit_price",
    "cost_price",
    "tax_class",
    "track_inventory",
    "opening_stock",
]


def escape_csv_cell(value: object) -> str:
    """Neutralize CSV/Excel spreadsheet formula injection prefixes (`=`, `+`, `-`, `@`, tab, CR)."""
    text = "" if value is None else str(value)
    stripped = text.lstrip(" ")
    if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    if text and text[0] in ("\t", "\r"):
        return f"'{text}"
    return text


def build_csv_template() -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(TEMPLATE_HEADERS)
    writer.writerow(
        [
            "BEV-MALTA-330",
            "Malta Guinness 330ml Can",
            "330ml Can",
            "Beverages",
            "6034000000101",
            "12.00",
            "8.50",
            "standard",
            "true",
            "48",
        ]
    )
    writer.writerow(
        [
            "FOOD-RICE-5KG",
            "Jasmine Rice 5kg Bag",
            "5kg Bag",
            "Pantry",
            "6034000000200",
            "145.00",
            "110.00",
            "exempt",
            "true",
            "20",
        ]
    )
    return buf.getvalue()


def render_error_report_csv(error_rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["row_number", "sku", "name", "errors"])
    for err in error_rows:
        writer.writerow(
            [
                escape_csv_cell(err.get("row_number", "")),
                escape_csv_cell(err.get("sku", "")),
                escape_csv_cell(err.get("name", "")),
                escape_csv_cell("; ".join(err.get("errors", []))),
            ]
        )
    return buf.getvalue()


def _parse_decimal(
    raw: str, *, field_name: str, max_decimals: int, allow_negative: bool = False
) -> Decimal:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(f"{field_name} is required")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"{field_name} ('{cleaned}') is not a valid decimal number") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if not allow_negative and dec < Decimal("0"):
        raise ValueError(f"{field_name} cannot be negative")
    exp = dec.as_tuple().exponent
    if isinstance(exp, int) and exp < -max_decimals:
        raise ValueError(
            f"{field_name} exceeds {max_decimals} decimal places (pesewa/unit precision)"
        )
    return dec


def _parse_bool(raw: str, *, default: bool = True) -> bool:
    cleaned = raw.strip().lower()
    if not cleaned:
        return default
    if cleaned in ("true", "1", "yes", "y"):
        return True
    if cleaned in ("false", "0", "no", "n"):
        return False
    raise ValueError(f"track_inventory ('{raw}') must be true/false")


async def preview_catalogue_csv(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    csv_text: str,
    filename: str = "products.csv",
    branch_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    await assert_subscription_allows_write(session, tenant_id)
    encoded = csv_text.encode("utf-8")
    if len(encoded) > MAX_IMPORT_BYTES:
        raise AppError(
            "CSV_TOO_LARGE",
            f"CSV payload exceeds maximum {MAX_IMPORT_BYTES // (1024 * 1024)} MB limit.",
            status_code=413,
        )

    cleaned_text = csv_text.lstrip("\ufeff")
    if not cleaned_text.strip():
        raise AppError("CSV_EMPTY", "CSV file is empty.", status_code=422)

    reader = csv.DictReader(io.StringIO(cleaned_text))
    if not reader.fieldnames:
        raise AppError(
            "CSV_MISSING_HEADERS", "CSV file must contain a header row.", status_code=422
        )

    normalized_fields = {f.strip().lower(): f for f in reader.fieldnames if f is not None}
    for req in ("sku", "name", "unit_price"):
        if req not in normalized_fields:
            raise AppError(
                "CSV_MISSING_REQUIRED_COLUMN",
                f"CSV header is missing required column '{req}'.",
                status_code=422,
            )

    raw_rows = list(reader)
    if len(raw_rows) == 0:
        raise AppError(
            "CSV_EMPTY_ROWS", "CSV contains headers but zero product rows.", status_code=422
        )
    if len(raw_rows) > MAX_IMPORT_ROWS:
        raise AppError(
            "CSV_TOO_MANY_ROWS",
            f"CSV exceeds maximum {MAX_IMPORT_ROWS} rows per import batch.",
            status_code=422,
        )

    existing_skus = set(
        (
            await session.execute(
                select(ProductVariant.sku).where(ProductVariant.tenant_id == tenant_id)
            )
        )
        .scalars()
        .all()
    )
    existing_barcodes = set(
        (
            await session.execute(
                select(ProductBarcode.barcode).where(ProductBarcode.tenant_id == tenant_id)
            )
        )
        .scalars()
        .all()
    )

    seen_skus: set[str] = set()
    seen_barcodes: set[str] = set()
    valid_rows: list[dict[str, Any]] = []
    error_rows: list[dict[str, Any]] = []
    duplicate_skipped = 0

    for idx, raw_row in enumerate(raw_rows, start=2):
        row = {
            (k.strip().lower() if k else ""): (v.strip() if isinstance(v, str) else "")
            for k, v in raw_row.items()
        }
        row_errors: list[str] = []

        sku = row.get("sku", "").upper()
        name = row.get("name", "")
        variant_name = row.get("variant_name", "") or name
        category_name = row.get("category", "")
        barcode = row.get("barcode", "")
        tax_class = (row.get("tax_class", "") or "standard").lower()

        if not sku or len(sku) > 64:
            row_errors.append("sku is required and must be <= 64 chars")
        elif sku in seen_skus:
            row_errors.append(f"duplicate SKU '{sku}' in CSV")
            duplicate_skipped += 1
        elif sku in existing_skus:
            row_errors.append(f"SKU '{sku}' already exists in catalogue")
            duplicate_skipped += 1

        if not name or len(name) > 255:
            row_errors.append("name is required and must be <= 255 chars")

        if tax_class not in VALID_TAX_CLASSES:
            row_errors.append("tax_class must be standard, zero-rate, or exempt")

        unit_price_dec: Decimal | None = None
        cost_price_dec = Decimal("0.00")
        track_inv = True
        opening_stock_dec = Decimal("0.000")

        try:
            unit_price_dec = _parse_decimal(
                row.get("unit_price", ""), field_name="unit_price", max_decimals=2
            ).quantize(Decimal("0.01"))
        except ValueError as exc:
            row_errors.append(str(exc))

        if row.get("cost_price", ""):
            try:
                cost_price_dec = _parse_decimal(
                    row["cost_price"], field_name="cost_price", max_decimals=2
                ).quantize(Decimal("0.01"))
            except ValueError as exc:
                row_errors.append(str(exc))

        try:
            track_inv = _parse_bool(row.get("track_inventory", ""), default=True)
        except ValueError as exc:
            row_errors.append(str(exc))

        if row.get("opening_stock", ""):
            try:
                opening_stock_dec = _parse_decimal(
                    row["opening_stock"], field_name="opening_stock", max_decimals=3
                ).quantize(Decimal("0.001"))
                if opening_stock_dec > Decimal("0") and not track_inv:
                    row_errors.append("opening_stock > 0 requires track_inventory=true")
            except ValueError as exc:
                row_errors.append(str(exc))

        if barcode:
            if len(barcode) > 128:
                row_errors.append("barcode exceeds 128 chars")
            elif barcode in seen_barcodes:
                row_errors.append(f"duplicate barcode '{barcode}' in CSV")
                duplicate_skipped += 1
            elif barcode in existing_barcodes:
                row_errors.append(f"barcode '{barcode}' already exists in catalogue")
                duplicate_skipped += 1

        if row_errors:
            error_rows.append(
                {
                    "row_number": idx,
                    "sku": sku,
                    "name": name,
                    "errors": row_errors,
                }
            )
            continue

        seen_skus.add(sku)
        if barcode:
            seen_barcodes.add(barcode)

        valid_rows.append(
            {
                "row_number": idx,
                "sku": sku,
                "name": name,
                "variant_name": variant_name,
                "category": category_name or None,
                "barcode": barcode or None,
                "unit_price": str(unit_price_dec),
                "cost_price": str(cost_price_dec),
                "tax_class": tax_class,
                "track_inventory": track_inv,
                "opening_stock": str(opening_stock_dec),
            }
        )

    canonical_payload = json.dumps(valid_rows, separators=(",", ":"), sort_keys=True)
    payload_sha256 = sha256_hex(canonical_payload)
    now = utc_now()
    expires_at = now + timedelta(minutes=30)

    summary = {
        "total_rows": len(raw_rows),
        "valid_count": len(valid_rows),
        "error_count": len(error_rows),
        "duplicate_count": duplicate_skipped,
    }
    batch = CatalogueImportBatch(
        tenant_id=tenant_id,
        created_by=actor_user_id,
        branch_id=branch_id,
        filename=filename.strip()[:255] or "products.csv",
        payload_sha256=payload_sha256,
        validated_rows_json=valid_rows,
        error_rows_json=error_rows,
        summary_json=summary,
        status="previewed",
        expires_at_utc=expires_at,
    )
    session.add(batch)
    await session.flush()

    return {
        "batch_id": str(batch.id),
        "payload_sha256": payload_sha256,
        "expires_at_utc": to_utc_iso(expires_at),
        "summary": summary,
        "valid_rows": valid_rows[:100],
        "error_rows": error_rows,
        "error_report_csv": render_error_report_csv(error_rows) if error_rows else "",
    }


async def commit_catalogue_import(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    batch_id: uuid.UUID,
    payload_sha256: str,
    idempotency_key: str,
    branch_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    await assert_subscription_allows_write(session, tenant_id)

    batch = (
        await session.execute(
            select(CatalogueImportBatch)
            .where(
                CatalogueImportBatch.id == batch_id,
                CatalogueImportBatch.tenant_id == tenant_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not batch:
        raise NotFoundError("IMPORT_BATCH_NOT_FOUND", "Catalogue import preview batch not found.")

    if batch.status == "committed":
        if batch.idempotency_key == idempotency_key:
            return {
                "batch_id": str(batch.id),
                "status": "committed",
                "already_committed": True,
                "summary": batch.summary_json,
            }
        raise ConflictError(
            "IMPORT_BATCH_ALREADY_COMMITTED", "This preview batch was already committed."
        )

    dup_idem = (
        await session.execute(
            select(CatalogueImportBatch).where(
                CatalogueImportBatch.tenant_id == tenant_id,
                CatalogueImportBatch.idempotency_key == idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if dup_idem is not None and dup_idem.status == "committed":
        return {
            "batch_id": str(dup_idem.id),
            "status": "committed",
            "already_committed": True,
            "summary": dup_idem.summary_json,
        }

    now = utc_now()
    if batch.status == "expired" or ensure_utc(batch.expires_at_utc) <= now:
        batch.status = "expired"
        await session.flush()
        raise AppError(
            "IMPORT_PREVIEW_EXPIRED",
            "CSV preview expired (30-minute window). Please re-upload to preview again.",
            status_code=410,
        )

    if not hmac.compare_digest(batch.payload_sha256, payload_sha256.strip()):
        raise ConflictError(
            "IMPORT_PREVIEW_HASH_MISMATCH",
            "CSV preview hash mismatch. Re-run preview before committing.",
        )

    valid_rows = list(batch.validated_rows_json or [])
    if not valid_rows:
        raise AppError(
            "IMPORT_NO_VALID_ROWS",
            "Preview batch contains zero valid rows to import.",
            status_code=422,
        )

    # Revalidate SKU and barcode uniqueness inside the locked transaction against current DB state
    candidate_skus = [str(r["sku"]) for r in valid_rows]
    candidate_barcodes = [str(r["barcode"]) for r in valid_rows if r.get("barcode")]

    conflicting_skus = (
        (
            await session.execute(
                select(ProductVariant.sku).where(
                    ProductVariant.tenant_id == tenant_id,
                    ProductVariant.sku.in_(candidate_skus),
                )
            )
        )
        .scalars()
        .all()
    )
    conflicting_barcodes = (
        (
            await session.execute(
                select(ProductBarcode.barcode).where(
                    ProductBarcode.tenant_id == tenant_id,
                    ProductBarcode.barcode.in_(candidate_barcodes),
                )
            )
        )
        .scalars()
        .all()
        if candidate_barcodes
        else []
    )
    if conflicting_skus or conflicting_barcodes:
        raise ConflictError(
            "STALE_IMPORT_CONFLICT",
            "Catalogue changed since preview; conflicting SKUs or barcodes detected.",
            details={
                "conflicting_skus": sorted(conflicting_skus),
                "conflicting_barcodes": sorted(conflicting_barcodes),
            },
        )

    needs_stock = any(Decimal(str(r.get("opening_stock", "0"))) > Decimal("0") for r in valid_rows)
    target_branch_id = branch_id or batch.branch_id
    if needs_stock:
        if target_branch_id is None:
            branches = (
                (
                    await session.execute(
                        select(Branch.id).where(
                            Branch.tenant_id == tenant_id, Branch.is_active.is_(True)
                        )
                    )
                )
                .scalars()
                .all()
            )
            if len(branches) == 1:
                target_branch_id = branches[0]
            else:
                raise AppError(
                    "BRANCH_REQUIRED_FOR_OPENING_STOCK",
                    "Select a branch before committing CSV rows that include opening stock.",
                    status_code=422,
                )
        else:
            branch_ok = (
                await session.execute(
                    select(Branch.id).where(
                        Branch.id == target_branch_id, Branch.tenant_id == tenant_id
                    )
                )
            ).scalar_one_or_none()
            if not branch_ok:
                raise NotFoundError("BRANCH_NOT_FOUND", "Target branch not found.")

    await ensure_default_price_list(session, tenant_id=tenant_id)
    cat_rows = (
        (await session.execute(select(Category).where(Category.tenant_id == tenant_id)))
        .scalars()
        .all()
    )
    cat_map: dict[str, uuid.UUID] = {c.name.strip().lower(): c.id for c in cat_rows}

    created_products = 0
    stocked_items = 0
    try:
        for r in valid_rows:
            cat_id: uuid.UUID | None = None
            cat_label = r.get("category")
            if cat_label:
                key = str(cat_label).strip().lower()
                if key not in cat_map:
                    created_cat = await create_category(
                        session,
                        tenant_id=tenant_id,
                        actor_user_id=actor_user_id,
                        name=str(cat_label).strip(),
                    )
                    cat_map[key] = created_cat.id
                cat_id = cat_map[key]

            barcodes = [str(r["barcode"])] if r.get("barcode") else []
            created_prod = await create_product_with_variant(
                session,
                tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                name=str(r["name"]),
                sku=str(r["sku"]),
                unit_price=Decimal(str(r["unit_price"])),
                tax_class=str(r["tax_class"]),
                track_inventory=bool(r["track_inventory"]),
                status="active",
                category_id=cat_id,
                variant_name=str(r["variant_name"]),
                cost_price=Decimal(str(r["cost_price"])),
                barcodes=barcodes,
            )
            created_products += 1

            opening_qty = Decimal(str(r.get("opening_stock", "0")))
            if opening_qty > Decimal("0") and target_branch_id is not None:
                await apply_stock_movement(
                    session,
                    tenant_id=tenant_id,
                    branch_id=target_branch_id,
                    variant_id=uuid.UUID(str(created_prod["variant_id"])),
                    movement_type="RESTOCK",
                    quantity_delta=opening_qty,
                    reference_type="csv_import_batch",
                    reference_id=batch.id,
                    reason="CSV onboarding opening stock",
                    actor_id=actor_user_id,
                )
                stocked_items += 1
    except IntegrityError as exc:
        raise ConflictError(
            "IMPORT_COMMIT_CONFLICT",
            "Database constraint conflict during CSV import; transaction rolled back cleanly.",
        ) from exc

    final_summary = {
        **(batch.summary_json or {}),
        "imported_count": created_products,
        "stocked_count": stocked_items,
        "error_rows_csv_available": bool(batch.error_rows_json),
    }
    batch.status = "committed"
    batch.idempotency_key = idempotency_key
    batch.committed_at_utc = now
    batch.summary_json = final_summary

    await record_audit_event(
        session,
        tenant_id=tenant_id,
        branch_id=target_branch_id,
        actor_user_id=actor_user_id,
        action="CATALOGUE_CSV_IMPORTED",
        entity_type="catalogue_import_batch",
        entity_id=batch.id,
        metadata=final_summary,
    )
    await session.flush()

    return {
        "batch_id": str(batch.id),
        "status": "committed",
        "already_committed": False,
        "summary": final_summary,
    }
