# Esisama Standalone POS — Pilot Runbook & QA Plan

**Document type:** Operational Runbook, Pilot Exit Governance & Quality Assurance Plan  
**Product:** Esisama Standalone POS (Ghana-First MVP)  
**Reference standards:** `_docs/esisama-architecture-engineering-standards-v1.2.md` (§12, §14, §15, §20, §23–§28), `ADR-001`–`ADR-008`, `_docs/sync-protocol-spec.md`  
**Owner:** QA & Operations Readiness  
**Date:** 2026-12-11  

---

## 1. Purpose & Launch-Stage Scope

This document defines the end-to-end QA verification plan, pilot store onboarding procedure, 4–6 week live-trading exit criteria, and field operations runbooks for **Esisama Standalone POS** prior to commercial rollout in Ghana.

### MVP Pilot Boundary (§23 & §27)
- **Topology:** 1 tenant, 1 branch (`<BRANCH>`), 1–2 Windows desktop terminals (`<TERM>`).
- **Mandatory Pre-Pilot Controls (§27):**
  - Multi-tenant isolation enforced via server-verified JWT/terminal credentials and PostgreSQL Row-Level Security (RLS).
  - Electron `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, narrow validated preload IPC, loopback UI server with CSRF/SameSite cookies.
  - Durable SQLite WAL (`PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL`) with atomic outbox persistence.
  - Tested Alembic (cloud PostgreSQL) and versioned SQLite (desktop) migrations with pre-migration backups.
  - Idempotency (`Idempotency-Key` + `operation_id`) across sales, sync push, MoMo payments, and webhooks.
  - Immutable audit history for auth, voids, returns, MoMo supervisor overrides, stock adjustments, and subscription changes.
  - Passing CI quality gates (`.github/workflows/ci.yml`), including 100% cross-language tax vector parity.

---

## 2. QA Test Matrix & CI Quality Gates (§14 & §24)

Every release candidate must pass all 8 testing levels defined in §14 before pilot deployment:

| Level | Scope & Verification Target | Tooling / Runner | Gate Location |
|---|---|---|---|
| **1. Unit Tests** | Act 1151 tax/rounding engine, UUIDv7 generators, receipt sequence & hash chain, MoMo state transitions, Ed25519 signing/verification | Vitest (`@esisama/tax-engine`, `apps/web`), `node --test` (`apps/desktop`), Pytest (`apps/api`) | CI (`js-ts-quality-and-builds`, `python-api-quality-migrations-and-tests`) |
| **2. Integration Tests** | FastAPI + PostgreSQL 16 transactions, RLS isolation, outbox ingestion, MoMo simulator webhooks, stock ledger projections | Pytest against PostgreSQL 16 | CI (`python-api-quality-migrations-and-tests`) |
| **3. Contract & Parity Tests** | OpenAPI `/api/v1` envelope conformance; 100% pass across all >= 25 vectors in `packages/test-vectors/tax-pricing-vectors.json` | Vitest + Pytest (cross-language parity) | CI (both TS and Python jobs) |
| **4. End-to-End (E2E) Tests** | Full user workflows across Web Admin, FastAPI + PostgreSQL, and Desktop POS | Playwright TypeScript suite (`tests/e2e/`) | CI (`e2e-playwright-verification`) & Stage 3 Gate |
| **5. Offline & Sync Tests** | Offline checkout, negative-stock warning, reconnect drain, idempotent replay, `422` quarantine + manual retry preserving `attempt_history`, 7-day entitlement grace & clock tamper guard | `node --test` + Playwright E2E | CI + QA Verification Report |
| **6. Security & Isolation Tests** | Cross-tenant reads/writes/updates/deletes/ID guessing (`403`/`404`), forged `tenant_id` rejection, Electron sandbox/CSP/CSRF checks, `pip-audit`, `bandit`, `pnpm audit` | Pytest + `node --test` + Playwright + Security Scanners | CI + Security Gate |
| **7. Migration Tests** | `alembic upgrade head` -> `downgrade base` -> `upgrade head`; SQLite pre-migration backup & rollback on simulated migration failure | Alembic (CI) + `node --test` (`apps/desktop`) | CI |
| **8. Desktop & Hardware Tests** | Windows NSIS packaging (`electron-builder`), ESC/POS 58mm/80mm printing, cash drawer kick, USB/Bluetooth keyboard-wedge scanner, power-loss simulation | `desktop-windows-package-check` + `scripts/stage3-hardware-probe.mjs` + Field checklist | CI + Pre-Pilot Hardware Bench |

---

## 3. Pilot Onboarding Runbook

### 3.1 Pre-Deployment Readiness (Day -3 to Day -1)
1. **Sign Pilot Agreement:** Record exact pilot start date, target 4–6 week review window, support contact channels, and agreed support-incident threshold (§20).
2. **Provision Cloud Tenant (`apps/web` or `python -m app.cli`):**
   - Create `Tenant` with business legal name, Ghana TIN (if registered), currency `GHS`, and Act 1151 tax configuration (`GH_ACT_1151_2026`: 15% VAT, 2.5% NHIL, 2.5% GETFund, `prices_include_tax` per merchant policy).
   - Create primary `Branch` (immutable 2–8 char uppercase code, e.g., `ACC01`), `Register` (e.g., `REG01`), and physical `Terminal`s (`T01`, `T02`).
   - Record manual prepaid MoMo subscription payment and activate subscription period so signed Ed25519 entitlement snapshots issue with `subscription_status = active`.
3. **Seed Catalogue & Staff:**
   - Import or create native Esisama products, variants, SKUs, barcodes, effective-dated prices (`GHS`), and initial stock counts via `RESTOCK` movements.
   - Create manager, supervisor, and cashier accounts; assign each cashier a 4–6 digit PIN.
4. **Desktop Installation & Hardware Bench Check (Windows 10/11):**
   - Install signed Esisama Desktop POS release (`pilot` channel).
   - Connect and verify ESC/POS thermal printer (58mm or 80mm paper), cash drawer RJ-11 kick via printer, and USB/Bluetooth keyboard-wedge barcode scanner (`scripts/stage3-hardware-probe.mjs`).
   - Verify printer test receipt prints `SIMULATION / NON-FISCAL` watermark if `GRA_EVAT_MODE` is `mock` or `sandbox`.

### 3.2 Terminal Bootstrap & Go-Live Verification (Day 0)
1. **Terminal Registration:** Enter `terminal_id` and one-time `terminal_secret` (stored via Windows DPAPI / `safeStorage`, never in renderer or plaintext logs).
2. **Initial Sync Bootstrap:** Execute `GET /api/v1/sync/bootstrap` and confirm:
   - Catalogue, barcodes, prices, stock balances, and active tax configuration populate local SQLite.
   - Cached cashiers download with salted Argon2id/scrypt offline PIN verifiers.
   - Ed25519-signed `EntitlementSnapshot` validates (`grace_expires_at_utc = server_time_utc + 7 days`) and DPAPI high-water timestamp initializes.
3. **Pre-Trading Baseline Capture:**
   - Record initial `stock_balances` snapshot, opening cash float, and configure periodic daily encrypted `.esisamabak` backup to a secondary drive / cloud-synced folder.
   - Complete 1 test Cash sale (`<BRANCH>-<TERM>-<YYYYMMDD>-0001`) and 1 test MoMo sale (or void the test transactions with documented audit reason) before handing the till to the pilot cashier.

---

## 4. Pilot Duration & Exit Criteria (4–6 Weeks Live Trading — §20)

Run each retailer pilot for **4–6 weeks of live trading**. A pilot **must not** be declared successful solely on application uptime; **financial integrity and recoverability** are the primary gates.

### 4.1 Mandatory Exit Evidence Checklist

| Criterion | Required Threshold / Evidence | Verification Method | Status |
|---|---|---|---|
| **1. Sales Integrity** | **0 lost sales** and **0 duplicate sales or tenders** attributable to Esisama across all online and offline trading days. | Compare SQLite `local_sales` (`terminal_seq` gap-free & valid hash chain) against PostgreSQL `sales` and `sync_operations`. | [ ] |
| **2. Payment Integrity** | **100% of Mobile Money tenders** are `confirmed` with matching provider reference OR have a documented, investigated reconciliation record (`NEEDS_RECONCILIATION` / `RECONCILED` / `WRITE_OFF`). Pending, timed-out, and reversed states handled accurately. | Audit `payments`, `payment_events`, `payment_reconciliations`, and `webhook_deliveries` vs aggregator settlement statements. | [ ] |
| **3. Reporting Consistency** | Daily Sales, Tender (Cash vs MoMo), and Act 1151 Tax (`net`, `nhil`, `getfund`, `vat`, `total`) summaries reconcile to **0.00 GHS (0 pesewa)** unexplained variance between Terminal Z-reports and Cloud Web Dashboard. | Run daily parity check and inspect `sync_conflicts` (`TOTAL_MISMATCH` count = 0 unresolved). | [ ] |
| **4. Power-Loss & Recovery** | Successful completion of a documented **power-interruption recovery drill** on a pilot terminal, proving preservation of locally committed sales and safe sync resumption without duplicate records. | Execute Section 5 drill and archive `PRAGMA integrity_check` + sync reconciliation log. | [ ] |
| **5. Operational Support** | Support tickets and field incidents remain within the **pre-agreed volume threshold** established with the retailer before onboarding. | Review support ticket log and `sync_quarantine` resolution times. | [ ] |
| **6. Defect Status** | **0 open Critical (P0/Sev-1) defects** at pilot exit. Any open High (P1/Sev-2) defects have a documented resolution or mitigation formally accepted by the Product Owner. | Triage defect tracker & sign-off meeting. | [ ] |

### 4.2 Pilot Sign-Off Record
- **Pilot Retailer / Tenant:** `________________________` | **Branch / Terminals:** `________________`
- **Trading Window:** `YYYY-MM-DD` to `YYYY-MM-DD` (`__` weeks)
- **Baseline & Exit Summary Attached:** [ ] Daily reconciliation sheet [ ] Power-loss drill log [ ] Backup restore drill log [ ] Retailer feedback summary
- **Approvals:** QA Lead `______________` | Operations `______________` | Product Owner `______________`

---

## 5. Power-Loss Recovery Procedure (§25, ADR-001, ADR-008)

Power outages during checkout, printing, or outbox transmission are expected operating conditions in Ghanaian retail. SQLite runs with `PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL;`.

### 5.1 Immediate Restart Sequence (Cashier / Store Supervisor)
1. **Restore Power & Launch Esisama Desktop POS:**
   - On startup, SQLite automatically replays any committed frames from the `-wal` file and rolls back any uncommitted half-written transaction.
   - Desktop runtime validates `PRAGMA integrity_check(1)` before opening the POS UI.
2. **Verify Shift State:**
   - If a shift was open before power loss, the login screen notifies the cashier of a **Recoverable Open Shift** (`local_shifts.closed_at IS NULL`).
   - Re-authenticate with the owning cashier PIN (or Supervisor PIN for handover) to resume the shift—never silently close or abandon an active shift.
   - If a rare `SHIFT_INTEGRITY_INCIDENT` alert appears (multiple open shifts detected), escalate immediately to Support before ringing new sales.
3. **Check Last Committed Sale & Reprint Receipt:**
   - Open **Recent Sales / Receipt History** to verify whether the customer's in-progress checkout committed before power dropped.
   - Look up the highest `terminal_seq` / `<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>`:
     - **If present:** The sale and its `outbox_events` row committed atomically. Power on the ESC/POS printer, wait for USB/network reconnection, and click **Reprint Receipt** (marked `REPRINT`). Do **not** ring the sale a second time.
     - **If absent:** The transaction did not commit before power loss. Re-scan items cleanly and ring the sale once.
4. **Verify Sync & Outbox Drain:**
   - Once internet connectivity returns, check the **Sync Status Indicator** in the top bar.
   - Any `outbox_events` row left in `PROCESSING` (expired `locked_until_utc`) automatically recovers to `PENDING` and drains idempotently using its original `operation_id` and `idempotency_key`.
   - If any item enters `QUARANTINED`, open the **Quarantine Inspector**, inspect `last_error` / `outbox_attempts`, resolve the underlying issue (e.g., clock sync or catalog refresh), and click **Retry** (never delete local SQLite rows).

### 5.2 Support Recovery if `PRAGMA integrity_check` Fails
1. **Do NOT overwrite or delete** the corrupted `.sqlite` / `.sqlite-wal` / `.sqlite-shm` files—copy the entire `<userData>` database folder to an archival forensic folder first.
2. Check `<userData>/pre-migration-backups/` or the periodic `.esisamabak` backup directory for the latest valid encrypted snapshot.
3. Follow **Section 6.2 (Restore Procedure)** to stage `.pending-restore` and restart Esisama Desktop.
4. **If the Terminal Hardware is Permanently Destroyed (Unrecoverable Disk):**
   - **Never** reuse the old `<TERM>` code (`T01`) on a replacement PC if unsynced receipts may exist on paper, as sequence numbers would collide.
   - Revoke `T01` in Web Admin (`terminals.status = 'revoked'`), register a new terminal code (`T02`), bootstrap catalogue/entitlements, and reconcile any paper receipts manually against cloud records.

---

## 6. Backup & Restore Procedure (`.esisamabak` & Cloud PostgreSQL)

### 6.1 Desktop Encrypted Backup (`.esisamabak`)
Esisama creates consistent online snapshots via SQLite `VACUUM INTO` (so no active WAL locks or unencrypted temp files remain on disk) encrypted with **AES-256-GCM** using a `scrypt`-derived key (`16`-byte salt, `12`-byte IV, `16`-byte auth tag; magic header `ESISAMABAK1` with legacy read compatibility for `WOOPOSBAK1` `.wooposbak` files).

1. **Automated Pre-Migration & Pre-Uninstall Backups:**
   - Before any SQLite schema migration or application upgrade (blocked whenever a shift is open or `outbox_events` has non-`COMPLETED` items), Desktop automatically writes an encrypted snapshot to `<userData>/pre-migration-backups/`.
2. **Scheduled Periodic Backups:**
   - Configure Settings → **Backup & Recovery**: Frequency = `daily`, Retain Count >= `7`, Target Directory = secondary USB/local partition or synced backup folder, Passphrase >= `8` characters (stored in store manager's password vault, never on a sticky note on the monitor).
3. **Manual On-Demand Backup / Verification CLI:**
   ```powershell
   # Create a local SQLite snapshot and verify integrity via Node CLI
   node scripts/backup-restore.mjs backup --db <path-to-sqlite> --dir backups
   node scripts/backup-restore.mjs verify --file backups/<snapshot-file>.sqlite
   ```
   Confirm output reports `Integrity: ok` along with expected `Sales` and `Pending Outbox` counts.

### 6.2 Desktop Restore Procedure (`.pending-restore` Atomic Swap)
1. Close any open Esisama Desktop POS processes cleanly.
2. Select **Settings → Restore Backup** (or stage the decrypted/verified SQLite file via the Desktop restore workflow):
   - Provide the `.esisamabak` (or legacy `.wooposbak`) file and backup passphrase.
   - Desktop decrypts to a temporary staging file, runs `PRAGMA integrity_check(1)` and verifies required schema tables (`local_sales`, `outbox_events`, `local_sequences`).
   - Desktop writes the verified file as `<dbPath>.pending-restore` and triggers an atomic swap on clean restart so a half-copied file can never corrupt the live database.
3. Upon restart:
   - Verify **Recent Sales**, **Stock Balances**, and **Pending Outbox** count match the expected snapshot point.
   - Run **Sync Now** to pull downstream catalogue updates and push any queued `PENDING` outbox sales idempotently.

### 6.3 Cloud PostgreSQL Backup & Restore Verification
- **Automated Daily Backup:** Run `pg_dump --format=custom --no-owner --no-acl` against the `esisama` database and encrypt/ship to off-host object storage with >= 30-day retention.
- **Monthly Restore Drill:** Restore the latest dump into an isolated staging PostgreSQL 16 instance, run `alembic current`, verify RLS policies (`pg_policies`), and run row-count/sum checks (`SUM(total_amount)` on `sales`) against production totals.

---

## 7. Mobile Money (MoMo) Reconciliation Runbook (ADR-006)

### 7.1 Tender States & Rules
- **States:** `pending` → `confirmed` | `failed` | `timed_out`; `timed_out` → `confirmed` | `failed`; `confirmed` → `reversed`.
- **Default Release Gate:** Goods **must not** be released while a MoMo tender is `pending` or `timed_out`.
- **Timeout Handling:** A USSD/aggregator timeout (`timed_out`) is **not** proof of payment failure. Cashiers must click **Check Status / Poll** (`GET /api/v1/payments/{id}/status`) before retrying a charge so customers are not double-charged.
- **Offline Terminal Rule:** Live MoMo initiation and confirmation are **unavailable offline**. Desktop displays an explicit warning banner instructing cashiers to take Cash or obtain a Supervisor Override if verified off-device proof exists.

### 7.2 Audited Supervisor Override (`OVERRIDE_RELEASE_BEFORE_MOMO_CONFIRM`)
Use only when a customer presents verifiable telco SMS/transaction proof while the aggregator webhook is delayed:
1. Supervisor enters Supervisor PIN/credentials and a mandatory non-empty `override_reason` (e.g., `"MTN SMS Ref 884122019 verified by Sup Ama"`).
2. System creates an immutable `audit_events` row and a `payment_reconciliations` item (`status = 'NEEDS_RECONCILIATION'`).

### 7.3 Daily Shift Close & Z-Report MoMo Reconciliation
Before signing off a cashier shift or daily close in `apps/web`:
1. Filter **Payments → MoMo Reconciliation** for the operational date (`UTC`).
2. **Clear `pending` / `timed_out` rows:** Run **Verify Status** against the provider (`Hubtel` / `Paystack` / `Simulator`). Match `provider_ref` to the aggregator merchant portal settlement report.
3. **Clear `NEEDS_RECONCILIATION` (Supervisor Overrides):**
   - If settled on merchant portal → transition to `RECONCILED` with settlement batch reference.
   - If customer payment never settled → escalate to Finance/Store Owner and record `WRITE_OFF` or recovery action with manager notes.
4. **Handle `reversed` Alerts:** Any `confirmed → reversed` webhook raises an urgent reconciliation alert; freeze dispatch if goods are still in-store, verify chargeback/reversal ID with the telco/aggregator, and document outcome.

---

## 8. GRA E-VAT Sandbox & Fiscalisation Checklist (§12, ADR-004, ADR-005)

> **Regulatory Compliance Notice:** Running Esisama in `mock` or `sandbox` mode (`is_simulation = true`) **does not** constitute live Ghana Revenue Authority (GRA) E-VAT fiscal compliance. Live compliance may only be claimed after completing credentialed testing against official GRA VSDC/VCIS specifications and obtaining written certification approval.

### 8.1 Environment & Tax Configuration Checklist
- [ ] **Tax Configuration (`GH_ACT_1151_2026`):** Confirm effective-dated rates (`VAT = 1500 bps / 15%`, `NHIL = 250 bps / 2.5%`, `GETFund = 250 bps / 2.5%`) and `prices_include_tax` setting match the merchant's official GRA registration status (verify current statutory rates with GRA before each pilot).
- [ ] **Cross-Language Parity:** Confirm `packages/test-vectors/tax-pricing-vectors.json` passes 100% in both Vitest and Pytest for the deployed release tag.
- [ ] **Mode Guard (`GRA_EVAT_MODE`):**
  - `mock`: Uses deterministic local simulator (`SDC-SIM-...`). Strictly blocked in `APP_ENV=production`. Receipts **must** carry `SIMULATION / NON-FISCAL`.
  - `sandbox`: Points `GRA_EVAT_BASE_URL` to official GRA test endpoint using sandbox `GRA_EVAT_API_KEY` / security key. `is_simulation = true` remains flagged on test invoices.
  - `production`: Enabled **only** after GRA certification sign-off; fails closed (`UnconfiguredGraEvatClient`) if credentials are absent, queueing `fiscal_submissions` safely without blocking cash sales.

### 8.2 Sandbox Verification Scenarios
Execute and archive evidence for each scenario against the GRA sandbox endpoint before promoting any tenant to live fiscalisation:
1. [ ] **Standard Tax-Inclusive & Tax-Exclusive Invoice:** Verify `submission_ref = GRA-INV-<sale_id>`, itemized NHIL/GETFund/VAT amounts, SDC ID, and verifiable GRA QR payload are persisted to `fiscal_submissions` and printed on the 58mm/80mm receipt.
2. [ ] **Exempt & Zero-Rated Items:** Verify zero tax amounts pass GRA schema validation.
3. [ ] **Credit Note / Partial Return (`CN-<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>`):** Verify `submission_ref = GRA-CN-<return_id>` transmits negated/proportional tax amounts and links to original invoice receipt number.
4. [ ] **Network Timeout / Uncertain Outcome (`UNKNOWN` → `REQUIRES_RECONCILIATION`):** Simulate connection drop after HTTP send; verify `reconcileInvoice` / `reconcileCreditNote` queries `by-ref` idempotently without creating duplicate GRA invoices.
5. [ ] **Offline Sale Queueing & Catch-Up:** Complete 3 sales offline, reconnect terminal/API, and verify queued `GRA_INVOICE` operations drain sequentially and update `local_sales.fiscal_status = 'SIGNED'`.
