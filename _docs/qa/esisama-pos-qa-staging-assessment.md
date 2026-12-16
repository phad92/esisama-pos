# Esisama POS — QA & Staging Readiness Assessment

**Assessment date:** 16 December 2026  
**Repository:** https://github.com/phad92/esisama-pos  
**Branch:** `main`  
**Reviewed commit:** `5ce32ac6635e4e7e867d96e2a384bd39acc5884c`  
**Review mode:** Read-only repository and GitHub Actions inspection

## 1. Executive decision

**Decision: Conditional approval for an isolated technical staging environment. Not approved for live retailer pilot or production trading yet.**

The repository has a thoughtful offline-first POS architecture and meaningful automated tests. CI evidence shows the TypeScript workspace, tax engine, web build/tests, desktop tests, Windows packaging dry check, Docker Compose validation/API image build, backend static checks, migrations, and all 47 backend tests passed on the reviewed commit. However, the overall workflow failed during `pip-audit`, and its dependent full-stack Playwright job was skipped. In addition, deployment defaults need hardening and physical hardware, provider sandbox and recovery exercises remain outstanding.

This assessment distinguishes code/configuration observations and observed CI results from claims in the repository's older QA report. The older report describes a prior baseline and local Windows execution; those results are not a substitute for a passing workflow on the current commit.

## 2. Repository and architecture reviewed

The README describes:

- FastAPI modular-monolith backend using SQLAlchemy, Alembic and PostgreSQL.
- Electron desktop POS using TypeScript, SQLite WAL, durable outbox and ESC/POS printing.
- Vue 3 / TypeScript / Tailwind web administration.
- Shared contracts, domain types and a dedicated tax engine with cross-language vectors.
- GitHub Actions quality pipeline and Playwright E2E suite.

The design addresses relevant Ghana-first retail concerns: local checkout during connectivity loss, GHS/pesewa precision, tax calculation, asynchronous Mobile Money, terminal entitlements and multi-tenant access controls.

## 3. GitHub Actions evidence

**Workflow:** `Esisama POS CI`  
**Run:** https://github.com/phad92/esisama-pos/actions/runs/49843175770  
**Commit:** `5ce32ac6635e4e7e867d96e2a384bd39acc5884c`  
**Overall result:** Failure

| Job | Observed result | Notes |
|---|---|---|
| TypeScript, tax vectors, web & desktop builds | Passed | Workspace install, package builds, typechecks, tax tests, desktop unit tests, web tests/build and pnpm audit all completed. |
| Docker Compose & API container build | Passed | Compose syntax validation and API image build completed. |
| Windows NSIS packaging dry check | Passed | Electron Windows `dir` packaging dry check completed; unsigned check only. |
| FastAPI lint, Mypy, migrations, security & Pytest | Failed | Ruff, Mypy, Alembic upgrade/downgrade/upgrade, OpenAPI import and 47/47 Pytest tests passed. The subsequent `pip-audit` command failed because the locally installed `esisama-api==1.0.0` application package is not found on PyPI. Since the shell uses `-e`, Bandit did not run. |
| Full-stack Playwright E2E | Skipped | Job depends on the successful frontend and backend jobs. |

### CI blocker

Exact failure:

```text
ERROR:pip_audit._cli:esisama-api: Dependency not found on PyPI and could not be audited: esisama-api (1.0.0)
```

This is a scanner input/configuration issue, not a detected CVE or proof of an insecure dependency. Fix by auditing third-party dependencies only, for example from a generated, pinned runtime requirements export or an SBOM/lock-derived dependency list that excludes the local project itself. Ensure Bandit executes independently even if pip-audit fails, then re-run the complete workflow so E2E is no longer skipped.

## 4. Confirmed positive evidence

### Backend

The GitHub Actions job recorded **47 passed in 18.24 seconds**, including:

- Refresh token rotation and reuse detection.
- RBAC checks and login rate limiting.
- Negative stock alerting and restock handling.
- Sync bootstrap, changes, push idempotency, quarantine and retry.
- Alembic health/migration round-trip.
- Mobile Money timeout, late confirmation and duplicate webhook cases.
- Supervisor override/reconciliation.
- Sales idempotency, partial return and void immutability.
- Entitlement signing, subscription limits and non-destructive expiry.
- Cross-language tax vectors, UUIDv7 ordering and prohibition of binary floats in money.
- Cross-tenant API isolation and PostgreSQL RLS enforcement using the application role.

Ruff formatting/lint, Mypy, Alembic upgrade/downgrade/upgrade and OpenAPI app import all passed before the audit step.

### Frontend / desktop / packaging

- Shared TypeScript packages built successfully.
- TypeScript typechecks completed.
- Tax vector Vitest tests passed.
- Desktop `node --test` suite passed.
- Web Vitest suite and production build passed.
- Windows NSIS packaging dry check passed (not code signing, installation/upgrade or hardware verification).

### Container build

- `docker compose config -q` passed.
- API Docker image build passed.

## 5. Findings and risks

### P0 — CI gate failure and missing E2E result

**Evidence:** GitHub Actions run failed at `pip-audit`, while the full-stack Playwright job was skipped by its `needs` dependency.

**Risk:** The repository has no passing current-commit end-to-end CI result. The prior `_docs/qa-verification-report.md` records a 6/6 local Playwright run on a different baseline/date, which should be treated as historical evidence only.

**Required action:** Correct scanner input; run Bandit regardless of audit result; rerun CI; attach Playwright reports. Do not mark the release candidate green before the complete workflow succeeds.

### P0 — Development defaults in Compose and environment settings

**Evidence:** `docker-compose.yml` contains default database password, JWT secret and MoMo webhook secret. It publishes the PostgreSQL and API ports to the host. `apps/api/.env.example` also documents development credentials. `config.py` validates a production JWT secret, Ed25519 private key and default generic MoMo secret, but does not validate database credentials or the selected provider's webhook secret.

**Risk:** Copying Compose into staging without a complete override could start services using known development values. Host-published database ports unnecessarily increase exposure. A generic secret check does not prove Hubtel/Paystack-specific signature verification has a valid secret configured.

**Required action:** Introduce a staging Compose override or deployment manifest that requires explicit secrets (no insecure fallback), uses a least-privilege PostgreSQL role, keeps PostgreSQL on a private network, and exposes the API only behind the TLS reverse proxy. Add startup validation for database credentials and the active provider's required webhook secret. Confirm mock MoMo/GRA modes are not mistaken for live provider/regulatory readiness.

### P1 — Migration execution is coupled to API container startup

**Evidence:** `apps/api/Dockerfile` starts with `alembic upgrade head && uvicorn ...`; Compose comments describe migrations at startup as well.

**Risk:** Multiple API replicas can attempt migrations concurrently; startup and schema rollout are coupled; failed migrations can complicate rollbacks.

**Required action:** Separate migrations into a single controlled release job, take a verified backup before schema changes, and deploy application instances only after migration success. Define forward-fix/rollback strategy for non-backward-compatible changes.

### P1 — PostgreSQL version policy is inconsistent

**Evidence:** README documents PostgreSQL 18 as native development default and PostgreSQL 16 in Compose/CI. CI tests PostgreSQL 16. The older QA report cites local PostgreSQL 18.

**Risk:** Behaviour can differ between local development, CI and staging. One tested version is not evidence of support for both.

**Required action:** Choose and pin the staging/pilot version. If 16 and 18 are both supported, add a version matrix including migrations, RLS, backup/restore and integration tests.

### P1 — Rate limiter is process-local

**Evidence:** `apps/api/app/core/middleware.py` stores sliding-window buckets in an in-memory dictionary protected by an asyncio lock.

**Risk:** Limits do not aggregate across workers/replicas and reset on process restart. Distinct key growth should also be managed. This is acceptable for a single-process prototype but not a shared production control for horizontally scaled API.

**Required action:** Before multi-worker/multi-replica rollout, move rate limiting to shared storage such as Redis, define trusted client-IP handling behind the proxy, and bound/expire key storage.

### P1 — Desktop package and signing/release verification

**Evidence:** `apps/desktop/package.json` configures NSIS and includes `release-config/app.env` as an extra resource. CI only runs an unsigned Windows packaging dry check.

**Risk:** Need proof that the environment file cannot include secrets and is generated deterministically; no current CI evidence proves Authenticode signing, actual installation, upgrade, uninstall, rollback or data preservation.

**Required action:** Inspect generated packaged contents; ensure app.env contains only non-secret client config; sign installer and binaries for pilot distribution; run clean install and upgrade tests on a clean Windows 10/11 machine; test uninstall/reinstall while retaining or intentionally migrating local data and pending outbox.

### P1 — Hardware and operational recovery not demonstrated in current CI

**Evidence:** CI tests code and packaging but cannot prove real thermal printer, cash drawer or USB/Bluetooth scanner behaviour. The pilot runbook itself requires hardware bench and power-loss/backup restore drills.

**Risk:** Printing, scanner input, cash drawer kick, paper-width formatting and abrupt power interruption can fail in real store conditions even with passing unit tests.

**Required action:** Run a documented physical bench test with the target store hardware. Exercise power cut during checkout, during receipt print, during sync push and during SQLite migration; confirm sale/outbox durability and recovery. Perform encrypted desktop backup restore and cloud PostgreSQL restore to isolated environments.

### P1 — Real payment and fiscal integrations remain unproven

**Evidence:** CI config uses `MOMO_PROVIDER=simulator` and `GRA_EVAT_MODE=mock`. The repository's compliance notice explicitly states simulation is not live GRA fiscal compliance.

**Risk:** Passing simulator/webhook tests does not prove Hubtel/Paystack credentials, provider signature requirements, settlement reconciliation or GRA certification.

**Required action:** Test against provider sandboxes with verified signature and retry semantics, then reconcile provider references to settlement reports. Keep GRA receipts visibly non-fiscal while in mock/sandbox; do not claim production fiscal compliance without required GRA approval/certification evidence.

### P2 — Branch and release governance

**Evidence:** Only `main` branch is currently present; repository has a single initial commit at review time.

**Risk:** No visible separation between feature development, integration and release candidate validation.

**Required action:** Establish protected `main`, `develop` or release-candidate flow as appropriate, require passing CI and review, and tag immutable release candidates. Avoid direct unreviewed staging changes.

## 6. Staging readiness scorecard

| Dimension | Assessment | Evidence / limitation |
|---|---|---|
| Architecture | Strong | Clear API, desktop, admin and shared package boundaries. |
| Backend correctness | Good automated evidence | 47/47 backend tests passed in current CI. |
| Tenant isolation | Good automated evidence | API and DB RLS tests passed; staging role/permissions still need independent configuration verification. |
| Tax arithmetic | Good automated evidence | Shared cross-language vectors passed. Verify rate/effective date settings against current GRA requirements before merchant use. |
| Web admin | Build/test passed | No current complete E2E result. |
| Desktop runtime | Unit/build/package dry checks passed | No signed installer or physical hardware verification. |
| Offline/sync resilience | Promising | Unit/integration evidence exists; live current-commit E2E and physical power-loss drill missing. |
| Mobile Money | Simulator tests passed | Provider sandbox and settlement evidence missing. |
| GRA fiscalisation | Not production-ready | Mock/sandbox only; no certification evidence. |
| Security pipeline | Incomplete | pip-audit failure blocked Bandit; deployment secrets and network defaults need hardening. |
| Deployment/migrations | Conditional | Image build passes; migration is coupled to API startup and version policy differs. |
| Backup/restore/operations | Not demonstrated for current deployment | Runbook exists; execute and record drills. |

## 7. Recommended remediation sequence

1. Fix the Python dependency audit input, make Bandit an independent CI step, and rerun the complete workflow. Require Playwright E2E to execute and pass.
2. Create a staging-specific deployment configuration with required secrets, least-privilege database role, private PostgreSQL networking, TLS ingress and explicit simulator/sandbox mode.
3. Standardize the PostgreSQL version and separate migration deployment from API startup.
4. Verify the packaged Windows application contains no server credentials; sign it and test clean installation, upgrade, rollback and local data preservation.
5. Run hardware, offline, reconnect, power-loss, backup and restore acceptance tests on the target Windows terminal.
6. Test MoMo provider sandboxes and reconciliation. Maintain non-fiscal GRA messaging until certification requirements are met.
7. Only then authorize a controlled retailer pilot, with daily financial reconciliation and a 4–6 week pilot exit review as specified by the runbook.

## 8. Release gate checklist

### Technical staging
- [ ] All CI jobs green on the release candidate commit.
- [ ] Playwright E2E executed (not skipped) and reports archived.
- [ ] Staging secrets unique, explicit and absent from images/logs.
- [ ] PostgreSQL private; API served behind TLS.
- [ ] Migration job controlled and backup verified.
- [ ] Staging database role is least privilege and RLS policies verified.
- [ ] Monitoring, centralized logs and alerting available.

### Retailer pilot
- [ ] Signed Windows installer installed on target hardware.
- [ ] Barcode scanner, 58/80mm printer and cash drawer tested.
- [ ] Offline sale, reconnect, idempotent replay and quarantine recovery demonstrated.
- [ ] Power-loss and backup-restore drills recorded.
- [ ] MoMo sandbox lifecycle and settlement reconciliation tested.
- [ ] Receipt tax calculations and daily Z-report/dashboard parity reconciled to 0.00 GHS unexplained variance.
- [ ] GRA mode and non-fiscal/fiscal claims correctly configured and communicated.
- [ ] Pilot support, escalation and rollback ownership documented.

## 9. Final verdict

Esisama has a strong foundation and encouraging automated backend, frontend and desktop test evidence. The current commit is **not release-green** because a real CI gate fails and the E2E job is skipped. The Compose defaults and deployment pattern also require hardening before shared staging use.

Proceed with an isolated technical staging environment only after P0 CI and secret/network hardening are completed. Do not use this commit for live retailer trading. A pilot decision should follow a green full CI run, signed Windows deployment, physical hardware and recovery acceptance, and real provider sandbox verification. GRA production fiscalisation remains a separate regulatory gate.
