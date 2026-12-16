# Esisama Next-Sprint Specification: Promotions & Scheduled Price Lists

**Document type:** Next-Sprint Feature Specification  
**Target Sprint:** Post-MVP / Sprint N+1  
**Date:** 2026-12-12  
**Reference Standards & Specs:**
- `_docs/esisama-architecture-engineering-standards-v1.2.md` (§12, §13, §20, §23, §24)
- `_docs/architecture-erd-and-data-dictionary.md` (§3.3, §3.5, §4)
- `_docs/sync-protocol-spec.md` (§3.4, §3.5)
- `_docs/adrs/ADR-004.md` (Tax, Pricing, and Discount Consistency)

---

## 1. Current MVP Baseline & Known Limitations

In the shipped MVP, cloud pricing is authoritative and Desktop POS operates offline against cached SQLite state:

- **Cloud Price Management:**
  - `price_lists` (`apps/api/app/modules/catalogue/models.py`) supports `tenant_id`, `branch_id`, `name`, `currency`, and `is_default`. Only a single seeded `"Default Retail Price List"` is created automatically (`ensure_default_price_list`).
  - `POST /api/v1/product-prices` (`apps/api/app/modules/catalogue/router.py`) and `PATCH /api/v1/products/{product_id}` (`apps/api/app/modules/catalogue/service.py`) insert effective-dated rows into `product_prices` using `Decimal` (`NUMERIC(14,2)`).
- **Desktop POS Discounts:**
  - Cashiers can apply ad-hoc per-line (`discountMinor`) or order-level (`orderDiscountMinor`) discounts at checkout in `apps/desktop/electron/ui-server.ts` with a mandatory `discountReason`.
  - Discounts above `cashier_discount_limit_minor` require supervisor credentials and are audited in `sale_discounts`.
  - Order discounts are apportioned across lines prior to Ghana Act 1151 tax calculation (`ADR-004`).

### Known MVP Limitations to Resolve

1. **No Price List Creation Endpoint or UI:** Only `GET /api/v1/price-lists` exists on the backend; `"Accra Weekend Promo"` appears only as mock data in `apps/web/src/api/demo-adapter.ts`.
2. **Future-Dated & Expiring Promos Do Not Auto-Transition on Desktop:**
   - `create_product_price` closes currently open (`effective_to_utc IS NULL`) `product_prices` rows using the new `effective_from_utc` and bumps `ProductVariant.version` only at save time.
   - `list_catalogue_variants` selects only rows matching `effective_from_utc <= now` and `(effective_to_utc IS NULL OR effective_to_utc > now)`, ignoring `price_list_id` / `branch_id` precedence.
   - As a result, a future-dated promo saved before `effective_from_utc` is not pushed again when its start time arrives, and an expiring promo (`effective_to_utc`) leaves no replacement row on the backend and does not automatically revert on Desktop SQLite (`local_products`).
3. **Web Admin Cache Invalidation Gap:** In `apps/web/src/views/CatalogueView.vue`, `upsertPriceMutation.onSuccess` invalidates `['product-prices']` without invalidating `['products']`, so the **Products & Barcodes** tab shows stale unit prices until refetched.

---

## 2. Track A — Multi-Price-List & Offline-Safe Scheduled Promo Pricing (P0)

### 2.1 Data Model (`apps/api/app/modules/catalogue/models.py` + Alembic Migration)

- Extend **`price_lists`** (RLS-enabled, tenant-scoped):
  - `priority INT NOT NULL DEFAULT 0` (higher wins among competing active non-default promo price lists)
  - `is_active BOOLEAN NOT NULL DEFAULT true`
  - `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`
  - Retain `branch_id UUID NULL` (`NULL` = tenant-wide, non-null = branch-specific) and `is_default BOOLEAN NOT NULL DEFAULT false`.
- Add composite index on **`product_prices`**:
  - `(tenant_id, variant_id, price_list_id, effective_from_utc)`
  - Ensure every `product_prices` insert/update increments `product_prices.version` via `get_next_catalogue_version`.

### 2.2 Non-Destructive Price Windows & Precedence Resolution

- Creating a promo price on a non-default promo `price_list_id` must **never** close out open rows on the default retail price list.
- At checkout time `T` (`completed_at_utc`), both Cloud and Desktop must resolve the unit price for `(tenant_id, branch_id, variant_id)` deterministically using the following precedence order:
  1. Active non-default promo price list matching `branch_id` (highest `priority`, then newest `effective_from_utc`).
  2. Active non-default tenant-wide promo price list (`branch_id IS NULL`, highest `priority`, then newest `effective_from_utc`).
  3. Branch default price list (`branch_id = terminal.branch_id`, `is_default = true`).
  4. Tenant default price list (`branch_id IS NULL`, `is_default = true`).
- A `product_prices` row is eligible iff `effective_from_utc <= T` and `(effective_to_utc IS NULL OR effective_to_utc > T)`.
- Once `T >= effective_to_utc` on a promo window, resolution automatically falls back to the underlying default price without manual intervention.

### 2.3 Cloud API (`apps/api/app/modules/catalogue/router.py`)

- Add **`POST /api/v1/price-lists`** and **`PATCH /api/v1/price-lists/{price_list_id}`**:
  - Guarded by `require_permissions("catalogue:manage")` and `assert_subscription_allows_write`.
  - Record `PRICE_LIST_CREATED` / `PRICE_LIST_UPDATED` audit events.
- Update **`POST /api/v1/product-prices`**:
  - Validate `effective_to_utc > effective_from_utc` whenever `effective_to_utc` is supplied (`422` otherwise).
  - Auto-close open rows (`effective_to_utc IS NULL`) **only within the same `(price_list_id, variant_id)`** when adding an unbounded price, or reject overlapping time-boxed windows on the same `(price_list_id, variant_id)` with `409 Conflict`.

### 2.4 Offline-Safe Sync (`apps/api/app/modules/synchronisation/service.py` & `apps/desktop/local-db/`)

- Extend `GET /api/v1/sync/bootstrap` and `GET /api/v1/sync/changes` to sync `price_lists` and `product_prices` schedules (active + upcoming rows scoped to `tenant_id` and `terminal.branch_id` or `branch_id IS NULL`, keyed by monotonic `version > min_price_version`).
- Add Desktop SQLite tables in `apps/desktop/local-db/schema.ts`:
  - `local_price_lists` (`id`, `branch_id`, `name`, `currency`, `is_default`, `priority`, `is_active`, `updated_at_utc`)
  - `local_product_prices` (`id`, `price_list_id`, `variant_id`, `unit_price_minor`, `effective_from_utc`, `effective_to_utc`, `version`, `updated_at_utc`)
- Resolve effective unit price in Desktop checkout at `T = nowUtc()` using the exact precedence hierarchy in §2.2 so scheduled promos activate and expire accurately while offline.

### 2.5 Web Admin UI (`apps/web/src/views/CatalogueView.vue`)

- Add **New Price List** modal (`name`, scope: All Branches vs specific `branch_id`, `priority`, `is_active`).
- Add Price List filter and status badges (`Active`, `Scheduled`, `Expired`) on the **Effective-Dated Prices & Tax Config** tab.
- Update `upsertPriceMutation.onSuccess` to invalidate **both** `['product-prices']` and `['products']`.

---

## 3. Track B — Promotions & Campaign Rules Engine (P1)

### 3.1 Data Model

Add a tenant-scoped, RLS-enabled **`promotions`** table:

| Column | Type / Constraint | Notes |
|---|---|---|
| `id` | `UUID PK` | UUIDv7 |
| `tenant_id` | `UUID FK NOT NULL` | RLS tenant key |
| `branch_id` | `UUID NULL FK` | `NULL` = all branches |
| `name` | `TEXT NOT NULL` | Display / receipt label |
| `code` | `TEXT NULL` | Optional promo/coupon code (`UNIQUE (tenant_id, code)` where non-null) |
| `promo_type` | `TEXT CHECK (promo_type IN ('PERCENT_OFF','FIXED_AMOUNT_OFF','BUY_X_GET_Y','MIN_BASKET_DISCOUNT'))` | Rule evaluation kind |
| `scope` | `TEXT CHECK (scope IN ('LINE','ORDER'))` | Line-level or basket-level |
| `target_category_id` | `UUID NULL` | Optional category filter |
| `target_variant_id` | `UUID NULL` | Optional variant filter |
| `value_bps` | `INT NULL` | Basis points (e.g., `1000` = 10.00%) |
| `value_minor` | `BIGINT NULL` | Integer pesewas (`100` = GHS 1.00) |
| `min_quantity` | `INT NULL` | Minimum line quantity threshold |
| `min_basket_minor` | `BIGINT NULL` | Minimum basket threshold in pesewas |
| `buy_qty` | `INT NULL` | `BUY_X_GET_Y` trigger quantity |
| `get_qty` | `INT NULL` | `BUY_X_GET_Y` discounted/free quantity |
| `stackable` | `BOOLEAN NOT NULL DEFAULT false` | Whether combinable with other promos |
| `priority` | `INT NOT NULL DEFAULT 0` | Higher priority wins non-stackable tie-breaks |
| `starts_at_utc` | `TIMESTAMPTZ NOT NULL` | Schedule start |
| `ends_at_utc` | `TIMESTAMPTZ NULL` | Optional schedule end |
| `is_active` | `BOOLEAN NOT NULL DEFAULT true` | Administrative kill switch |
| `version` | `BIGINT NOT NULL DEFAULT 1` | Sync cursor monotonic version |
| `updated_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | Last modification timestamp |

Extend **`sale_discounts`** with:
- `promotion_id UUID NULL REFERENCES promotions(id)`
- `promotion_name_snapshot TEXT NULL`

### 3.2 Tax & Rounding Consistency (`ADR-004`)

- All promotion math executes in integer minor units (pesewas) and basis points (`bps`) using deterministic `roundHalfUp`—never binary floats.
- Evaluated promotions output `line_discount_minor` or `order_discount_minor` fed directly into the shared Ghana Act 1151 tax engines (`packages/tax-engine` in TypeScript and `apps/api/app/modules/sales/tax_engine.py` in Python).
- Extend `packages/test-vectors/tax-pricing-vectors.json` with canonical promotion test vectors:
  - `PERCENT_OFF` with `.5` pesewa tie-breaking via `roundHalfUp`.
  - `FIXED_AMOUNT_OFF` capped cleanly at line subtotal (never negative net/tax).
  - `MIN_BASKET_DISCOUNT` (`ORDER` scope) apportioned via largest-remainder across mixed `standard`, `zero-rate`, and `exempt` lines.
  - Non-stackable priority tie-breaking.
- Both Vitest (`packages/tax-engine`) and Pytest (`apps/api`) must pass 100% of shared vectors in CI.

### 3.3 Cloud API, Sync & Desktop Checkout

- **Cloud API:** `GET /api/v1/promotions`, `POST /api/v1/promotions`, `PATCH /api/v1/promotions/{promotion_id}` guarded by `catalogue:manage` and audited.
- **Downstream Sync:** `/api/v1/sync/bootstrap` and `/api/v1/sync/changes` deliver active and upcoming tenant/branch promotions into Desktop SQLite `local_promotions`.
- **Desktop POS Checkout:**
  - Automatically evaluates eligible active promotions (and supports optional promo code entry).
  - Displays applied promo name(s) on the POS cart and printed/digital receipt.
  - Queued offline sales preserve terminal billed totals and promotion discounts on `/api/v1/sync/push`, logging `TOTAL_MISMATCH` in `sync_conflicts` only if verification diverges (`ADR-004`).

---

## 4. Acceptance Criteria & Test Plan

- **Backend (Pytest):**
  - Tenant RLS isolation on `price_lists`, `product_prices`, and `promotions`.
  - `POST/PATCH /api/v1/price-lists` CRUD validation, permission checks, and audit events.
  - Precedence resolution across branch promo, tenant promo, branch default, and tenant default price lists, including automatic reversion after `effective_to_utc`.
  - Cross-language promotion test vectors passing against `packages/test-vectors/tax-pricing-vectors.json`.
- **Desktop POS (Vitest):**
  - Offline activation when `now_utc >= effective_from_utc` and offline reversion when `now_utc >= effective_to_utc` without network connectivity.
  - Idempotent SQLite upsert of `local_price_lists`, `local_product_prices`, and `local_promotions` honoring monotonic `version`.
  - Local promotion evaluator matching shared JSON test vectors identically to Python.
- **Web Admin (Playwright E2E):**
  - Create a branch-scoped promo price list, schedule a future-dated/time-boxed SKU promo price, and verify both **Pricing** and **Products & Barcodes** tabs reflect updates cleanly.
