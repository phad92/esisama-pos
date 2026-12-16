# Esisama Standalone POS — End-to-End (E2E) Test Suite

Playwright TypeScript suite verifying the integrated **FastAPI + PostgreSQL 16 + Vue 3 Web Admin + Electron Desktop POS** stack.

## Coverage
1. `01-web-admin-provisioning.spec.ts` — Web Admin login, native product/variant/barcode/price creation, stock initialization, terminal registration, and cashier PIN provisioning (captures `e2e-web-admin.png`).
2. `02-desktop-pos-sales-momo-shift.spec.ts` — Terminal bootstrap, Ed25519 entitlement verification, Desktop POS UI PIN login, shift open, online cash sale, offline cash sale with negative-stock warning, MoMo `pending` release gate -> HMAC-signed webhook (`X-Esisama-Signature`) confirmation -> release completion, return (`CN-...`), void, and shift cash-up (captures `e2e-desktop-pos.png`).
3. `03-sync-idempotency-quarantine.spec.ts` — Offline outbox sync drain, idempotent replay (`DUPLICATE` with zero duplicate rows), poison-pill `QUARANTINED` isolation, and manual retry preserving `attempt_history`.
4. `04-reporting-parity.spec.ts` — Daily sales, tender (Cash vs MoMo), and Ghana Act 1151 tax (NHIL 2.5%, GETFund 2.5%, VAT 15%) parity between Desktop POS and Cloud Web Dashboard.
5. `05-subscription-entitlements-isolation.spec.ts` — Manual prepaid MoMo subscription renewal + reconciliation, Ed25519 signed entitlement snapshot issuance (7-day grace window), and cross-tenant isolation attack checks (`403`/`404` & forged `X-Tenant-Id` rejection).

## Running Locally

```powershell
# 1. Install Playwright & Chromium (Windows requires BypassSandbox if sandboxed)
cd tests/e2e
$env:NODE_OPTIONS = "--use-system-ca"
pnpm install
pnpm exec playwright install chromium

# 2. Ensure PostgreSQL 16/18, FastAPI (/api/v1), Vue 3 Web, and Desktop POS UI are running
$env:API_BASE_URL = "http://127.0.0.1:8000"
$env:WEB_BASE_URL = "http://127.0.0.1:5173"
$env:DESKTOP_BASE_URL = "http://127.0.0.1:4173"
$env:ESISAMA_ADMIN_EMAIL = "admin@esisama.local"
$env:ESISAMA_ADMIN_PASSWORD = "EsisamaAdmin!2026"
$env:ESISAMA_MOMO_WEBHOOK_SECRET = "dev-momo-webhook-secret"

# 3. Typecheck and run Playwright suite
pnpm typecheck
pnpm test
```
