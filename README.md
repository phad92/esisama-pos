# Esisama Standalone POS

Esisama is an independent, multi-tenant, offline-first retail management and point-of-sale (POS) platform built for Ghana-first retail operations and designed for multi-market expansion.

## Architecture Overview

- **Backend (`apps/api`)**: Python + FastAPI modular monolith, SQLAlchemy 2.x, Alembic migrations, PostgreSQL 16 with Row-Level Security (RLS), self-contained Argon2id + JWT + rotating refresh-token auth, Ed25519-signed offline entitlements, pluggable Mobile Money providers, and configurable GRA E-VAT sandbox/mock fiscalisation.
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
- **PostgreSQL 18** (local Windows PostgreSQL on `127.0.0.1:5432`, or optional Docker Compose PostgreSQL 16 on port `5433`)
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

### 3. Optional Containerized Setup (Docker Compose, `POSTGRES_PORT=5433`)

`docker-compose.yml` maps PostgreSQL 16 to host port `${POSTGRES_PORT:-5433}:5432` so it never clashes with local Windows PostgreSQL 18 on `5432` (internal container communication on `postgres:5432` is unchanged):

```powershell
# Start PostgreSQL 16 (host port 5433) and FastAPI API (with healthchecks)
docker compose up -d --build

# Run Alembic migrations and Pytest inside the container
docker compose exec api alembic upgrade head
docker compose exec api pytest
```

To start only containerized PostgreSQL 16:

```powershell
docker compose up -d postgres
```

## Documentation Index

- [Architecture & Engineering Standards](_docs/esisama-architecture-engineering-standards-v1.2.md)
- [WooPOS Migration Audit](_docs/audit-woopos-migration.md)
- [ADRs](_docs/adrs/ADR-001.md) (`ADR-001` through `ADR-008`)
- [ERD & Data Dictionary](_docs/architecture-erd-and-data-dictionary.md)
- [Sync Protocol Specification](_docs/sync-protocol-spec.md)
