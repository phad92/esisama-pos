# Esisama Standalone POS — Customer Onboarding Milestone Specification (Phase 0 Gate)

**Status:** Approved Architecture & Implementation Specification  
**Date:** 16 December 2026  
**Scope:** Hybrid Cloud Onboarding (Self-Service + Assisted Platform Provisioning), 14-Day Trial & Entitlement Consistency, Secure Terminal Pairing, CSV Catalogue Import, and Desktop POS Terminal Activation.

---

## 1. Architectural Principles

1. **Two-Experience Separation:**
   - **Cloud Onboarding (`apps/web` + `apps/api`):** Creates the business tenant, owner account, 14-day `trialing` subscription, initial configuration, branch, register/terminal, staff + PINs, catalogue (manual + CSV), and optional opening stock. Run **once** per business.
   - **Desktop POS Activation (`apps/desktop`):** Exchanges a single-use pairing code (`ESI-XXXX-XXXX`) for a rotated terminal secret stored strictly via OS/Electron encryption (`safeStorage` / DPAPI), downloads assigned branch catalogue + Ed25519 entitlement snapshot, tests local ESC/POS printing (zero sales ledger writes), and verifies offline readiness. Run **once per physical till**.
2. **Fail-Closed Provisioning & RLS:**
   - The restricted application role `esisama_app` runs with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`.
   - Direct `INSERT` and `DELETE` on `tenants` are revoked from `esisama_app`. All tenant creation passes through a narrowly scoped `SECURITY DEFINER` PostgreSQL function `bootstrap_tenant_record(...)` (`SET search_path = public`, `REVOKE ALL FROM PUBLIC`, `GRANT EXECUTE TO esisama_app`), which atomically inserts the tenant row and binds `app.current_tenant_id` in the same transaction.
   - All tenant-owned tables created in Migration `0002` enable and `FORCE ROW LEVEL SECURITY` with `tenant_isolation_policy`.
3. **Genuine Ready-to-Sell:**
   - Persisted UI progress (`onboarding_current_step`, `onboarding_completed_steps_json`) is tracked separately from **live DB-computed readiness** (`readiness`). Revoking a terminal immediately marks `terminal_ready = false`; unchecking inventory tracking (`inventory_tracking_enabled = false`) satisfies `stock_ready` explicitly without forcing initial stock receipts.

---

## 2. Database Schema & RLS Contract (`0002_onboarding_and_terminal_pairing`)

### 2.1 Altered Tables

| Table | Column | Type & Constraints | Purpose |
|---|---|---|---|
| `users` | `email_verified_at` | `TIMESTAMPTZ NULL` | Must be non-null before email/password login succeeds (`403 EMAIL_NOT_VERIFIED`). Backfilled to `created_at` for active pre-migration users. |
| `tenants` | `business_type` | `VARCHAR(64) NULL` | Retail vertical (`grocery`, `pharmacy`, `hardware`, `general_retail`, etc.). |
| `tenants` | `contact_email` | `VARCHAR(255) NULL` | Primary business contact email. |
| `tenants` | `contact_phone` | `VARCHAR(32) NULL` | Primary business phone (`+233...`). |
| `tenant_settings` | `onboarding_status` | `VARCHAR(24) NOT NULL DEFAULT 'completed'` | `CHECK (onboarding_status IN ('not_started','in_progress','completed'))`. New onboarded tenants start `'in_progress'`. |
| `tenant_settings` | `onboarding_current_step` | `VARCHAR(48) NOT NULL DEFAULT 'business_profile'` | Resumable active wizard step key. |
| `tenant_settings` | `onboarding_completed_steps_json` | `JSONB NOT NULL DEFAULT '[]'::jsonb` | Historical checklist step keys visited/saved. |
| `tenant_settings` | `onboarding_completed_at` | `TIMESTAMPTZ NULL` | Set when all live readiness checks pass and setup completes. |
| `tenant_settings` | `inventory_tracking_enabled` | `BOOLEAN NOT NULL DEFAULT TRUE` | Explicit retailer choice during onboarding; controls `stock_ready` requirement. |
| `terminals` | `paired_at` | `TIMESTAMPTZ NULL` | Populated atomically on successful `/terminals/pair` (and on `seed` for pilot till). |

### 2.2 New Strict Tenant Tables (`FORCE ROW LEVEL SECURITY`, Granted to `esisama_app`)

1. **`email_verification_tokens`**
   - `id UUID PK`, `tenant_id UUID NOT NULL FK -> tenants(id) ON DELETE CASCADE`, `user_id UUID NOT NULL FK -> users(id) ON DELETE CASCADE`, `token_hash VARCHAR(64) UNIQUE NOT NULL`, `expires_at_utc TIMESTAMPTZ NOT NULL` (24h), `consumed_at_utc TIMESTAMPTZ NULL`, `revoked_at_utc TIMESTAMPTZ NULL`, `created_at TIMESTAMPTZ NOT NULL`.
2. **`owner_activation_tokens`**
   - `id UUID PK`, `tenant_id UUID NOT NULL FK -> tenants(id) ON DELETE CASCADE`, `user_id UUID NOT NULL FK -> users(id) ON DELETE CASCADE`, `token_hash VARCHAR(64) UNIQUE NOT NULL`, `expires_at_utc TIMESTAMPTZ NOT NULL` (72h), `consumed_at_utc TIMESTAMPTZ NULL`, `revoked_at_utc TIMESTAMPTZ NULL`, `created_by_operator VARCHAR(128) NOT NULL`, `created_at TIMESTAMPTZ NOT NULL`.
3. **`terminal_pairing_codes`**
   - `id UUID PK`, `tenant_id UUID NOT NULL FK -> tenants(id) ON DELETE CASCADE`, `terminal_id UUID NOT NULL FK -> terminals(id) ON DELETE CASCADE`, `code_hash VARCHAR(64) UNIQUE NOT NULL` (SHA-256 of normalized `ESI-XXXX-XXXX`), `expires_at_utc TIMESTAMPTZ NOT NULL` (15 min), `consumed_at_utc TIMESTAMPTZ NULL`, `revoked_at_utc TIMESTAMPTZ NULL`, `created_by UUID NOT NULL`, `created_at TIMESTAMPTZ NOT NULL`.
4. **`catalogue_import_batches`**
   - `id UUID PK`, `tenant_id UUID NOT NULL FK -> tenants(id) ON DELETE CASCADE`, `created_by UUID NOT NULL`, `branch_id UUID NULL`, `filename TEXT NOT NULL`, `payload_sha256 VARCHAR(64) NOT NULL`, `validated_rows_json JSONB NOT NULL`, `error_rows_json JSONB NOT NULL`, `summary_json JSONB NOT NULL`, `status VARCHAR(24) NOT NULL CHECK (status IN ('previewed','committed','expired','failed'))`, `idempotency_key VARCHAR(128) NULL`, `expires_at_utc TIMESTAMPTZ NOT NULL` (30 min), `committed_at_utc TIMESTAMPTZ NULL`, `created_at TIMESTAMPTZ NOT NULL`.
   - Partial unique index: `uq_cat_import_batch_idempotency ON (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL`.

### 2.3 Restricted `SECURITY DEFINER` Functions (`SET search_path = public`, `REVOKE ALL FROM PUBLIC`)

- `bootstrap_tenant_record(p_tenant_id, p_slug, p_name, p_country_code, p_currency_code, p_tin, p_business_type, p_contact_email, p_contact_phone) RETURNS uuid`
  - Inserts the new `tenants` row and immediately executes `PERFORM set_config('app.current_tenant_id', p_tenant_id::text, true);`. Rejects caller-supplied `p_tenant_id` collisions via PK uniqueness. Direct `INSERT`/`DELETE` on `tenants` is revoked from `esisama_app`.
- `resolve_email_verification_token(p_token_hash text) RETURNS TABLE(token_id uuid, tenant_id uuid, user_id uuid)`
  - Returns a row **only** when `consumed_at_utc IS NULL AND revoked_at_utc IS NULL AND expires_at_utc > now()`.
- `resolve_owner_activation_token(p_token_hash text) RETURNS TABLE(token_id uuid, tenant_id uuid, user_id uuid)`
  - Returns a row **only** when `consumed_at_utc IS NULL AND revoked_at_utc IS NULL AND expires_at_utc > now()`.
- `resolve_pairing_code_tenant(p_code_hash text) RETURNS TABLE(pairing_code_id uuid, tenant_id uuid, terminal_id uuid)`
  - Joins `terminals` and returns a row **only** when `consumed_at_utc IS NULL AND revoked_at_utc IS NULL AND expires_at_utc > now() AND terminals.status = 'active'`. Cannot be used as a general-purpose tenant lookup helper.

---

## 3. Trial & Entitlement State Matrix (P0-D)

| Condition | Online Cloud Writes (`assert_subscription_allows_write`) | Offline Ed25519 Snapshot (`grace_expires_at_utc` & `subscription_status`) | Desktop POS Behavior |
|---|---|---|---|
| **Trial active** (`trialing`, `now <= current_period_end`) | **Allowed** | `subscription_status = "trialing"`, `grace_expires_at_utc = min(now + 168h, current_period_end)` | Normal online & offline sales |
| **Trial expired** (`trialing`, `now > current_period_end`) | **Blocked (`403 TRIAL_EXPIRED`)** — no silent +7 day online bonus | `subscription_status = "expired"`, `grace_expires_at_utc = now` | Read-only export mode (`blockWrite`) |
| **Paid active** (`active`, `now <= current_period_end`) | **Allowed** | `subscription_status = "active"`, `grace_expires_at_utc = min(now + 168h, effective_grace)` | Normal online & offline sales |
| **Offline grace** (`active`/`past_due`/`grace_period` beyond period end, `now <= effective_grace`) | Allowed during explicit `grace_until` only | `subscription_status = "grace_period"`, `grace_expires_at_utc = min(now + 168h, effective_grace)` | Explicitly allowed offline grace ops until `grace_expires_at_utc` |
| **Grace expired** (`now > effective_grace`) | **Blocked (`403 ENTITLEMENT_EXPIRED`)** | `subscription_status = "expired"`, `grace_expires_at_utc = now` | Read-only export mode (no data loss; queued outbox still syncs) |
| **Suspended / Cancelled** (`suspended`, `cancelled`, `expired`) | **Blocked (`403 ENTITLEMENT_EXPIRED`)** | `subscription_status = sub.status`, `grace_expires_at_utc = now` | Read-only export mode immediately |

---

## 4. API & Security Contracts

### 4.1 Hybrid Onboarding (`/api/v1/onboarding/*`)
- **`POST /onboarding/register`** *(public, rate-limited)*:
  - Transactional creation via `bootstrap_tenant_record`: creates `Tenant`, unverified owner `User`, `TenantSettings` (`onboarding_status="in_progress"`), 14-day `trialing` `Subscription` (`grace_until = current_period_end`), `TenantMembership` (`owner`), default `PriceList`, Act 1151 `TaxConfiguration`, 24h `EmailVerificationToken`, and `AuditEvent`.
  - Duplicate email or concurrent race on slug/email triggers full transaction rollback (`409 ConflictError`), leaving zero partial tenants.
  - Sends verification link via pluggable `EmailSender`; returns `verification_required: true` (never issues JWT before email verification; includes `dev_verification_token` strictly in `development`/`test`).
- **`POST /onboarding/verify-email`** *(public, rate-limited)*:
  - Resolves via `resolve_email_verification_token`, binds RLS, acquires `SELECT ... FOR UPDATE`, rejects already-consumed/expired tokens (`400`/`401`), sets `email_verified_at = now()`, `is_active = true`, marks token consumed, and returns full login session + `onboarding_state`.
- **`POST /onboarding/resend-verification`** *(public, rate-limited)*:
  - Revokes prior unused tokens for that unverified user and sends a fresh 24h token; returns uniform generic `200 OK` message to prevent email enumeration.
- **`POST /onboarding/activate-owner`** *(public, rate-limited)*:
  - Single-use 72h assisted activation token locked with `SELECT ... FOR UPDATE`; sets owner Argon2id password, sets `email_verified_at = now()`, activates user, consumes token, audits `OWNER_ACTIVATED`, and returns full login session + `onboarding_state`.
- **`GET /onboarding/state`** & **`PATCH /onboarding/state`** *(Bearer JWT)*:
  - Returns both persisted wizard progress (`onboarding_status`, `onboarding_current_step`, `onboarding_completed_steps`, `onboarding_completed_at`, `inventory_tracking_enabled`) and **live DB-computed `readiness`** (`business_ready`, `operations_ready`, `branch_ready`, `terminal_ready`, `team_ready`, `products_ready`, `stock_ready`, `ready_to_sell`, plus counts).
  - Marking `completed` (`mark_complete=true`) requires `ready_to_sell == true`; `PATCH` validates all steps server-side.

### 4.2 Isolated Platform Operator Interface (`/api/v1/platform/*` + `/platform`)
- Requires `X-Esisama-Platform-Key` validated via `hmac.compare_digest` against `settings.platform_admin_api_key` (`503 PLATFORM_ADMIN_DISABLED` if unset) plus `X-Esisama-Operator-Id` for audit attribution. Completely separate from retailer dashboards.
- Endpoints:
  - `POST /platform/tenants` (assisted transactional creation + single-use 72h activation link)
  - `POST /platform/tenants/{tenant_id}/activation-link` (re-issue single-use 72h link, revoking old unused tokens)
  - `GET /platform/tenants` & `GET /platform/tenants/{tenant_id}` (live readiness, subscription status, terminals, audit events)
  - `POST /platform/tenants/{tenant_id}/suspend` & `/reactivate`
  - `POST /platform/tenants/{tenant_id}/terminals/{terminal_id}/revoke`

### 4.3 Secure Terminal Pairing (`/api/v1/terminals/{id}/pairing-code` & `/api/v1/terminals/pair`)
- **Code format:** Cryptographically random `ESI-XXXX-XXXX` (`secrets.choice` over unambiguous uppercase alphabet `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`), SHA-256 hashed at rest (`15-min` TTL).
- **Atomic consumption (`POST /terminals/pair`, rate-limited):**
  1. Normalizes code & computes SHA-256 hash.
  2. Resolves `(pairing_code_id, tenant_id, terminal_id)` via `resolve_pairing_code_tenant`.
  3. Binds `set_tenant_rls(session, tenant_id)`.
  4. Locks `terminal_pairing_codes` row and `terminals` row with `SELECT ... FOR UPDATE`.
  5. Re-validates `consumed_at_utc IS NULL`, `revoked_at_utc IS NULL`, `expires_at_utc > now()`, `terminal.status == 'active'`. Concurrent requests serialize on the row lock — strictly the first succeeds and all others fail cleanly (`409 PAIRING_CODE_CONSUMED`).
  6. Marks code consumed, sets `terminal.paired_at = now()`, revokes all prior `active` `TerminalCredential` rows, issues a fresh Argon2id-hashed `TerminalCredential`, emits `TERMINAL_PAIRED` audit event, and returns `{ terminal_id, terminal_secret, terminal_code, branch_id, branch_code, register_id, tenant_id, tenant_name, entitlement_public_key_pem }`.
  7. Failed pairing attempts emit rate-limit and structured audit logging (`TERMINAL_PAIRING_FAILED`).

### 4.4 CSV Product Import (`/api/v1/catalogue/import/*`)
- **`GET /catalogue/import/template`:** Downloads UTF-8 CSV template (`sku,name,variant_name,category,barcode,unit_price,cost_price,tax_class,track_inventory,opening_stock`) with Ghana examples.
- **`POST /catalogue/import/preview`:** Enforces `<= 2 MB` size and `<= 1,000` rows; parses `unit_price`, `cost_price`, and `opening_stock` strictly with `Decimal` (currency `<= 2` decimal places, `>= 0`); validates `tax_class` in `standard|zero-rate|exempt`; flags intra-file and existing DB SKU/barcode duplicates; computes `payload_sha256`; persists `CatalogueImportBatch` (`expires_at_utc = now + 30 min`); generates formula-safe `error_report_csv` (escaping leading `=`, `+`, `-`, `@`, `\t`, `\r` with `'`).
- **`POST /catalogue/import/commit`:** Requires `Idempotency-Key` + `batch_id` + `payload_sha256`; locks batch row `SELECT ... FOR UPDATE`; handles idempotent replay; rejects expired/hash-mismatched batches; **revalidates SKU & barcode uniqueness inside the commit transaction**; inserts categories/products/variants/barcodes/prices/opening `RESTOCK` movements atomically (full transaction rollback on any row/DB failure).

---

## 5. Desktop Security & Clock Threat Model
1. **Renderer Secret Isolation:** Desktop renderer (`apps/desktop/src/ui/app.js`) sends ONLY `{ apiUrl, pairingCode }` to local main-process endpoint `POST /api/onboarding/pair`. The main process performs the Cloud `POST /api/v1/terminals/pair` exchange, encrypts `terminal_secret` with Electron `safeStorage` / Windows DPAPI via `protector.protect(...)`, persists it in SQLite `local_settings`, and returns strictly non-secret terminal metadata (`tenantName`, `branchCode`, `terminalCode`, `terminalId`) to the renderer.
2. **Offline Clock Boundary (`MonotonicClockGuard`):** Encrypts `last_seen_time` with DPAPI in SQLite to detect backward system-clock tampering across sessions and anchors to server UTC on sync, while acknowledging that a local clock guard alone cannot independently measure trusted elapsed offline time across prolonged offline power-off without external hardware/server time anchors.
3. **Local Test Receipt:** `POST /api/onboarding/hardware-test` exercises `WindowsSpoolerTransport` / ESC/POS printer + drawer kick locally and never writes to `sales` or outbox tables.

---

## 6. Verification Matrix (10 Required Areas)
1. **Tenant provisioning rollback:** Simulated mid-provisioning DB error leaves 0 rows in `tenants`, `users`, `tenant_settings`, `subscriptions`.
2. **RLS & `esisama_app` isolation:** Direct `INSERT`/`DELETE` on `tenants` denied; `bootstrap_tenant_record` succeeds; cross-tenant reads/writes fail on all 4 new tables under `SET LOCAL ROLE esisama_app`.
3. **Signup, email verification & race protection:** Unverified login rejected (`403`); expired/reused verification token rejected; rate-limited resend; concurrent duplicate slug/email registration produces 1 success + 1 `409`.
4. **Assisted provisioning & platform admin:** Fail-closed platform key (`503`/`401`), single-use 72h activation token, expiry/reuse rejection, suspend/reactivate + terminal revoke audited.
5. **Terminal pairing security:** Random `ESI-XXXX-XXXX`, expired code, reused code, revoked terminal, **simultaneous parallel pairing race (`asyncio.gather`)** strictly 1 success + 1 failure, old credential invalidated, audit events recorded.
6. **CSV import:** Invalid rows, formula-injection escaping (`=cmd|...`), oversized file rejection, stale preview after concurrent SKU insert (commit rejects & rolls back atomically), expired preview, idempotent commit replay, exact `Decimal` pesewa preservation.
7. **Subscription trial & grace:** `trialing` online writes allowed on Day 1..14, rejected (`TRIAL_EXPIRED`) on Day 15 without +7 day extension; offline snapshot `grace_expires_at_utc` capped; upgrade to `active` restores access; `cancelled`/`suspended` blocks immediately.
8. **Desktop activation:** Pairing stores encrypted secret never returned to UI, bootstrap sync populates cashiers/products/Ed25519 entitlement, test receipt creates 0 `sales` rows, restart offline preserves DPAPI secret & readiness.
9. **Resumable onboarding:** Step state persists across logout & refresh while live readiness updates dynamically.
10. **Ready-to-sell integrity & full E2E:** Revoking terminal immediately flips `terminal_ready = false`; `inventory_tracking_enabled = false` satisfies `stock_ready`; full Playwright E2E spec passes alongside CI.
