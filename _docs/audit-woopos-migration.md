# WooPOS to Esisama Migration Audit

**Document type:** Phase 1 Architecture Review & Migration Audit  
**Reference standard:** `_docs/esisama-architecture-engineering-standards-v1.2.md` (§19)  
**Source baseline audited:** `D:\antigravity\apps\woopos` (read-only audit; untouched)  
**Date:** 11 December 2026  

---

## Executive Summary

The existing `woopos` repository provides a solid, battle-tested Windows desktop POS foundation built on Electron 45, Node.js 22 built-in `node:sqlite`, TypeScript strict mode, ESC/POS thermal receipt printing, Windows DPAPI protection, monotonic clock tamper detection, SHA-256 receipt hash-chaining, GRA E-VAT submission idempotency, and Ghana Act 1151 tax math. However, its domain model, sync client, and database schema are tightly coupled to a single-store WordPress/WooCommerce backend (`wc_product_id`, `variation_id`, `wc_order_id`, `wc_refund_id`, HMAC-per-store auth without multi-tenancy or branches).

Esisama retains the proven Electron shell, hardware/printing/scanner modules, SQLite WAL durability patterns, encrypted `.bak` backup design, and tax engine core while replacing WooCommerce-coupled identity, single-tenant sync, and local-only inventory blocking with a multi-tenant, UUIDv7-identified, PostgreSQL RLS + FastAPI + Vue 3 architecture.

---

## 1. Audit of Current Modules and Dependencies

### 1.1 Workspace Packages (`packages/*`)

| Package | Current Name | Dependencies | Role & Assessment |
|---|---|---|---|
| `packages/shared-types` | `@woopos/shared-types` | None | Defines `RECEIPT_CURRENCY_LABEL`, `DrawerPin`, `ScannerMode`, `CashierRole`, `FiscalStatus`, `SyncStatus`, `ConflictType`, `ConflictStatus`, `ESCPOS_COMMANDS`. Clean, zero runtime deps. **Action:** Rename to `@esisama/shared-types` and extend with Esisama payment/sync/entitlement enums. |
| `packages/contracts` | `@woopos/contracts` | `@woopos/shared-types` | Defines `CashierDto`, `ProductChangeDto`, `BootstrapResponse`, `OrderLineItemPayload`, `CreatePosOrderRequest`, `CreatePosOrderResponse`, `RefundChangeDto`, `LocalSaleRecord`, `PosRepository`. Tightly coupled to `wcProductId`, `variationId`, `wcOrderId`, `wcRefundId`. **Action:** Refactor to `@esisama/contracts` with Esisama UUIDv7 contracts (`productId`, `variantId`, `saleId`, `refundId`), MoMo tender contracts, and Ed25519 entitlement snapshot schemas. |
| `packages/tax-engine` | `@woopos/tax-engine` | None | Implements Ghana Act 1151 (`15%` VAT, `2.5%` NHIL, `2.5%` GETFund), `calculateLineTax`, `calculateBasketTax`. Uses `node --test`. **Action:** Refactor to `@esisama/tax-engine`, support effective-dated `TaxConfig`, explicit pesewa half-up rounding, order-level discount allocation or explicit line discounts, and verify against shared `packages/test-vectors/tax-pricing-vectors.json` via Vitest. |

### 1.2 Desktop Application (`apps/desktop`)

| Module Path | Responsibility | Dependencies / Notes | Disposition |
|---|---|---|---|
| `electron/main.ts` | Electron `BrowserWindow`, sandbox (`contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`), origin lock, `.env` lookup | `electron`, `start-ui.ts`, `uninstall-backup.ts` | **Retain & Evolve** (rebrand `WOOPOS_*` env/paths via staged compatibility, wire native IPC/preload where needed) |
| `electron/preload.ts` | Sandboxed preload stub | None | **Retain & Expand** (narrow validated IPC bridge) |
| `electron/ui-server.ts` | Local `127.0.0.1` HTTP server (~70 KB), CSRF, session cookie, REST handlers for UI | `node:http`, `sqlite-repository.ts`, `pos-controller.ts`, `offline-auth.ts` | **Evolve** (keep loopback + CSRF + idle timeout; replace WooPOS-only sync endpoints with Esisama `/api/v1` client) |
| `electron/start-ui.ts` | Bootstraps DB, adapters, sync timers, UI server | `runtime-config.ts`, `ui-server.ts` | **Evolve** |
| `electron/runtime-config.ts` | Fail-closed `production`/`development` env validator & adapter factory | `dpapi.ts`, `windows-spooler.ts`, `gra-evat.ts` | **Evolve** (map `WOOPOS_*` -> `ESISAMA_*` with documented deprecation aliases) |
| `electron/ipc/pos-controller.ts` | Shift lifecycle, cash paid-out, sale orchestration, Z-report, hardware actions | `@woopos/*`, `sqlite-repository.ts`, `escpos-receipt.ts`, `gra-evat.ts` | **Evolve** (remove hard block on negative stock; add MoMo `pending`/`confirmed` gate + supervisor override; UUIDv7 IDs) |
| `electron/printing/escpos-receipt.ts` & `windows-spooler.ts` | 58mm/80mm ESC/POS receipt builder, native & raster QR, cash drawer kick, raw Windows spooler | `@woopos/shared-types`, `@woopos/contracts` | **Retain Unchanged** (update imports to `@esisama/*`, add branch/terminal/MoMo fields on receipt) |
| `electron/scanner/barcode-scanner.ts` | Keyboard-wedge / USB-COM / HID-POS scanner abstraction | Node built-ins | **Retain Unchanged** |
| `electron/security/dpapi.ts` | Windows DPAPI `SecretProtector` + `ElectronSafeStorageProtector` + `InMemoryTestProtector` | Electron `safeStorage` / PowerShell DPAPI | **Retain Unchanged** |
| `electron/security/monotonic-clock.ts` | Encrypted `dpapi_last_seen_time_ms` tamper guard (5s NTP jitter tolerance) | `sqlite-repository.ts`, `dpapi.ts` | **Retain & Extend** (integrate with Ed25519 entitlement `monotonic_seq` + `high_water_utc`) |
| `electron/security/offline-auth.ts` | Scrypt / legacy HMAC-SHA256 PIN verifier, 5-attempt lockout (15 min), configurable TTL | `node:crypto`, `monotonic-clock.ts` | **Evolve** (align with 7-day Ed25519 entitlement grace, Argon2id/scrypt PIN caching, immediate lock on revocation sync) |
| `electron/security/sqlite-backup.ts` & `uninstall-backup.ts` | `VACUUM INTO` + AES-256-GCM encrypted `.wooposbak` snapshots + pre-uninstall backup | `node:crypto`, `node:sqlite` | **Retain & Rebrand** (support `.esisamabak` while keeping `.wooposbak` read compatibility) |
| `electron/sync/connector-client.ts` | HMAC-SHA256 client for `/wp-json/woopos/v1/*` | `@woopos/contracts` | **Replace** with Esisama `/api/v1/...` sync client (Bearer JWT / terminal credentials + Ed25519 entitlement verification) |
| `electron/sync/catalogue-sync.ts` | Bootstrap + incremental cursor sync for products & cashiers | `connector-client.ts`, `sqlite-repository.ts`, `monotonic-clock.ts` | **Replace/Refactor** for Esisama `/api/v1/sync/bootstrap` & `/api/v1/sync/changes` |
| `electron/sync/outbox-worker.ts` | Exponential backoff outbox worker, shift/audit/stock sync, refund polling | `connector-client.ts`, `gra-evat.ts` | **Evolve** (add `QUARANTINED` state after max retries, manual retry API, MoMo reconciliation sync) |
| `electron/sync/gra-evat.ts` | GRA E-VAT invoice & credit-note submission state machine (`PENDING`, `SUBMITTING`, `UNKNOWN`, `SIGNED`, `FAILED`, `REQUIRES_RECONCILIATION`) | `@woopos/contracts`, `node:sqlite` | **Retain & Refactor** (explicit `mock` vs `sandbox` vs `production` mode; remove `wcRefundId` dependency) |
| `local-db/schema.ts`, `sqlite-repository.ts`, `hash-chain.ts` | SQLite WAL schema, `BEGIN IMMEDIATE` transactions, SHA-256 sale hash chain | `node:sqlite`, `node:crypto` | **Evolve** (add `tenant_id`, `branch_id`, `terminal_id`, `product_id`, `variant_id`, `entitlement_snapshots`, `quarantined` outbox state, allow negative stock with alert flag) |
| `src/ui/*` | Vanilla HTML/JS/CSS POS terminal UI | Served by `ui-server.ts` | **Retain Baseline & Evolve** alongside new `apps/web` (Vue 3 + Tailwind) |

### 1.3 Excluded Components
- `apps/wp-plugin/` (WordPress/WooCommerce PHP plugin): **Excluded** from Esisama core repo. WooCommerce becomes an optional Phase 7 backend integration adapter using `external_product_mappings` and `external_order_mappings`.
- `scripts/`: `backup-restore.mjs`, `phase1-poc-verify.mjs`, `prepare-package-env.mjs`, `stage3-hardware-probe.mjs` copied as baseline and scheduled for `WOOPOS_*` -> `ESISAMA_*` updates during desktop evolution.

---

## 2. WooCommerce-Specific Assumptions in the Domain Model

1. **Primary Product Keys:** `local_products` uses `PRIMARY KEY (wc_product_id, variation_id)` (integers assigned by WordPress). Simple products hardcode `variation_id = 0`.
2. **Sale & Stock Item Foreign Keys:** `local_sale_items` and `local_stock_movements` store `wc_product_id` and `variation_id` instead of Esisama-owned product/variant UUIDs.
3. **Order & Refund Identity:** `local_sales.wc_order_id` (`INTEGER`) and `processed_refunds.wc_refund_id` (`INTEGER PRIMARY KEY`) assume WordPress is the source of truth for orders and refunds.
4. **Product Status Enum:** `ProductChangeDto.status` uses WordPress post statuses `'publish' | 'draft' | 'trash'` rather than Esisama domain statuses (`active`, `archived`, `draft`).
5. **Single-Store Singleton Settings:** `prices_include_tax` and `store_currency` are stored as global `local_settings` keys without `tenant_id` or `branch_id` scoping.
6. **Connector API Routes:** All sync endpoints hardcode `/woopos/v1/...` under WordPress `/wp-json` with single-secret HMAC signing (`X-WooPOS-Signature`).

---

## 3. Product Identity and External ID Dependencies

- **Current State:** Every local table and contract (`ProductChangeDto`, `OrderLineItemPayload`, `CreatePosOrderResponse`, `RefundChangeDto`) treats `wcProductId` + `variationId` as the canonical identity. Creating a product without WooCommerce is impossible in `woopos`.
- **Target State (Standards §3.1, §7, ADR-002):**
  - Esisama owns canonical `products.id` (`UUIDv7`) and `product_variants.id` (`UUIDv7`).
  - Barcodes live in `product_barcodes` (supporting multiple barcodes per variant).
  - External identifiers (WooCommerce product/variation IDs, supplier SKUs) live strictly in `external_product_mappings (tenant_id, integration_id, entity_type, internal_id, external_id, external_parent_id)` and `external_order_mappings`.
  - No core table (`sales`, `sale_items`, `stock_movements`, `stock_balances`) references any external platform ID.

---

## 4. Sale, Stock, Payment, and Outbox Transaction Boundaries

### Current Boundaries (`woopos`)
1. **Sale Completion (`PosController.completeCashSale` -> `SqlitePosRepository.allocateAndSaveSaleAtomically`):**
   - Executes inside a single SQLite `BEGIN IMMEDIATE ... COMMIT` transaction.
   - Allocates `receipt_seq` monotonically (`MAX(receipt_seq) + 1`), computes `prev_hash` and `row_hash` (`SHA-256` over canonical pipe-delimited sale fields).
   - **Stock Check:** Currently **throws and aborts sale** if `manage_stock = 1` and `cached_stock < quantity` (both in `PosController` and `UPDATE ... WHERE cached_stock >= ?` in `sqlite-repository.ts`).
   - Inserts `local_sales`, `local_sale_items`, `local_payments` (single payment row; `method` `'CASH' | 'MOMO'`), and `outbox_events` (`event_type = 'ORDER_CREATE'`).
   - **Post-commit GRA E-VAT:** `graFiscal.fiscalizeSale()` runs *after* local sale commit. If GRA fails or is offline, it inserts a separate `GRA_INVOICE` outbox event.
2. **Outbox Worker (`OutboxWorker`):**
   - Polls `outbox_events` (`status = 'PENDING' AND next_attempt_at <= now`), acquires a `locked_until` lease.
   - Retries with exponential backoff (`5s * 2^(attempts-1)` capped at `5m`), max 8 attempts before setting `status = 'FAILED'`.
   - **Gap:** No distinct `QUARANTINED` state or preserved attempt-history table; `syncPendingShiftsAndAudits` bypasses `outbox_events` by directly querying `local_shifts`, `local_audit_logs`, and `local_stock_movements` where `sync_status != 'SYNCED'`.

### Required Esisama Evolution
- **Stock:** Remove checkout stock block (ADR-003). Always write a `stock_movements` delta row and update derived `stock_balances` (allowing negative balance), setting `oversell_flag = true` and raising a cashier warning + manager reconciliation alert.
- **MoMo Tender:** Do not mark sale/goods released on `pending` MoMo without `confirmed` status or an audited supervisor override (ADR-006).
- **Outbox:** Route *all* offline mutations (sales, voids, returns, payments, shifts, stock movements, audits) uniformly through `outbox_events` with `PENDING -> PROCESSING -> COMPLETED | FAILED -> QUARANTINED` and a preserved `outbox_attempts` log.

---

## 5. Tenant, Branch, Register, and Terminal Concepts

- **Current State:** `woopos` has **no** `tenant_id`, **no** `branch_id`, and **no** `register_id`. Only `terminal_id` exists as a string (`WOOPOS_TERMINAL_ID`, default `'till-1'`). Every terminal implicitly belongs to one WordPress site.
- **Target State (Standards §6, ERD):**
  - `tenants` (business) -> `branches` (physical store/location, short `code` for receipts) -> `registers` (logical till lane) -> `terminals` (bound physical device with `terminal_credentials`).
  - Every local SQLite database binds to exactly one `(tenant_id, branch_id, register_id, terminal_id)` tuple established during online terminal registration.
  - Every cloud PostgreSQL table carries `tenant_id` (enforced via `NOT NULL`, composite FKs, and PostgreSQL Row-Level Security `app.current_tenant_id`).

---

## 6. Authentication and Offline Authorisation

- **Current State (`woopos`):**
  - **Terminal-to-Server Auth:** Shared `WOOPOS_HMAC_SECRET` per terminal signing `METHOD\nPATH\nTIMESTAMP\nBODY_SHA256`. No user-level JWTs, no refresh token rotation, no RBAC permission matrix beyond `'cashier' | 'supervisor' | 'admin'`.
  - **Offline Cashier Auth (`offline-auth.ts`):** Caches `offline_verifier` (scrypt or legacy `hmac-sha256:`), `salt`, `role`, `status` (`active | revoked`), `cached_at`, `expires_at`. Default TTL is 48 hours (`min(48h, graOfflineAllowanceHours)`), bypassed if `hasOpenShift = true`. Lockout after 5 failed PIN attempts for 15 minutes. Uses `MonotonicClockGuard` (`dpapi_last_seen_time_ms`).
- **Target State (Locked Decisions #6 & #7, ADR-007):**
  - **Cloud Auth:** Self-contained FastAPI identity module — Argon2id password hashing, short-lived JWT access tokens (e.g., 15 min), opaque rotating SHA-256-hashed refresh tokens in PostgreSQL, server-side RBAC, and per-terminal API credentials (`terminal_credentials` with hashed secret / mTLS or signed credential). Zero external IdP.
  - **Offline Grace & Entitlements:** **7-day (168h) offline grace window** governed by an **Ed25519-signed entitlement snapshot** containing `monotonic_seq` and `issued_at_utc`/`expires_at_utc`, verified against the terminal's DPAPI-protected monotonic high-water timestamp (`high_water_utc`) and `last_entitlement_seq`. Expiry or tamper degrades the terminal to **read-only export mode** without deleting local data.
  - **Cashier PINs:** Cached locally using Argon2id/scrypt (dropping legacy `hmac-sha256:` fallback for new credentials), synced on connect, with **immediate lock** when a cashier revocation arrives on sync (even mid-shift for new operations).

---

## 7. Current Sync Protocol and Conflict Behaviour

| Aspect | Current `woopos` Behaviour | Target Esisama Protocol (`_docs/sync-protocol-spec.md`) |
|---|---|---|
| Transport & Auth | REST `/wp-json/woopos/v1/*`, `X-WooPOS-Terminal`, `X-WooPOS-Timestamp`, `X-WooPOS-Signature` | REST `/api/v1/...` with `Authorization: Bearer <jwt>` + `X-Esisama-Terminal-Id` / `X-Esisama-Terminal-Secret` (or signed device token), OpenAPI documented |
| Bootstrap & Catalogue Sync | `GET /bootstrap?page=N`, `GET /products/changes?cursor=...&page=N` (timestamp cursor) | `POST /api/v1/terminals/register`, `GET /api/v1/sync/bootstrap`, `GET /api/v1/sync/changes?cursor=<opaque>` (keyset/monotonic cursor `(updated_at, id)` or `sync_seq`) |
| Order / Sale Push | `POST /orders` keyed by `saleId` (UUIDv4); fallback `GET /orders/by-sale/{saleId}` on timeout | `POST /api/v1/sync/push` batch or `POST /api/v1/sales` with `Idempotency-Key` header + UUIDv7 `sale_id` |
| Conflict Detection | WooCommerce returns `conflicts: [{ type: 'OVERSELL' | 'TOTAL_MISMATCH' }]`; stored only in response/log | Explicit per-domain conflict policies (`sales` append-only + total variance audit; `stock` ledger reconciliation alert; `catalogue` versioned LWW by server authority) persisted in `sync_conflicts` |
| Quarantine | Sets `outbox_events.status = 'FAILED'` after 8 attempts; no dedicated quarantine table | `QUARANTINED` state + `sync_quarantine` record preserving attempt history; manual operator retry resets to `PENDING` |

---

## 8. Functionality Retained Unchanged (or Minimal Wrapper Updates)

1. **`@esisama/tax-engine` core math:** Ghana Act 1151 formula (15% VAT, 2.5% NHIL, 2.5% GETFund) and inclusive sum-invariant preservation. Updated to explicit pesewa half-up rounding, effective-dated config, and Vitest + shared JSON vectors.
2. **ESC/POS Printing & Hardware (`escpos-receipt.ts`, `windows-spooler.ts`, `barcode-scanner.ts`):** 58mm/80mm formatting, native + raster QR fallback, pin2/pin5 cash drawer kick, raw Windows spooler transport, keyboard-wedge/COM/HID scanner logic.
3. **DPAPI & Encrypted Backup (`dpapi.ts`, `sqlite-backup.ts`, `uninstall-backup.ts`):** `VACUUM INTO` + AES-256-GCM encrypted snapshots, DPAPI / `safeStorage` protection, pre-uninstall backup dialog.
4. **Sale SHA-256 Hash Chain (`hash-chain.ts`):** `GENESIS_HASH` -> `prev_hash` -> `row_hash` tamper detection on `local_sales` (extended to include `tenant_id`/`branch_id`/`terminal_id` or preserved as per-terminal chain).
5. **Monotonic Clock Guard (`monotonic-clock.ts`):** DPAPI-encrypted high-water mark timestamp guard.
6. **Electron Security Posture (`main.ts`, `preload.ts`, `ui-server.ts`):** `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, origin lock, loopback-only UI server with CSRF token and idle session timeout.

---

## 9. Target ERD and Migration Plan

Full physical PostgreSQL 16 + SQLite schemas, RLS policies, and data dictionary are defined in [`_docs/architecture-erd-and-data-dictionary.md`](architecture-erd-and-data-dictionary.md).

### Staged Migration Plan
1. **Stage 1 (Phase 1 — Complete in this baseline):** Bootstrap clean `esisamapos` repository; extract `@esisama/shared-types`, `@esisama/contracts`, `@esisama/tax-engine`; establish `packages/test-vectors/tax-pricing-vectors.json`; finalize ADRs, ERD, and `/api/v1` sync spec.
2. **Stage 2 (Phase 2 — Backend Foundation):** Implement `apps/api` FastAPI modular monolith (`identity`, `tenancy`, `access`, `branches`, `subscriptions`, `audit`), Alembic migrations, PostgreSQL RLS session middleware, Ed25519 entitlement signer, and Pytest tax-vector parity suite.
3. **Stage 3 (Phase 3 — Retail Core):** Implement `catalogue`, `inventory`, `sales`, `payments`, `cash_management`, `fiscalisation` in `apps/api`; refactor `apps/desktop/local-db` schema to UUIDv7 + `stock_movements` + negative-stock allowance + `MoMo` states; build `apps/web` Vue 3 admin portal.
4. **Stage 4 (Phase 4 — Sync & MoMo):** Implement `/api/v1/sync/*` endpoints, `PaymentProvider` + signed-webhook simulator + Hubtel/Paystack skeletons, desktop `OutboxWorker` quarantine/retry, and power-loss/reconnect test suites.
5. **Stage 5 (Legacy Data Cutover, if migrating an existing `woopos` pilot terminal):** Provide an explicit one-time migration CLI (`scripts/migrate-woopos-sqlite.mjs`) that reads legacy `woopos-local.sqlite`, maps `wc_product_id`/`variation_id` to provisioned Esisama UUIDv7 IDs via `external_product_mappings`, backfills `tenant_id`/`branch_id`/`terminal_id`, preserves historical `local_sales` hash chains read-only, and archives a pre-migration encrypted backup.

---

## 10. Implementation Backlog Ordered by Dependency and Risk

| Order | Workstream | Priority / Risk | Owner | Dependencies |
|---|---|---|---|---|
| 1 | Phase 1 Gate: ADRs 001–008, ERD, Sync Spec, `@esisama/*` packages & 25+ tax vectors (Vitest) | Critical / Architectural | `architect` + `sec-auditor` | Standards v1.2 |
| 2 | `apps/api` scaffold: Docker Compose runtime, PostgreSQL 16 + RLS middleware, Alembic, Pytest tax-vector parity | Critical / High Risk (Tenant Isolation) | `backend-eng` | Item 1 |
| 3 | `identity`, `tenancy`, `access`, `branches` modules (Argon2id, JWT, rotating refresh tokens, terminal registration) | Critical / High Risk (Auth/Security) | `backend-eng` | Item 2 |
| 4 | `subscriptions` & Ed25519 signed entitlement snapshot service (7-day grace + monotonic seq) | High / Medium Risk | `backend-eng` | Item 3 |
| 5 | `catalogue` & `inventory` (`stock_movements` ledger + derived `stock_balances` + oversell alerts) | High / High Risk (Financial Integrity) | `backend-eng` | Item 3 |
| 6 | `sales`, `payments` (`PaymentProvider` + MoMo simulator + Hubtel/Paystack skeletons + webhook idempotency), `fiscalisation` (GRA E-VAT mock/sandbox) | Critical / High Risk (Financial/Regulatory) | `backend-eng` | Item 5 |
| 7 | `synchronisation` (`/api/v1/sync/*`, idempotency keys, quarantine, conflict persistence) | Critical / High Risk (Offline Durability) | `backend-eng` | Items 5, 6 |
| 8 | `apps/desktop` evolution: UUIDv7 IDs, new SQLite schema, `/api/v1` sync client, Ed25519 entitlement + 7-day grace, negative stock warning, MoMo gate + supervisor override | Critical / High Risk (Field Reliability) | `desktop-eng` | Items 4, 6, 7 |
| 9 | `apps/web` Vue 3 + Tailwind admin portal (Auth, Catalogue, Inventory/Oversell Alerts, Sales/MoMo Reconciliation, Shifts, Branches/Terminals, Subscriptions) | High / Medium Risk | `web-eng` | Items 3–7 |
| 10 | End-to-end, power-loss recovery, cross-tenant penetration, and pilot runbook verification | Critical / Release Gate | `qa-eng` + `sec-auditor` | Items 2–9 |
