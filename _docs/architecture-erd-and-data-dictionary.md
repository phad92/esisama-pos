# Esisama Architecture ERD and Data Dictionary

**Document type:** Target Database Architecture, ERD & Data Dictionary  
**Reference standards:** `_docs/esisama-architecture-engineering-standards-v1.2.md` (§6, §7, §13, §24) & `ADR-001`–`ADR-008`  
**Databases:** Cloud PostgreSQL 16 (authoritative multi-tenant store) + Desktop SQLite WAL (offline terminal store)  
**Date:** 2026-12-11  

---

## 1. Cross-Database Conventions

1. **Primary Keys (`UUIDv7`):** Every table uses RFC 9562 time-sortable UUIDv7 (`UUID` in PostgreSQL 16; canonical 36-character lowercase `TEXT` in SQLite). Never use auto-incrementing integers or external WooCommerce/provider IDs as primary keys (ADR-002).
2. **Monetary Precision (No Floats):**
   - **PostgreSQL:** `NUMERIC(14, 2)` for decimal currency values (GHS) alongside explicit `INTEGER`/`BIGINT` minor-unit (`*_minor` pesewa) audit columns where needed by cross-language calculation records. Binary floating-point types (`FLOAT`, `REAL`, `DOUBLE PRECISION`) are **forbidden**.
   - **SQLite:** `INTEGER NOT NULL` in pesewas (`1 GHS = 100 pesewas`) to avoid IEEE-754 floating-point drift in SQLite `REAL` affinity.
3. **Timestamps (UTC Only):**
   - **PostgreSQL:** `TIMESTAMPTZ NOT NULL DEFAULT now()` stored in UTC.
   - **SQLite:** `TEXT NOT NULL` ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SS.sssZ`).
4. **Tenant Isolation & PostgreSQL Row-Level Security (RLS):**
   - Every tenant-owned table includes `tenant_id UUID NOT NULL REFERENCES tenants(id)`.
   - The FastAPI application connects using a non-superuser role (`esisama_app`, `NOBYPASSRLS`).
   - On every authenticated request/job transaction, FastAPI verifies the user's or terminal's `tenant_id` from verified JWT/terminal credentials (never from a client-supplied `tenant_id` body/header claim) and executes:
     ```sql
     SELECT set_config('app.current_tenant_id', :verified_tenant_id::text, true);
     ```
   - Every tenant-scoped table enables `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` and `ALTER TABLE ... FORCE ROW LEVEL SECURITY` with:
     ```sql
     CREATE POLICY tenant_isolation_policy ON <table>
       USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
       WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);
     ```
   - Cross-tenant foreign keys are prevented at the schema level using composite unique constraints `(tenant_id, id)` where practical.

---

## 2. Entity-Relationship Diagram (Core Platform)

```mermaid
erDiagram
    TENANTS ||--o{ TENANT_MEMBERSHIPS : has
    USERS ||--o{ TENANT_MEMBERSHIPS : belongs_to
    USERS ||--o{ REFRESH_TOKENS : holds
    TENANTS ||--o{ BRANCHES : operates
    BRANCHES ||--o{ REGISTERS : contains
    REGISTERS ||--o{ TERMINALS : binds
    TERMINALS ||--o{ TERMINAL_CREDENTIALS : authenticates
    TENANTS ||--o{ SUBSCRIPTIONS : subscribes
    SUBSCRIPTIONS ||--o{ ENTITLEMENT_SNAPSHOTS : signs

    TENANTS ||--o{ PRODUCTS : owns
    PRODUCTS ||--o{ PRODUCT_VARIANTS : has
    PRODUCT_VARIANTS ||--o{ PRODUCT_BARCODES : identified_by
    PRODUCT_VARIANTS ||--o{ PRODUCT_PRICES : priced_by
    TENANTS ||--o{ TAX_CONFIGURATIONS : configures

    BRANCHES ||--o{ STOCK_MOVEMENTS : tracks
    PRODUCT_VARIANTS ||--o{ STOCK_MOVEMENTS : moves
    BRANCHES ||--o{ STOCK_BALANCES : projects
    PRODUCT_VARIANTS ||--o{ STOCK_BALANCES : balances

    TERMINALS ||--o{ CASH_SHIFTS : opens
    CASH_SHIFTS ||--o{ SALES : records
    SALES ||--o{ SALE_ITEMS : contains
    SALES ||--o{ SALE_TAXES : itemizes
    SALES ||--o{ PAYMENTS : settled_by
    PAYMENTS ||--o{ PAYMENT_EVENTS : logs
    SALES ||--o{ RETURNS : reverses
    SALES ||--o{ VOIDS : cancels
    SALES ||--o{ FISCAL_SUBMISSIONS : fiscalizes

    TERMINALS ||--o{ SYNC_DEVICES : registers
    SYNC_DEVICES ||--o{ SYNC_OPERATIONS : pushes
    SYNC_OPERATIONS ||--o{ SYNC_QUARANTINE : quarantines
```

---

## 3. Cloud PostgreSQL 16 Data Dictionary

### 3.1 Identity, Tenancy & Access

| Table | Key Columns (Types & Constraints) | RLS | Notes |
|---|---|---|---|
| `tenants` | `id UUID PK`, `slug TEXT UNIQUE NOT NULL`, `name TEXT NOT NULL`, `country_code CHAR(2) DEFAULT 'GH'`, `currency_code CHAR(3) DEFAULT 'GHS'`, `tin TEXT NULL`, `status TEXT NOT NULL`, `created_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ` | Platform/Scoped | Root business entity. |
| `tenant_settings` | `id UUID PK`, `tenant_id UUID FK UNIQUE`, `prices_include_tax BOOLEAN NOT NULL DEFAULT true`, `default_tax_config_id UUID NULL`, `receipt_footer TEXT`, `allow_momo_supervisor_override BOOLEAN DEFAULT true`, `updated_at TIMESTAMPTZ` | Yes | Tenant-level retail settings. |
| `users` | `id UUID PK`, `email TEXT UNIQUE NOT NULL`, `phone TEXT NULL`, `full_name TEXT NOT NULL`, `password_hash TEXT NOT NULL` (Argon2id), `is_active BOOLEAN NOT NULL DEFAULT true`, `created_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ` | Global Identity | Separated from tenant membership (§6). |
| `refresh_tokens` | `id UUID PK`, `user_id UUID FK`, `family_id UUID NOT NULL`, `token_hash CHAR(64) UNIQUE NOT NULL` (SHA-256), `expires_at TIMESTAMPTZ NOT NULL`, `revoked_at TIMESTAMPTZ NULL`, `replaced_by_id UUID NULL`, `created_at TIMESTAMPTZ` | User-scoped | Opaque rotating refresh tokens with reuse detection. |
| `tenant_memberships` | `id UUID PK`, `tenant_id UUID FK`, `user_id UUID FK`, `status TEXT CHECK (status IN ('active','suspended','revoked'))`, `pin_hash TEXT NULL` (Argon2id/scrypt), `pin_salt TEXT NULL`, `pin_version INT DEFAULT 1`, `UNIQUE (tenant_id, user_id)` | Yes | Links user to tenant + cached POS PIN credentials. |
| `roles` | `id UUID PK`, `tenant_id UUID NULL`, `code TEXT NOT NULL`, `name TEXT NOT NULL`, `is_system BOOLEAN DEFAULT false` | Tenant/System | `owner`, `admin`, `manager`, `supervisor`, `cashier`. |
| `permissions` | `id UUID PK`, `code TEXT UNIQUE NOT NULL`, `description TEXT NOT NULL` | Global | e.g., `sales:create`, `momo:override`, `inventory:adjust`. |
| `role_permissions` | `role_id UUID FK`, `permission_id UUID FK`, `PRIMARY KEY (role_id, permission_id)` | Global/Tenant | Server-side RBAC mapping. |
| `user_roles` | `id UUID PK`, `tenant_id UUID FK`, `membership_id UUID FK`, `role_id UUID FK`, `branch_id UUID NULL` | Yes | Optional branch-scoped role assignment. |
| `branches` | `id UUID PK`, `tenant_id UUID FK`, `code VARCHAR(8) NOT NULL`, `name TEXT NOT NULL`, `address TEXT`, `phone TEXT`, `is_active BOOLEAN DEFAULT true`, `UNIQUE (tenant_id, code)` | Yes | `code` used in receipt prefix `<BRANCH>`. |
| `registers` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `code VARCHAR(16) NOT NULL`, `name TEXT NOT NULL`, `UNIQUE (tenant_id, branch_id, code)` | Yes | Logical till lane. |
| `terminals` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `register_id UUID FK`, `code VARCHAR(8) NOT NULL`, `device_name TEXT`, `status TEXT CHECK (status IN ('active','revoked','retired'))`, `min_supported_version TEXT`, `last_seen_at TIMESTAMPTZ`, `UNIQUE (tenant_id, branch_id, code)` | Yes | `code` used in receipt `<TERM>`. |
| `terminal_credentials` | `id UUID PK`, `tenant_id UUID FK`, `terminal_id UUID FK`, `key_prefix VARCHAR(12) NOT NULL`, `secret_hash TEXT NOT NULL` (Argon2id/SHA-256), `status TEXT CHECK (status IN ('active','rotated','revoked'))`, `expires_at TIMESTAMPTZ NULL`, `created_at TIMESTAMPTZ` | Yes | Per-terminal API credentials (zero shared global secret). |

### 3.2 Subscriptions & Signed Entitlements

| Table | Key Columns | RLS | Notes |
|---|---|---|---|
| `plans` | `id UUID PK`, `code TEXT UNIQUE NOT NULL`, `name TEXT NOT NULL`, `currency CHAR(3) DEFAULT 'GHS'`, `price_amount NUMERIC(14,2)`, `billing_interval TEXT`, `limits_json JSONB`, `features_json JSONB`, `is_active BOOLEAN` | Global | Data-driven limits (`max_branches`, `max_terminals`, `max_users`). |
| `subscriptions` | `id UUID PK`, `tenant_id UUID FK`, `plan_id UUID FK`, `status TEXT CHECK (status IN ('trialing','active','past_due','grace_period','suspended','cancelled','expired'))`, `current_period_start TIMESTAMPTZ`, `current_period_end TIMESTAMPTZ`, `grace_until TIMESTAMPTZ`, `cancel_at_period_end BOOLEAN`, `updated_at TIMESTAMPTZ` | Yes | Supports prepaid Ghana MoMo renewals. |
| `subscription_events` | `id UUID PK`, `tenant_id UUID FK`, `subscription_id UUID FK`, `event_type TEXT`, `payload_json JSONB`, `actor_id UUID NULL`, `created_at TIMESTAMPTZ` | Yes | Immutable billing/subscription history. |
| `entitlement_snapshots` | `id UUID PK`, `tenant_id UUID FK`, `terminal_id UUID FK`, `monotonic_seq BIGINT NOT NULL`, `key_id TEXT NOT NULL`, `payload_json JSONB NOT NULL`, `signature_b64 TEXT NOT NULL` (Ed25519), `issued_at_utc TIMESTAMPTZ`, `grace_expires_at_utc TIMESTAMPTZ`, `UNIQUE (tenant_id, terminal_id, monotonic_seq)` | Yes | 7-day offline grace signed payload (ADR-007). |

### 3.3 Catalogue, Pricing & Tax Configurations

| Table | Key Columns | RLS | Notes |
|---|---|---|---|
| `categories` | `id UUID PK`, `tenant_id UUID FK`, `parent_id UUID NULL`, `name TEXT NOT NULL`, `sort_order INT DEFAULT 0`, `version BIGINT NOT NULL DEFAULT 1`, `updated_at TIMESTAMPTZ` | Yes | Hierarchical product categories. |
| `products` | `id UUID PK`, `tenant_id UUID FK`, `category_id UUID NULL`, `name TEXT NOT NULL`, `description TEXT`, `status TEXT CHECK (status IN ('active','draft','archived'))`, `tax_class TEXT CHECK (tax_class IN ('standard','zero-rate','exempt'))`, `track_inventory BOOLEAN NOT NULL DEFAULT true`, `version BIGINT NOT NULL DEFAULT 1`, `updated_at TIMESTAMPTZ` | Yes | Esisama-owned product identity. |
| `product_variants` | `id UUID PK`, `tenant_id UUID FK`, `product_id UUID FK`, `sku TEXT NOT NULL`, `name TEXT NOT NULL`, `attributes_json JSONB`, `cost_price NUMERIC(14,2) DEFAULT 0`, `is_active BOOLEAN DEFAULT true`, `version BIGINT NOT NULL DEFAULT 1`, `updated_at TIMESTAMPTZ`, `UNIQUE (tenant_id, sku)` | Yes | Sellable SKU unit. |
| `product_barcodes` | `id UUID PK`, `tenant_id UUID FK`, `variant_id UUID FK`, `barcode TEXT NOT NULL`, `is_primary BOOLEAN DEFAULT false`, `UNIQUE (tenant_id, barcode)` | Yes | Multiple barcodes per variant. |
| `price_lists` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID NULL`, `name TEXT NOT NULL`, `currency CHAR(3) DEFAULT 'GHS'`, `is_default BOOLEAN DEFAULT false` | Yes | Supports tenant default & branch-specific pricing (next-sprint `priority`, `is_active`, CRUD API in `_docs/next-sprint-promotions-and-pricing.md`). |
| `product_prices` | `id UUID PK`, `tenant_id UUID FK`, `price_list_id UUID FK`, `variant_id UUID FK`, `unit_price NUMERIC(14,2) NOT NULL`, `effective_from_utc TIMESTAMPTZ`, `effective_to_utc TIMESTAMPTZ NULL`, `version BIGINT NOT NULL DEFAULT 1` | Yes | `NUMERIC(14,2)` decimal price; no float. |
| `tax_configurations` | `id UUID PK`, `tenant_id UUID NULL`, `jurisdiction CHAR(2) NOT NULL DEFAULT 'GH'`, `code TEXT NOT NULL`, `name TEXT NOT NULL`, `vat_rate_bps INT NOT NULL` (1500), `nhil_rate_bps INT NOT NULL` (250), `getfund_rate_bps INT NOT NULL` (250), `effective_from_utc TIMESTAMPTZ NOT NULL`, `effective_to_utc TIMESTAMPTZ NULL`, `is_active BOOLEAN DEFAULT true` | Global/Tenant | Effective-dated Act 1151 config (ADR-004). |
| `external_product_mappings` | `id UUID PK`, `tenant_id UUID FK`, `integration_id UUID FK`, `product_id UUID FK`, `variant_id UUID NULL`, `external_product_id TEXT NOT NULL`, `external_variation_id TEXT NULL`, `UNIQUE (tenant_id, integration_id, external_product_id, external_variation_id)` | Yes | Optional WooCommerce/3rd-party ID mapping. |

### 3.4 Inventory Ledger & Balances

| Table | Key Columns | RLS | Notes |
|---|---|---|---|
| `stock_movements` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `variant_id UUID FK`, `movement_type TEXT NOT NULL`, `quantity_delta NUMERIC(14,3) NOT NULL`, `reference_type TEXT NOT NULL`, `reference_id UUID NOT NULL`, `oversell_flag BOOLEAN NOT NULL DEFAULT false`, `reason TEXT NOT NULL`, `actor_id UUID NOT NULL`, `terminal_id UUID NULL`, `occurred_at_utc TIMESTAMPTZ NOT NULL`, `created_at TIMESTAMPTZ NOT NULL` | Yes | Append-only authoritative stock ledger (ADR-003). |
| `stock_balances` | `tenant_id UUID FK`, `branch_id UUID FK`, `variant_id UUID FK`, `quantity_on_hand NUMERIC(14,3) NOT NULL DEFAULT 0`, `negative_flag BOOLEAN NOT NULL DEFAULT false`, `version BIGINT NOT NULL DEFAULT 1`, `last_movement_at_utc TIMESTAMPTZ`, `PRIMARY KEY (tenant_id, branch_id, variant_id)` | Yes | Derived projection; negative stock permitted. |
| `stock_adjustments` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `reason_code TEXT`, `notes TEXT`, `actor_id UUID`, `approved_by UUID NULL`, `created_at TIMESTAMPTZ` | Yes | Header for manual stock counts/write-offs. |
| `stock_transfers` | `id UUID PK`, `tenant_id UUID FK`, `from_branch_id UUID FK`, `to_branch_id UUID FK`, `status TEXT`, `created_by UUID`, `created_at TIMESTAMPTZ` | Yes | Multi-branch transfer header (Phase 7). |
| `inventory_reconciliation_alerts` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `variant_id UUID FK`, `alert_type TEXT CHECK (alert_type IN ('OVERSELL','COUNT_VARIANCE'))`, `quantity_on_hand NUMERIC(14,3)`, `status TEXT CHECK (status IN ('OPEN','ACKNOWLEDGED','RESOLVED'))`, `triggering_sale_id UUID NULL`, `resolved_by UUID NULL`, `resolved_at TIMESTAMPTZ NULL`, `created_at TIMESTAMPTZ` | Yes | Manager reconciliation alert queue (ADR-003). |

### 3.5 Sales, Payments, Shifts, Returns & Fiscalisation

| Table | Key Columns | RLS | Notes |
|---|---|---|---|
| `cash_shifts` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `register_id UUID FK`, `terminal_id UUID FK`, `cashier_id UUID FK`, `opening_float NUMERIC(14,2) NOT NULL`, `cash_paid_out NUMERIC(14,2) DEFAULT 0`, `expected_cash NUMERIC(14,2) NULL`, `closing_cash NUMERIC(14,2) NULL`, `variance NUMERIC(14,2) NULL`, `status TEXT CHECK (status IN ('OPEN','CLOSED'))`, `opened_at_utc TIMESTAMPTZ`, `closed_at_utc TIMESTAMPTZ NULL` | Yes | Cashier shift lifecycle. |
| `cash_movements` | `id UUID PK`, `tenant_id UUID FK`, `shift_id UUID FK`, `movement_type TEXT CHECK (movement_type IN ('PAID_IN','PAID_OUT','DROP'))`, `amount NUMERIC(14,2) NOT NULL`, `reason TEXT NOT NULL`, `actor_id UUID`, `supervisor_id UUID NULL`, `occurred_at_utc TIMESTAMPTZ` | Yes | Petty cash / drawer drops. |
| `sales` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `register_id UUID FK`, `terminal_id UUID FK`, `shift_id UUID FK`, `cashier_id UUID FK`, `customer_id UUID NULL`, `receipt_number TEXT NOT NULL`, `terminal_seq BIGINT NOT NULL`, `prev_hash CHAR(64) NOT NULL`, `row_hash CHAR(64) NOT NULL`, `status TEXT CHECK (status IN ('COMPLETED','VOIDED','PARTIALLY_RETURNED','RETURNED'))`, `currency CHAR(3) DEFAULT 'GHS'`, `tax_configuration_id UUID FK`, `prices_include_tax BOOLEAN NOT NULL`, `subtotal_amount NUMERIC(14,2)`, `discount_amount NUMERIC(14,2)`, `net_amount NUMERIC(14,2)`, `nhil_amount NUMERIC(14,2)`, `getfund_amount NUMERIC(14,2)`, `vat_amount NUMERIC(14,2)`, `total_amount NUMERIC(14,2)`, `oversell_warning BOOLEAN DEFAULT false`, `buyer_name TEXT NULL`, `buyer_tin TEXT NULL`, `completed_at_utc TIMESTAMPTZ`, `UNIQUE (tenant_id, receipt_number)`, `UNIQUE (terminal_id, terminal_seq)` | Yes | Financially immutable completed sale record. |
| `sale_items` | `id UUID PK`, `tenant_id UUID FK`, `sale_id UUID FK`, `line_index INT NOT NULL`, `product_id UUID FK`, `variant_id UUID FK`, `sku_snapshot TEXT NOT NULL`, `name_snapshot TEXT NOT NULL`, `tax_class TEXT NOT NULL`, `quantity NUMERIC(14,3) NOT NULL`, `unit_price NUMERIC(14,2) NOT NULL`, `subtotal_amount NUMERIC(14,2)`, `line_discount_amount NUMERIC(14,2)`, `apportioned_order_discount NUMERIC(14,2)`, `net_amount NUMERIC(14,2)`, `nhil_amount NUMERIC(14,2)`, `getfund_amount NUMERIC(14,2)`, `vat_amount NUMERIC(14,2)`, `line_total_amount NUMERIC(14,2)` | Yes | Exact per-line inputs & Act 1151 outputs. |
| `sale_discounts` | `id UUID PK`, `tenant_id UUID FK`, `sale_id UUID FK`, `scope TEXT CHECK (scope IN ('LINE','ORDER'))`, `sale_item_id UUID NULL`, `amount NUMERIC(14,2)`, `reason TEXT`, `authorized_by UUID NULL` | Yes | Discount audit trail (planned next-sprint `promotion_id` FK to `promotions` per `_docs/next-sprint-promotions-and-pricing.md`). |
| `sale_taxes` | `id UUID PK`, `tenant_id UUID FK`, `sale_id UUID FK`, `sale_item_id UUID NULL`, `tax_code TEXT`, `rate_bps INT`, `taxable_base NUMERIC(14,2)`, `tax_amount NUMERIC(14,2)` | Yes | Normalized tax ledger for jurisdiction reporting. |
| `payments` | `id UUID PK`, `tenant_id UUID FK`, `sale_id UUID FK`, `method TEXT CHECK (method IN ('CASH','MOMO'))`, `provider TEXT NULL` (`simulator`,`hubtel`,`paystack`), `provider_ref TEXT NULL`, `status TEXT CHECK (status IN ('pending','confirmed','failed','timed_out','reversed'))`, `amount NUMERIC(14,2) NOT NULL`, `received_amount NUMERIC(14,2) NOT NULL`, `change_amount NUMERIC(14,2) NOT NULL`, `phone_masked TEXT NULL`, `goods_released_override BOOLEAN NOT NULL DEFAULT false`, `override_by UUID NULL`, `override_reason TEXT NULL`, `idempotency_key TEXT NOT NULL`, `initiated_at_utc TIMESTAMPTZ`, `confirmed_at_utc TIMESTAMPTZ NULL`, `UNIQUE (tenant_id, idempotency_key)` | Yes | Supports Cash and asynchronous MoMo lifecycle (ADR-006). |
| `payment_events` | `id UUID PK`, `tenant_id UUID FK`, `payment_id UUID FK`, `from_status TEXT`, `to_status TEXT`, `source TEXT` (`terminal`,`webhook`,`poll`,`supervisor_override`), `provider_ref TEXT NULL`, `payload_json JSONB`, `created_at TIMESTAMPTZ` | Yes | Append-only payment reconciliation history. |
| `payment_reconciliations` | `id UUID PK`, `tenant_id UUID FK`, `payment_id UUID FK`, `reason TEXT`, `status TEXT CHECK (status IN ('NEEDS_RECONCILIATION','RECONCILED','WRITE_OFF'))`, `resolved_by UUID NULL`, `notes TEXT NULL`, `created_at TIMESTAMPTZ`, `resolved_at TIMESTAMPTZ NULL` | Yes | Tracks supervisor overrides, timeouts, and reversals. |
| `payment_allocations` | `id UUID PK`, `tenant_id UUID FK`, `payment_id UUID FK`, `sale_id UUID FK`, `amount NUMERIC(14,2)` | Yes | Supports split tenders cleanly. |
| `returns` | `id UUID PK`, `tenant_id UUID FK`, `sale_id UUID FK`, `branch_id UUID FK`, `terminal_id UUID FK`, `credit_note_number TEXT NOT NULL`, `reason TEXT NOT NULL`, `actor_id UUID`, `approved_by UUID NULL`, `total_refund_amount NUMERIC(14,2)`, `created_at TIMESTAMPTZ` | Yes | Partial/full return header (`CN-...`). |
| `return_items` | `id UUID PK`, `tenant_id UUID FK`, `return_id UUID FK`, `sale_item_id UUID FK`, `quantity NUMERIC(14,3)`, `net_amount NUMERIC(14,2)`, `nhil_amount NUMERIC(14,2)`, `getfund_amount NUMERIC(14,2)`, `vat_amount NUMERIC(14,2)`, `total_amount NUMERIC(14,2)`, `restock BOOLEAN DEFAULT true` | Yes | Per-line proportional tax reversal. |
| `refunds` | `id UUID PK`, `tenant_id UUID FK`, `return_id UUID FK`, `payment_id UUID FK`, `method TEXT`, `amount NUMERIC(14,2)`, `status TEXT`, `provider_ref TEXT NULL`, `created_at TIMESTAMPTZ` | Yes | Refund tender payout record. |
| `voids` | `id UUID PK`, `tenant_id UUID FK`, `sale_id UUID FK UNIQUE`, `reason TEXT NOT NULL`, `actor_id UUID`, `approved_by UUID`, `created_at TIMESTAMPTZ` | Yes | Explicit sale void record. |
| `fiscal_submissions` | `id UUID PK`, `tenant_id UUID FK`, `sale_id UUID NULL`, `return_id UUID NULL`, `document_type TEXT CHECK (document_type IN ('INVOICE','CREDIT_NOTE'))`, `submission_ref TEXT UNIQUE NOT NULL`, `mode TEXT CHECK (mode IN ('mock','sandbox','production'))`, `status TEXT CHECK (status IN ('PENDING','SUBMITTING','UNKNOWN','SIGNED','FAILED','REQUIRES_RECONCILIATION'))`, `sdc_id TEXT NULL`, `qr_payload TEXT NULL`, `is_simulation BOOLEAN NOT NULL DEFAULT true`, `updated_at TIMESTAMPTZ` | Yes | GRA E-VAT state machine (ADR-004). |
| `fiscal_submission_attempts` | `id UUID PK`, `tenant_id UUID FK`, `submission_id UUID FK`, `attempt_no INT`, `http_status INT NULL`, `response_json JSONB NULL`, `error_message TEXT NULL`, `attempted_at TIMESTAMPTZ` | Yes | Audit log of fiscal retries. |

### 3.6 Customers, Suppliers, Purchasing, Sync & Audit

| Table | Key Columns | RLS | Notes |
|---|---|---|---|
| `customers` | `id UUID PK`, `tenant_id UUID FK`, `name TEXT NOT NULL`, `phone TEXT NULL`, `email TEXT NULL`, `tin TEXT NULL`, `created_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ` | Yes | Retail customer directory. |
| `suppliers` | `id UUID PK`, `tenant_id UUID FK`, `name TEXT NOT NULL`, `phone TEXT NULL`, `email TEXT NULL`, `tin TEXT NULL` | Yes | Phase 7 supplier record. |
| `purchase_orders`, `purchase_order_items`, `goods_receipts`, `goods_receipt_items` | Standard `UUID PK`, `tenant_id UUID FK`, `branch_id UUID FK`, `supplier_id UUID FK`, `variant_id UUID FK`, `quantity`, `unit_cost NUMERIC(14,2)` | Yes | Phase 7 purchasing & receiving (§7). |
| `integrations`, `integration_credentials`, `external_order_mappings` | `id UUID PK`, `tenant_id UUID FK`, `provider TEXT`, `encrypted_secret BYTEA` | Yes | Encrypted external credentials; never plaintext. |
| `sync_devices`, `sync_sessions`, `sync_cursors` | `id UUID PK`, `tenant_id UUID FK`, `terminal_id UUID FK`, `client_version TEXT`, `last_cursor TEXT`, `last_sync_at TIMESTAMPTZ` | Yes | Device sync session & cursor tracking. |
| `sync_operations` | `id UUID PK`, `tenant_id UUID FK`, `terminal_id UUID FK`, `operation_id UUID NOT NULL`, `idempotency_key TEXT NOT NULL`, `event_type TEXT`, `event_schema_version INT`, `status TEXT`, `processed_at TIMESTAMPTZ`, `UNIQUE (tenant_id, idempotency_key)` | Yes | Cloud inbox / operation deduplication. |
| `sync_conflicts` | `id UUID PK`, `tenant_id UUID FK`, `terminal_id UUID FK`, `conflict_type TEXT` (`OVERSELL`,`TOTAL_MISMATCH`,`VERSION_STALE`), `entity_type TEXT`, `entity_id UUID`, `detail_json JSONB`, `status TEXT CHECK (status IN ('OPEN','RESOLVED'))`, `resolved_by UUID NULL`, `created_at TIMESTAMPTZ` | Yes | Persisted domain conflicts for manager review. |
| `sync_quarantine` | `id UUID PK`, `tenant_id UUID FK`, `terminal_id UUID FK`, `operation_id UUID NOT NULL`, `event_type TEXT`, `payload_json JSONB`, `failure_reason TEXT`, `attempt_count INT`, `status TEXT CHECK (status IN ('QUARANTINED','RETRY_PENDING','RESOLVED','DISCARDED'))`, `last_attempt_at TIMESTAMPTZ` | Yes | Failed sync items isolated for inspection/retry. |
| `idempotency_records` | `id UUID PK`, `tenant_id UUID FK`, `scope TEXT`, `idempotency_key TEXT NOT NULL`, `request_hash CHAR(64) NOT NULL`, `response_status INT`, `response_body JSONB`, `expires_at TIMESTAMPTZ`, `UNIQUE (tenant_id, scope, idempotency_key)` | Yes | Protects `/sales`, `/payments`, `/sync/push`. |
| `webhook_deliveries` | `id UUID PK`, `provider TEXT NOT NULL`, `external_event_id TEXT NOT NULL`, `tenant_id UUID NULL`, `signature_valid BOOLEAN NOT NULL`, `payload_hash CHAR(64) NOT NULL`, `processed_status TEXT`, `received_at TIMESTAMPTZ`, `UNIQUE (provider, external_event_id)` | Scoped | Prevents duplicate MoMo webhook execution. |
| `audit_events` | `id UUID PK`, `tenant_id UUID FK`, `branch_id UUID NULL`, `terminal_id UUID NULL`, `actor_user_id UUID NULL`, `action TEXT NOT NULL`, `entity_type TEXT`, `entity_id UUID NULL`, `metadata_json JSONB`, `occurred_at_utc TIMESTAMPTZ` | Yes | Immutable security & financial audit log. |

---

## 4. Desktop Local SQLite Schema (`apps/desktop/local-db`)

SQLite operates with `PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON;`. Money is stored in **integer pesewas (`*_minor`)**; IDs are **UUIDv7 `TEXT`**; timestamps are **UTC ISO-8601 `TEXT`**.

### Key Local Tables

- **`terminal_identity`**: `singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1)`, `tenant_id TEXT NOT NULL`, `branch_id TEXT NOT NULL`, `branch_code TEXT NOT NULL`, `register_id TEXT NOT NULL`, `terminal_id TEXT NOT NULL`, `terminal_code TEXT NOT NULL`, `registered_at_utc TEXT NOT NULL`.
- **`entitlement_snapshots`**: `id TEXT PRIMARY KEY`, `monotonic_seq INTEGER NOT NULL UNIQUE`, `payload_json TEXT NOT NULL`, `signature_b64 TEXT NOT NULL`, `subscription_status TEXT NOT NULL`, `issued_at_utc TEXT NOT NULL`, `grace_expires_at_utc TEXT NOT NULL`, `verified_at_utc TEXT NOT NULL`.
- **`cached_cashiers`**: `id TEXT PRIMARY KEY`, `name TEXT NOT NULL`, `role TEXT NOT NULL`, `status TEXT NOT NULL CHECK (status IN ('active','revoked'))`, `offline_verifier TEXT NOT NULL`, `salt TEXT NOT NULL`, `pin_version INTEGER NOT NULL DEFAULT 1`, `failed_attempts INTEGER NOT NULL DEFAULT 0`, `locked_until_utc TEXT NULL`, `synced_at_utc TEXT NOT NULL`.
- **`local_products` / `local_product_variants` / `local_product_barcodes`**: Keyed by Esisama UUIDv7 (`product_id`, `variant_id`), storing `sku`, `barcode`, `price_minor`, `tax_class`, `track_inventory`, `version`.
- **`local_price_lists` / `local_product_prices` / `local_promotions`** *(Planned — Next Sprint)*: Offline-safe scheduled price-list schedules and promotion rules per `_docs/next-sprint-promotions-and-pricing.md`.
- **`local_tax_configurations`**: `id TEXT PRIMARY KEY`, `code TEXT NOT NULL`, `vat_rate_bps INTEGER NOT NULL`, `nhil_rate_bps INTEGER NOT NULL`, `getfund_rate_bps INTEGER NOT NULL`, `effective_from_utc TEXT NOT NULL`, `effective_to_utc TEXT NULL`.
- **`local_stock_balances`**: `variant_id TEXT PRIMARY KEY`, `quantity_on_hand INTEGER NOT NULL DEFAULT 0`, `negative_flag INTEGER NOT NULL DEFAULT 0`, `updated_at_utc TEXT NOT NULL` (allows negative balances; no `>= 0` constraint).
- **`local_stock_movements`**: `id TEXT PRIMARY KEY`, `variant_id TEXT NOT NULL`, `movement_type TEXT NOT NULL`, `quantity_delta INTEGER NOT NULL`, `reference_type TEXT NOT NULL`, `reference_id TEXT NOT NULL`, `oversell_flag INTEGER NOT NULL DEFAULT 0`, `reason TEXT NOT NULL`, `actor_id TEXT NOT NULL`, `occurred_at_utc TEXT NOT NULL`, `sync_status TEXT NOT NULL DEFAULT 'PENDING'`.
- **`local_sequences`**: `sequence_key TEXT PRIMARY KEY` (e.g., `RECEIPT:20261211`, `CREDIT_NOTE:20261211`, `TERMINAL_GLOBAL`), `current_value INTEGER NOT NULL`.
- **`local_sales` / `local_sale_items` / `local_payments`**: Mirror cloud `sales` / `sale_items` / `payments` with `receipt_number` (`<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>`), `terminal_seq`, `prev_hash`, `row_hash`, `oversell_warning`, MoMo `status` (`pending|confirmed|failed|timed_out|reversed`), `goods_released_override`, `override_by`, `override_reason`.
- **`outbox_events`**: `id TEXT PRIMARY KEY` (UUIDv7 `operation_id`), `idempotency_key TEXT NOT NULL UNIQUE`, `event_type TEXT NOT NULL`, `event_schema_version INTEGER NOT NULL DEFAULT 1`, `aggregate_id TEXT NOT NULL`, `payload TEXT NOT NULL`, `status TEXT NOT NULL CHECK (status IN ('PENDING','PROCESSING','COMPLETED','FAILED','QUARANTINED'))`, `attempts INTEGER NOT NULL DEFAULT 0`, `next_attempt_at_utc TEXT NOT NULL`, `locked_until_utc TEXT NULL`, `last_error TEXT NULL`, `created_at_utc TEXT NOT NULL`.
- **`outbox_attempts`**: `id TEXT PRIMARY KEY`, `outbox_event_id TEXT NOT NULL REFERENCES outbox_events(id) ON DELETE CASCADE`, `attempt_no INTEGER NOT NULL`, `http_status INTEGER NULL`, `error_code TEXT NULL`, `error_message TEXT NULL`, `attempted_at_utc TEXT NOT NULL`.
- **`sync_cursors`**, **`fiscal_submissions`**, **`fiscal_audit_logs`**, **`local_audit_logs`**, **`local_settings`** (including DPAPI-protected `dpapi_high_water_utc` and `dpapi_last_entitlement_seq`).
