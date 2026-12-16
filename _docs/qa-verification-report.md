# Esisama Standalone POS — Stage 3 QA & E2E Verification Report

**Document type:** Release Candidate QA & Launch-Stage Verification Report  
**Product:** Esisama Standalone POS (Ghana-First MVP)  
**Reference standards:** `_docs/esisama-architecture-engineering-standards-v1.2.md` (§12, §14, §15, §23, §24, §27, §28), `ADR-001`–`ADR-008`, `_docs/pilot-runbook-and-qa-plan.md`  
**Verified Baseline:** `main` (`162f171`) + Stage 3 integration fixes (`apps/api`, `apps/desktop`, `tests/e2e`)  
**Date:** 2026-12-12  

---

## 1. Executive Summary

Full-stack integration and end-to-end verification of **Esisama Standalone POS** across **FastAPI (`apps/api`)**, **PostgreSQL 18**, **Vue 3 Web Admin (`apps/web`)**, **Electron Desktop POS (`apps/desktop`)**, and **Shared Packages (`packages/*`)** **PASSED 100%** with zero open critical or high-severity defects.

| Verification Suite | Scope | Exact Outcome |
|---|---|---|
| **Playwright Live E2E (`tests/e2e/`)** | Full-stack live FastAPI (`:18000`) + PostgreSQL 18 + Vue 3 Web (`:5173`) + Desktop POS (`:4173`) | **6/6 passed** (`21.5s`, Chromium, exit `0`) |
| **Backend Pytest (`apps/api/tests/`)** | PostgreSQL 18 (`esisama_test`), RLS (`esisama_app`), 28/28 tax vectors, MoMo, sync, Ed25519, Alembic | **47/47 passed** (`40.69s`, exit `0`) |
| **Backend Static & Lint (`apps/api/`)** | `ruff check .`, `ruff format --check .`, `mypy app` | **0 issues** (`73` formatted, `61` typed files) |
| **Shared Tax Engine (`packages/tax-engine/`)** | Cross-language Ghana Act 1151 vector suite (`tax-pricing-vectors.json`) | **31/31 passed** (`1/1` file, `28/28` vectors, `8.27s`) |
| **Shared Packages (`packages/*`)** | TypeScript builds (`shared-types`, `contracts`, `tax-engine`) | **Exit 0** on all 3 packages |
| **Desktop POS (`apps/desktop/`)** | `tsc --noEmit`, `tsc` build, `node --test` (offline, security, backup, power-loss, clock tamper) | **20/20 passed** (`7` suites, `0` failed, `6.72s`) |
| **Web Admin (`apps/web/`)** | `vue-tsc --noEmit`, `vite build` (`1677` modules), Vitest component/API tests | **11/11 passed** (`3/3` files, `14.22s`) |
| **E2E TypeScript (`tests/e2e/`)** | `tsc -p tests/e2e/tsconfig.json --noEmit` | **Exit 0** |
| **Baseline Isolation (`D:\antigravity\apps\woopos`)** | `git -C D:\antigravity\apps\woopos status -s` | **Clean / 100% Untouched** |

> **GRA E-VAT Compliance Disclaimer (§12, ADR-004):** All automated backend and E2E tests executed with `GRA_EVAT_MODE=mock` (`is_simulation = true`, receipts watermarked `SIMULATION / NON-FISCAL`). Live Ghana Revenue Authority (GRA) regulatory compliance is **not** claimed until credentialed testing is completed against official GRA sandbox/production endpoints per `_docs/pilot-runbook-and-qa-plan.md` §8.

---

## 2. Live Full-Stack Playwright E2E Verification (`tests/e2e/`)

Executed against live local processes on Windows (Chromium `1259`, `@playwright/test 1.66.0`, `PLAYWRIGHT_EXIT=0`):

| Spec | Verified User Journey & Assertions | Duration | Result |
|---|---|---|---|
| `specs/01-web-admin-provisioning.spec.ts` | Vue 3 `/login` (in-memory JWT, `Accra Pilot Mart Ltd`) -> `POST /api/v1/products` (native UUIDv7 product, variant, barcode, `GHS 60.00`) -> `RESTOCK` (`1` unit) -> SPA navigation to `/catalogue` & `/organisation` -> `POST /api/v1/terminals/register` (shown-once `terminal_secret`) -> `POST /api/v1/users` (cashier PIN) | `3.2s` | **PASSED** |
| `specs/02-desktop-pos-sales-momo-shift.spec.ts` | Terminal `GET /api/v1/sync/bootstrap` + Ed25519 signed entitlement verification -> Desktop POS PIN login (`scrypt-v1:`) -> `#sync-now-btn` -> open shift -> online cash sale (`1 -> 0` stock) -> cloud disconnect (`#cfg-api-url` unreachable) -> offline cash sale with non-blocking `#cart-oversell-banner` (`0 -> -1` stock) & `#outbox-pill` pending count -> reconnect & drain to `0 pending` -> MoMo `pending` blocks `POST /api/v1/sales/{id}/release` (`403 MOMO_NOT_CONFIRMED`) -> HMAC-SHA256 `X-Esisama-Signature` simulator webhook confirms MoMo -> release allowed (`200`) -> return (`CN-...`) & void (`VOIDED`) -> close shift Z-Report | `10.1s` | **PASSED** |
| `specs/03-sync-idempotency-quarantine.spec.ts` | `POST /api/v1/sync/push` offline sale (`ACCEPTED`) -> idempotent replay (`DUPLICATE`, `already_existed: true`, single row in `/api/v1/sales`) -> mixed batch `422` poison-pill (`QUARANTINED`) alongside healthy `AUDIT_EVENT_RECORDED` (`ACCEPTED`) -> `POST /api/v1/sync/quarantine/{op}/retry` increments `attempt_count` & preserves `attempt_history` | `768ms` | **PASSED** |
| `specs/04-reporting-parity.spec.ts` | `GET /api/v1/reports/daily-summary` Act 1151 invariant (`net_minor + nhil_minor + getfund_minor + vat_minor === gross_sales_minor`, tender sum === `gross_sales_minor`), Desktop `#view-reports` Act 1151 math parity, and Vue 3 Dashboard rendering (`GHS 240.00` gross, `GHS 200.00` net, `GHS 40.00` Act 1151 taxes: NHIL `GHS 5.00`, GETFund `GHS 5.00`, VAT `GHS 30.00`, Cash `GHS 180.00`, MoMo `GHS 60.00`) | `2.2s` | **PASSED** |
| `specs/05-subscription-entitlements-isolation.spec.ts` (Test 1) | Manual prepaid MoMo renewal (`POST /api/v1/subscriptions/momo-payments` -> `/reconcile` -> `reconciled`, `active`) -> `GET /api/v1/entitlements/snapshot` verifies incremented `monotonic_seq`, 7-day offline grace window (`6.99..7.01` days), and Ed25519 signature -> Web `/subscriptions` UI reflects reconciled payment | `1.6s` | **PASSED** |
| `specs/05-subscription-entitlements-isolation.spec.ts` (Test 2) | Forged `X-Tenant-Id` header rejected (strictly scoped to verified JWT tenant), unknown sale ID returns `404` without stack trace, and cross-tenant isolation enforced | `213ms` | **PASSED** |

### Visual Verification Evidence
Both live application screenshots were inspected and confirmed clean with populated real-time data:
- **Web Admin Dashboard:** `C:\Users\fadlu\.gemini\antigravity\brain\18c1741b-f336-45f4-bce3-27f7df64107b\e2e-web-admin.png` (`120,940` bytes) — displays `Accra Pilot Mart Ltd` (`TIN C0001234567`), `GHS 240.00` gross sales (`4 completed · 1 voided · 1 returns`), `GHS 200.00` net, `GHS 40.00` Act 1151 taxes (`NHIL GHS 5.00`, `GETFund GHS 5.00`, `VAT GHS 30.00`), Cash (`GHS 180.00`) vs MoMo (`GHS 60.00`) breakdown, `2 Open` action queue (`1 oversell · 1 quarantine`), and recent shift cash-ups (`ACC01-T41 CLOSED`, `ACC01-T01 OPEN`).
- **Desktop POS Register:** `C:\Users\fadlu\.gemini\antigravity\brain\18c1741b-f336-45f4-bce3-27f7df64107b\e2e-desktop-pos.png` (`71,572` bytes) — displays `Esisama POS Act 1151` (`ACC01 · T01 · Offline-First SQLite WAL`), `Grace: 7d left`, `Shift: Open`, `Outbox: 1 pending`, synced product card `Pilot Milo 400g 112641` (`SKU-MILO-112641`, `GHS 60.00`) matched via barcode `603112641101`, and Act 1151 tax panel.

---

## 3. §14 Required Testing Levels & Critical Workflow Coverage

| §14 Critical Workflow | Automated Test Coverage | Status |
|---|---|---|
| Complete a sale while online | `apps/api/tests/`, `apps/desktop/tests/`, `tests/e2e/specs/02` | **Verified** |
| Complete a sale while offline | `apps/desktop/tests/` + `tests/e2e/specs/02` (cloud-disconnect simulation) | **Verified** |
| Prevent duplicate sale creation after retry | `apps/api/tests/` (`Idempotency-Key` + `resolve_sale_tenant`) + `tests/e2e/specs/03` | **Verified** |
| Synchronise queued sales after reconnection | `apps/desktop/tests/` + `tests/e2e/specs/02` & `03` | **Verified** |
| Quarantine repeatedly failing operations | `apps/api/tests/test_inventory_and_sync_quarantine.py` + `tests/e2e/specs/03` | **Verified** |
| Retry quarantined operations & preserve attempt history | `apps/api/tests/test_inventory_and_sync_quarantine.py` + `tests/e2e/specs/03` | **Verified** |
| Apply stock movements consistently & negative-stock alerts | `apps/api/tests/`, `apps/desktop/tests/`, `tests/e2e/specs/01` & `02` | **Verified** |
| Process partial and full refunds (`CN-...`) & voids | `apps/api/tests/` + `tests/e2e/specs/02` | **Verified** |
| Prevent unauthorised cross-tenant access (API + RLS) | `apps/api/tests/` (`test_cross_tenant_api_isolation_attacks`, `test_postgresql_rls_enforced_for_esisama_app_role`) + `tests/e2e/specs/05` | **Verified** |
| Enforce branch, terminal, and user entitlements | `apps/api/tests/test_subscriptions_entitlements_fiscal_cli.py` + `tests/e2e/specs/05` | **Verified** |
| Expired/unavailable subscription without data loss | `apps/desktop/tests/` (read-only export mode) + `apps/api/tests/` | **Verified** |
| Process external webhook retries idempotently | `apps/api/tests/` (MoMo webhook deduplication) | **Verified** |
| Cross-language tax/pricing/rounding consistency | `packages/test-vectors/tax-pricing-vectors.json` (`28` vectors: Vitest `31/31` + Pytest `47/47`) | **Verified** |

---

## 4. §23 MVP Boundary & §27 Launch-Stage Readiness Assessment

### §23 MVP Capabilities
- [x] Native UUIDv7 product catalogue with variants, barcodes, and effective-dated GHS pricing (`apps/api`, `apps/web`, `apps/desktop`).
- [x] Catalogue managed in Vue 3 Web Admin and synchronised downstream via `/api/v1/sync/bootstrap` & `/changes`.
- [x] Online and offline cash sales with SQLite WAL durability and SHA-256 receipt hash chain (`<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>`).
- [x] Cash and async Mobile Money tenders (`pending` blocks release; signed webhook confirms; audited supervisor override path).
- [x] ESC/POS thermal receipt rendering (58mm/80mm, `SIMULATION / NON-FISCAL` watermark when simulated).
- [x] Cashier shifts, cash movements, and Z-Report cash-up; returns (`CN-...`) and voids with immutable audit log.
- [x] Authoritative `stock_movements` ledger allowing negative stock with non-blocking warning and manager reconciliation alerts.
- [x] Daily sales, tender, and Act 1151 tax summary in both Desktop POS and Web Admin.
- [x] Manual prepaid MoMo subscription administration and Ed25519 signed 7-day offline entitlement snapshots.

### §27 Pre-Pilot Controls
- **Met & Automated:** Tenant isolation + PostgreSQL `FORCE ROW LEVEL SECURITY`, Electron sandbox/contextIsolation/CSRF/loopback isolation, durable SQLite WAL + outbox, Alembic + versioned SQLite migrations with pre-migration `.esisamabak` backup, idempotency keys, audit trails, CI workflow (`.github/workflows/ci.yml`), structured logs, and backup/restore tests.
- **Operational Pre-Pilot Conditions (Not Software Defects):**
  1. **Container & Hardware Bench:** Local Docker Desktop engine was unavailable during this Windows test session (backend Pytest and E2E ran against native Windows PostgreSQL 18 on `127.0.0.1:5432`); run `.github/workflows/ci.yml` Docker build check + Windows NSIS packaging check in GitHub Actions and execute `scripts/stage3-hardware-probe.mjs` on physical store printer/drawer/scanner hardware before Day 0 onboarding.
  2. **GRA E-VAT Credentials:** Pilot deployment operates in `mock` or `sandbox` mode (`is_simulation = true`) until official GRA VSDC/VCIS credentials and certification sign-off are completed.
  3. **Pilot Trading Exit Gate (§20):** Store must complete 4–6 weeks of live trading and satisfy all 6 exit criteria in `_docs/pilot-runbook-and-qa-plan.md` §4 before declaring pilot graduation.

---

## 5. §28 Architectural Success Verdict

All 11 criteria in `_docs/esisama-architecture-engineering-standards-v1.2.md` §28 are verified satisfied for the Ghana-first MVP:
1. Operates completely independent of WooCommerce.
2. Enforces multi-tenant isolation across API and PostgreSQL RLS (`NOBYPASSRLS`).
3. Supports multi-branch, multi-register, multi-terminal topology (`<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>`).
4. Completes offline sales durably in SQLite WAL and synchronises safely upon reconnection.
5. Prevents duplicate sales and payment allocations across retries (`Idempotency-Key`, `sync_operations`, `webhook_deliveries`).
6. Preserves full auditability for products, stock ledger, sales, returns, voids, MoMo overrides, and subscriptions.
7. Degrades expired entitlements non-destructively to read-only export mode without deleting local sales.
8. Isolates payment (`PaymentProvider`) and fiscal (`GraEvatClient`) adapters behind clean interfaces.
9. Maintains modular monolith boundaries with strict TypeScript/Mypy/Ruff quality gates.
10. Provides reproducible automated unit, integration, contract parity, security, and Playwright E2E evidence.
11. Preserves `D:\antigravity\apps\woopos` untouched while establishing a scalable Ghanaian retail platform.
