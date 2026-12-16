# Esisama Synchronisation & API Protocol Specification (`/api/v1`)

**Document type:** API & Offline Synchronisation Protocol Specification  
**Reference standards:** `_docs/esisama-architecture-engineering-standards-v1.2.md` (§8, §10, §11, §24, §25) & `ADR-001`–`ADR-008`  
**Base Path:** `/api/v1`  
**Date:** 2026-12-11  

---

## 1. Transport, Authentication & Headers

- **Transport:** HTTPS (TLS 1.2+) in staging/production; `http://127.0.0.1` permitted only for local development/Docker Compose.
- **User Authentication (Web & Interactive Login):**
  - `Authorization: Bearer <jwt_access_token>` (short-lived 15-minute JWT signed by FastAPI).
  - Active `tenant_id` is embedded in verified token claims (`tid`) and validated against `tenant_memberships` (`status = 'active'`). **Never** accept a client-supplied `tenant_id` without membership verification.
- **Terminal Sync Authentication:**
  - `X-Esisama-Terminal-Id: <uuidv7>`
  - `X-Esisama-Terminal-Secret: <terminal_secret>` (verified against Argon2id/SHA-256 hash in `terminal_credentials`, bound to `terminal.tenant_id` and `terminal.branch_id`).
- **Client Compatibility & Idempotency Headers:**
  - `X-Esisama-Client-Version: <semver>` (e.g., `1.0.0`)
  - `X-Esisama-Schema-Version: <int>` (e.g., `1`)
  - `Idempotency-Key: <uuidv7>` (required on `POST /api/v1/sales`, `POST /api/v1/sync/push`, `POST /api/v1/payments/momo/initiate`, and refund/void mutations).

---

## 2. Standard Envelopes & Error Format

### Success Envelope
```json
{
  "ok": true,
  "data": {},
  "meta": {
    "request_id": "0193b6f0-7c2a-7a10-9e2b-3c4d5e6f7a8b",
    "server_time_utc": "2026-12-11T19:00:00.000Z"
  }
}
```

### Error Envelope (Safe, No Stack Traces or SQL Details)
```json
{
  "ok": false,
  "error": {
    "code": "ENTITLEMENT_EXPIRED",
    "message": "Subscription grace period expired. Terminal is in read-only export mode.",
    "details": {},
    "request_id": "0193b6f0-7c2a-7a10-9e2b-3c4d5e6f7a8b"
  }
}
```

Standard HTTP status codes: `200`, `201`, `400`, `401`, `403`, `404`, `409` (conflict/ID collision), `422` (validation), `426` (client upgrade required), `429` (rate limited), `500`, `503`.

---

## 3. Core `/api/v1/...` Endpoints

### 3.1 Health & Compatibility
| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /api/v1/health/live` | Public | Liveness probe (`200 OK`). |
| `GET /api/v1/health/ready` | Public | Readiness probe verifying PostgreSQL connectivity (`200` or `503`). |
| `GET /api/v1/health/compatibility` | Terminal / Public | Evaluates `X-Esisama-Client-Version` -> `{ status: "SUPPORTED" \| "UPGRADE_RECOMMENDED" \| "UNSUPPORTED", min_supported_version, latest_version, channel }`. |

### 3.2 Identity & RBAC (Self-Contained FastAPI Auth)
| Method & Path | Auth | Purpose |
|---|---|---|
| `POST /api/v1/auth/login` | Public (Rate-limited) | Authenticates `email` + `password` (Argon2id) + optional `tenant_id` (if multi-tenant user); returns `access_token`, `refresh_token`, `user`, `tenant`, `permissions`. |
| `POST /api/v1/auth/refresh` | Public (Rate-limited) | Rotates opaque `refresh_token`; revokes entire token family on reuse detection. |
| `POST /api/v1/auth/logout` | Bearer | Revokes current refresh token family. |
| `GET /api/v1/auth/me` | Bearer | Returns verified user profile, active tenant, branch, and server-side RBAC permissions. |

### 3.3 Terminal Registration & Entitlements
| Method & Path | Auth | Purpose |
|---|---|---|
| `POST /api/v1/terminals/register` | Bearer (`admin`/`manager`) | Registers a physical terminal under a `(branch_id, register_id)` with `terminal_code`, issues per-terminal `terminal_secret` (returned once), and returns initial bootstrap metadata + Ed25519 entitlement snapshot. |
| `POST /api/v1/terminals/{terminal_id}/rotate-secret` | Bearer (`admin`) | Rotates per-terminal API credential. |
| `GET /api/v1/entitlements/snapshot` | Terminal | Issues a fresh Ed25519-signed `EntitlementSnapshot` with incremented `monotonic_seq` and `grace_expires_at_utc = server_time_utc + 7 days`. |

### 3.4 Synchronisation (Bootstrap, Change Feed, Outbox Push, Quarantine)
| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /api/v1/sync/bootstrap` | Terminal | Paginated initial snapshot (`cursor`, `limit <= 200`): tenant/branch settings, active `tax_configurations`, `products`, `product_variants`, `product_barcodes`, `product_prices`, `stock_balances`, `cashiers` (Argon2id/scrypt offline PIN verifiers), and signed `entitlement_snapshot`. |
| `GET /api/v1/sync/changes` | Terminal | Keyset cursor feed (`?cursor=<opaque>&limit=200`): returns incremental deltas for catalogue, prices, tax configs, cashier additions/PIN rotations/**revocations**, MoMo payment confirmations/reversals, stock balance adjustments, and latest `entitlement_snapshot`. |
| `POST /api/v1/sync/push` | Terminal (`Idempotency-Key`) | Batch push (up to `50` ordered outbox operations per request). Accepts queued sales even during `426` compatibility grace so revenue is never stranded. |
| `POST /api/v1/sync/ack` | Terminal | Optional explicit acknowledgement of applied downstream cursor checkpoint for observability (`sync_cursors`). |
| `GET /api/v1/sync/conflicts` | Bearer (`manager`/`admin`) | Cursor-paginated list of unresolved `OVERSELL`, `TOTAL_MISMATCH`, and `VERSION_STALE` conflicts. |
| `POST /api/v1/sync/conflicts/{conflict_id}/resolve` | Bearer (`manager`/`admin`) | Marks conflict resolved with resolution notes & audit trail. |
| `GET /api/v1/sync/quarantine` | Bearer (`admin`/`manager`) / Terminal | Lists quarantined operations with preserved `attempt_history`. |
| `POST /api/v1/sync/quarantine/{operation_id}/retry` | Bearer (`admin`/`manager`) / Terminal | Transitions quarantined operation back to `RETRY_PENDING` / `PENDING` without erasing attempt history. |

### 3.5 Retail Operations, Mobile Money & Webhooks
| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /api/v1/products`, `POST /api/v1/products`, `PATCH /api/v1/products/{id}` | Bearer / Terminal (GET) | Native catalogue & variant management. |
| `GET /api/v1/price-lists`, `GET /api/v1/product-prices`, `POST /api/v1/product-prices` | Bearer / Terminal (GET) | Read price lists and read/create effective-dated product prices (`POST/PATCH /api/v1/price-lists`, `/api/v1/promotions`, and scheduled downstream price/promo sync feeds specified for next sprint in `_docs/next-sprint-promotions-and-pricing.md`). |
| `POST /api/v1/inventory/movements`, `GET /api/v1/inventory/alerts` | Bearer | Stock adjustments/counts and negative-stock oversell alerts. |
| `POST /api/v1/sales` | Bearer / Terminal (`Idempotency-Key`) | Online direct sale submission (same canonical payload as `SALE_COMPLETED` outbox event). |
| `POST /api/v1/sales/{sale_id}/void`, `POST /api/v1/sales/{sale_id}/returns` | Bearer (`supervisor`/`manager`) | Explicit void and partial/full return with credit note `CN-<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>`. |
| `POST /api/v1/payments/momo/initiate` | Bearer / Terminal (`Idempotency-Key`) | Initiates asynchronous MoMo collect via configured `PaymentProvider` (`simulator`, `hubtel`, `paystack`). Returns `status: "pending"`. |
| `GET /api/v1/payments/{payment_id}/status` | Bearer / Terminal | Polls provider `verify_status` and returns updated payment state (`pending`, `confirmed`, `failed`, `timed_out`, `reversed`). |
| `POST /api/v1/payments/{payment_id}/supervisor-override` | Bearer (`supervisor`/`admin`) | Audited override allowing goods release prior to live MoMo `confirmed`; requires non-empty `override_reason` and creates `NEEDS_RECONCILIATION` record. |
| `POST /api/v1/webhooks/momo/{provider}` | Provider Signature | Verifies provider HMAC signature, deduplicates in `webhook_deliveries`, transitions payment state idempotently, and emits downstream sync event. |

---

## 4. Cursor Pagination Contract

All list and sync feed endpoints use **opaque keyset cursors** (base64url-encoded JSON containing monotonic `seq` or `(updated_at_utc, id)`):
```json
{
  "items": [],
  "pagination": {
    "cursor": "eyJzZXEiOjEwMjR9",
    "next_cursor": "eyJzZXEiOjEyMjR9",
    "has_more": true,
    "limit": 200
  }
}
```
- Clients must treat `next_cursor` as an opaque string and never construct cursors manually.
- Terminals persist `next_cursor` in `sync_cursors` **only after** committing the page to SQLite.

---

## 5. `POST /api/v1/sync/push` Payload & Per-Item Results

### Request
```json
{
  "terminal_id": "0193b6e0-1111-7000-8000-000000000001",
  "client_time_utc": "2026-12-11T19:00:00.000Z",
  "operations": [
    {
      "operation_id": "0193b6ef-0001-7000-8000-000000000010",
      "idempotency_key": "0193b6ef-0001-7000-8000-000000000010",
      "event_type": "SALE_COMPLETED",
      "event_schema_version": 1,
      "occurred_at_utc": "2026-12-11T18:55:12.345Z",
      "payload": {
        "sale_id": "0193b6ee-aaaa-7000-8000-000000000001",
        "branch_id": "0193b6d0-0001-7000-8000-000000000001",
        "register_id": "0193b6d1-0001-7000-8000-000000000001",
        "shift_id": "0193b6e5-0001-7000-8000-000000000001",
        "cashier_id": "0193b6c0-0001-7000-8000-000000000001",
        "receipt_number": "ACC01-T01-20261211-0001",
        "terminal_seq": 1,
        "prev_hash": "0000000000000000000000000000000000000000000000000000000000000000",
        "row_hash": "...",
        "currency": "GHS",
        "tax_configuration_id": "0193b6a0-0001-7000-8000-000000000001",
        "prices_include_tax": true,
        "subtotal_minor": 12000,
        "discount_minor": 0,
        "net_minor": 10000,
        "nhil_minor": 250,
        "getfund_minor": 250,
        "vat_minor": 1500,
        "total_minor": 12000,
        "items": [],
        "payments": [],
        "stock_movements": []
      }
    }
  ]
}
```

### Supported `event_type` Values
- `SHIFT_OPENED`, `SHIFT_CLOSED`, `CASH_MOVEMENT_RECORDED`
- `SALE_COMPLETED`, `SALE_VOIDED`, `RETURN_CREATED`
- `PAYMENT_OVERRIDE_RECORDED`
- `STOCK_MOVEMENT_RECORDED`
- `AUDIT_EVENT_RECORDED`

### Per-Operation Response Statuses
Each item in `data.results` returns:
- `ACCEPTED`: Newly persisted (`already_existed: false`), optionally accompanied by `conflicts: [{ type: "OVERSELL" | "TOTAL_MISMATCH", detail }]`.
- `DUPLICATE`: Idempotent replay (`already_existed: true`); terminal marks local outbox item `COMPLETED`.
- `RETRYABLE_ERROR`: Transient error (`5xx`/lock contention); terminal increments attempt count and schedules exponential backoff with jitter.
- `QUARANTINED`: Semantic/schema rejection (`400`/`422`/`409` ID mismatch); server records entry in `sync_quarantine` and terminal moves local outbox row to `QUARANTINED` with preserved `outbox_attempts`.

---

## 6. Receipt Numbering Specification

- **Sale Receipt:** `<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>` (e.g., `ACC01-T01-20261211-0001`).
- **Credit Note / Return Receipt:** `CN-<BRANCH>-<TERM>-<YYYYMMDD>-<SEQ>`.
- `<BRANCH>`: 2–8 uppercase `[A-Z0-9]` branch code.
- `<TERM>`: 2–8 uppercase `[A-Z0-9]` terminal code.
- `<YYYYMMDD>`: UTC operational date at sale commit.
- `<SEQ>`: Zero-padded 4-digit daily sequence (`0001`..`9999`, growing naturally to `10000`+ without truncation), allocated inside SQLite `BEGIN IMMEDIATE`.

---

## 7. Ed25519 Signed Entitlement Snapshot Schema

Signed using **Ed25519** over the canonical UTF-8 JSON bytes of `payload` (sorted keys, no insignificant whitespace: `json.dumps(payload, separators=(",", ":"), sort_keys=True)` in Python and deterministic canonical serializer in TypeScript).

```json
{
  "schema_version": 1,
  "key_id": "esisama-entitlement-ed25519-v1",
  "payload": {
    "grace_expires_at_utc": "2026-12-18T19:00:00.000Z",
    "issued_at_utc": "2026-12-11T19:00:00.000Z",
    "limits": {
      "max_branches": 2,
      "max_terminals": 4,
      "max_users": 15
    },
    "features": {
      "gra_evat_enabled": true,
      "momo_enabled": true,
      "woocommerce_sync": false
    },
    "monotonic_seq": 42,
    "plan_code": "retail-pro-gh",
    "revoked_user_ids": [
      "0193b6c0-0009-7000-8000-000000000099"
    ],
    "subscription_status": "active",
    "tenant_id": "0193b6b0-0001-7000-8000-000000000001",
    "terminal_id": "0193b6e0-1111-7000-8000-000000000001"
  },
  "signature_b64": "<base64-encoded-64-byte-ed25519-signature>"
}
```

### Terminal Verification Rules
1. Verify Ed25519 signature against pinned `key_id` public key. Reject on failure.
2. Verify `payload.tenant_id == terminal_identity.tenant_id` and `payload.terminal_id == terminal_identity.terminal_id`.
3. Verify `payload.monotonic_seq >= dpapi_last_entitlement_seq` (reject rollback).
4. Advance `dpapi_high_water_utc = max(dpapi_high_water_utc, payload.issued_at_utc, current_utc)` (detect clock rollback via `ClockTamperError`).
5. Immediately mark any user in `payload.revoked_user_ids` as `status = 'revoked'` in `cached_cashiers` and terminate active sessions for that user.
6. If `subscription_status` is not in `['trialing', 'active', 'past_due', 'grace_period']` OR `now_utc > grace_expires_at_utc`, transition terminal to **read-only export mode** (`can_sell = false`, `can_export = true`, `can_flush_outbox = true`). Never delete local SQLite data.
