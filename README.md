# Esisama Standalone POS

Esisama is an independent, multi-tenant, offline-first retail management and point-of-sale (POS) platform built for Ghana-first retail operations and designed for multi-market expansion.

## Architecture Overview

- **Backend (`apps/api`)**: Python + FastAPI modular monolith, SQLAlchemy 2.x, Alembic migrations, PostgreSQL 18 with Row-Level Security (RLS), self-contained Argon2id + JWT + rotating refresh-token auth, Ed25519-signed offline entitlements, pluggable Mobile Money providers, and configurable GRA E-VAT sandbox/mock fiscalisation.
- **Desktop POS (`apps/desktop`)**: Electron + TypeScript + local SQLite WAL persistence + durable outbox worker + ESC/POS thermal printing + barcode scanner support + monotonic clock tamper guard.
- **Web Admin (`apps/web`)**: Vue 3 (Composition API) + TypeScript + Tailwind CSS + Pinia + TanStack Query.
- **Shared Packages (`packages/*`)**:
  - `@esisama/shared-types` — Domain enums, constants, and ESC/POS primitives.
  - `@esisama/contracts` — Versioned API & sync contracts, Mobile Money and entitlement schemas.
  - `@esisama/tax-engine` — Ghana Act 1151 (15% VAT, 2.5% NHIL, 2.5% GETFund) effective-dated pesewa-exact per-line tax calculation engine.
  - `packages/test-vectors/tax-pricing-vectors.json` — Language-neutral JSON test vectors verified by both Vitest (TypeScript) and Pytest (Python).
- **Documentation (`_docs/`)**: Architecture & engineering standards, WooPOS migration audit, ADRs (`ADR-001`–`ADR-008`), PostgreSQL/SQLite ERD & data dictionary, and `/api/v1` sync protocol specification.

## Requirements

- **Node.js** `>= 22.0.0` (built-in `node:sqlite`)
- **pnpm** `>= 9.0.0`
- **Python** `>= 3.12` (native Windows default tested on **Python 3.13.14**)
- **PostgreSQL 18** (standardized across local Windows PostgreSQL on `127.0.0.1:5432`, optional Docker Compose on port `5433`, technical staging, and CI)
- **Docker & Docker Compose** (optional containerized runtime)

## Quick Start

### 1. TypeScript Workspace (Packages, Desktop & Web)

```powershell
# On Windows behind a corporate/system root CA, enable system CA trust for Node/pnpm:
$env:NODE_OPTIONS = "--use-system-ca"

# Install workspace dependencies
pnpm install

# Build shared packages
pnpm --filter @esisama/shared-types build
pnpm --filter @esisama/contracts build
pnpm --filter @esisama/tax-engine build

# Run shared tax-engine Vitest suite (verifies all JSON test vectors)
pnpm --filter @esisama/tax-engine test

# Build and test all workspace packages
pnpm build
pnpm typecheck
pnpm test
```

### 2. Cloud Backend — Native Windows Python 3.13 + Local PostgreSQL 18 (Default Dev/Test)

1. **Create the local PostgreSQL role and databases** (`esisama` for dev, `esisama_test` for Pytest) on `127.0.0.1:5432` (for example via `psql -U postgres`):

```sql
CREATE ROLE esisama WITH LOGIN SUPERUSER PASSWORD 'esisama_dev_password';
CREATE DATABASE esisama OWNER esisama;
CREATE DATABASE esisama_test OWNER esisama;
```

2. **Create `apps/api/.venv` and install backend dependencies:**

```powershell
cd apps/api
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install --use-feature=truststore -e ".[dev]"
```

3. **Run migrations, seed pilot data, start FastAPI, and run Pytest:**

```powershell
$env:DATABASE_URL = "postgresql+psycopg://esisama:esisama_dev_password@127.0.0.1:5432/esisama"

# Apply Alembic migrations and seed pilot data
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m app.cli seed

# Start FastAPI dev server (uses WindowsSelectorEventLoopPolicy via app.main)
.\.venv\Scripts\python.exe -m app.main
# Or: .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --loop asyncio

# Run Pytest against esisama_test
$env:DATABASE_URL = "postgresql+psycopg://esisama:esisama_dev_password@127.0.0.1:5432/esisama_test"
.\.venv\Scripts\pytest.exe -v
```

### 3. Optional Containerized Setup (Docker Compose, PostgreSQL 18 on `POSTGRES_PORT=5433`)

`docker-compose.yml` maps PostgreSQL 18 to host port `${POSTGRES_PORT:-5433}:5432` so it never clashes with local Windows PostgreSQL 18 on `5432` (internal container communication on `postgres:5432` is unchanged). Migrations run via an explicit one-shot `migrate` service rather than API startup:

```powershell
# Start PostgreSQL 18 (host port 5433), run migrations, then start FastAPI
docker compose up -d postgres
docker compose --profile ops run --rm migrate
docker compose up -d --build api

# Run Pytest inside the container
docker compose exec api pytest
```

To start only containerized PostgreSQL 18:

```powershell
docker compose up -d postgres
```

### 4. Technical Staging Deployment (Hardened PostgreSQL 18 + TLS)

Use `docker-compose.staging.yml` for isolated technical staging. It requires explicit secrets (`${VAR:?}`), keeps PostgreSQL 18 on an internal-only Docker network (`esisama_private`), provisions the least-privilege `esisama_app` (`NOBYPASSRLS`) role via `deploy/staging/postgres/01-init-app-role.sh`, separates Alembic migrations into `--profile ops`, and serves the API behind Caddy TLS (`deploy/staging/Caddyfile`):

```powershell
# 1. Copy deploy/staging/.env.staging.example to .env.staging (outside git) and fill unique secrets
# 2. Initialize PostgreSQL 18 (creates esisama_app role automatically on first boot)
docker compose -f docker-compose.staging.yml --env-file .env.staging up -d postgres

# 3. Run schema migrations using the schema-owner role before booting API replicas
docker compose -f docker-compose.staging.yml --env-file .env.staging --profile ops run --rm migrate

# 4. Boot API (connects as least-privilege esisama_app) and TLS proxy
docker compose -f docker-compose.staging.yml --env-file .env.staging up -d --build api proxy
```

## Documentation Index

- [Architecture & Engineering Standards](_docs/esisama-architecture-engineering-standards-v1.2.md)
- [WooPOS Migration Audit](_docs/audit-woopos-migration.md)
- [ADRs](_docs/adrs/ADR-001.md) (`ADR-001` through `ADR-008`)
- [ERD & Data Dictionary](_docs/architecture-erd-and-data-dictionary.md)
- [Sync Protocol Specification](_docs/sync-protocol-spec.md)
