# Esisama — Architecture & Engineering Standards

**Document type:** Product architecture and engineering specification  
**Product:** Esisama  
**Owner:** Fadron Icon Ventures  
**Status:** Revised proposed baseline for implementation  
**Version:** 1.1  
**Date:** 10 December 2026

---

## 1. Purpose

### Confirmed product decisions

- Independent, multi-tenant SaaS retail POS platform.
- Ghana-first launch, designed for later market expansion.
- FastAPI cloud backend and PostgreSQL.
- Vue 3 + TypeScript + Tailwind for the web application.
- Desktop framework selection is governed by the authoritative decision in §26.
- SQLite for local desktop persistence and offline operation.
- Modular monolith initially; no premature microservices.


This document defines the target architecture, engineering principles, core domains, technology choices, security expectations and implementation approach for Esisama.

Esisama is an **independent, multi-tenant SaaS retail management and point-of-sale platform**, launching in Ghana first. WooCommerce is an optional integration, not the foundation or identity of the product.

The existing repository is the starting point. The objective is to evolve it safely, preserve working functionality and avoid unnecessary rewrites.

This specification is the reference point for architecture decisions, implementation, code review and QA. Changes to these standards should be deliberate and documented.

## 2. Product vision and scope

Esisama will provide retail businesses with tools to manage:

- Point-of-sale transactions.
- Products, variants, pricing and barcodes.
- Inventory and stock movements.
- Branches, registers and terminals.
- Customers and suppliers.
- Purchasing and receiving.
- Payments, shifts and cash management.
- Reporting and business insights.
- External integrations, including WooCommerce.
- Subscription and feature entitlements.

### Initial market

- Launch market: Ghana.
- Design for later expansion into other markets.
- Support configurable currencies, locales, taxes and fiscal requirements.
- Ghana-specific tax and fiscal rules must be configurable and isolated from generic sales logic.

### Product clients

1. **Desktop POS:** Electron application with local SQLite storage and offline transaction capability.
2. **Web application:** Vue 3 application for business owners, managers and administrators.
3. **Future clients:** Mobile applications and public API consumers may be introduced later.

The desktop POS and web application do not need to share the same UI implementation. They should share stable API contracts and suitable domain types where practical. The desktop framework decision is recorded in §26.

## 3. Architectural principles

The following principles are mandatory:

1. **Independent product identity:** Esisama owns its catalogue, transactions, customers, inventory and business records. External platform IDs are mappings, never primary product identity.
2. **Offline-first selling:** A terminal must be able to complete essential sales operations during an internet outage, subject to a defined local operating policy.
3. **Tenant isolation:** A tenant must never access another tenant's data.
4. **Modular monolith first:** Begin with clearly separated modules in a single backend deployment. Do not introduce microservices without a demonstrated operational or scaling need.
5. **API-first:** Backend capabilities are exposed through documented, versioned APIs.
6. **Explicit contracts:** Validate data at boundaries and maintain stable contracts between clients and services.
7. **Transactional integrity:** Sales, payments, stock movements and fiscal records must be consistent and auditable.
8. **Idempotent distributed operations:** Retried requests and synchronisation messages must not create duplicate business transactions.
9. **Security by design:** Authentication, authorisation, tenant scoping, secret handling and auditability are foundational.
10. **Maintainability over short-term convenience:** Code must be readable, testable, modular and understandable by another qualified developer.
11. **Incremental evolution:** Preserve proven functionality and data. Prefer compatibility and staged migrations over destructive rewrites.
12. **Observable operation:** Important application, synchronisation and integration events must be diagnosable through structured logs and metrics.

## 4. Target architecture

```text
                         ESISAMA PLATFORM
                                |
              +-----------------+-----------------+
              |                                   |
        Vue 3 Web App                       Electron Desktop POS
              |                                   |
              |                            Local application layer
              |                                   |
              |                              SQLite database
              |                                   |
              +---------------- API / Sync -------+
                                |
                         FastAPI Backend
                                |
       +------------------------+-------------------------+
       |          |          |          |                 |
   Identity   Tenancy     Catalogue   Sales &          Integrations
   & Access   & Branches  & Inventory Payments        & Fiscalisation
       |          |          |          |                 |
       +------------------------+-------------------------+
                                |
                       PostgreSQL database
                                |
              +-----------------+------------------+
              |                 |                  |
           Redis          Background workers   Object storage
       (when needed)      (sync, jobs, etc.)    (documents/exports)
```

### Backend architecture

Use a **modular monolith**. Each module owns its domain logic, application services, persistence interfaces and API routes. Modules should communicate through explicit interfaces rather than importing each other's internal implementation.

Suggested backend modules:

- `identity`: authentication integration, user identity and sessions.
- `tenancy`: organisations, tenant memberships and tenant settings.
- `access`: roles, permissions and authorisation policies.
- `branches`: branches, registers and terminals.
- `catalogue`: products, variants, barcodes, categories and prices.
- `inventory`: stock balances, movements, transfers and adjustments.
- `sales`: sales, sale lines, discounts, returns and voids.
- `payments`: payment records, tenders, refunds and reconciliation.
- `cash_management`: shifts, cash sessions and cash movements.
- `customers`: customer records and loyalty capabilities.
- `suppliers`: supplier records and purchasing relationships.
- `purchasing`: purchase orders and goods receiving.
- `integrations`: external connectors and mapping records.
- `synchronisation`: device registration, sync sessions, cursors and conflict handling.
- `fiscalisation`: jurisdiction-specific tax and fiscal submission adapters.
- `subscriptions`: plan, subscription and entitlement integration. This remains an Esisama-specific implementation for now; a future shared Fadron control plane is out of scope.
- `reporting`: operational reports and aggregated read models.
- `audit`: security and business audit events.

Do not split these into separately deployed services at the outset.

## 5. Technology baseline

The desktop framework decision and its rationale are authoritative in §26. The technology baseline below records the selected implementation.


| Area | Preferred technology | Notes |
|---|---|---|
| Backend | Python + FastAPI | Versioned REST APIs |
| Validation | Pydantic | Validate all external input |
| ORM | SQLAlchemy 2.x | Explicit transaction boundaries |
| Migrations | Alembic | Version-controlled migrations |
| Cloud database | PostgreSQL | Tenant-aware relational model |
| Desktop | **Electron** | Confirmed choice; retain and evolve the existing implementation |
| Local database | SQLite | Offline-first terminal data |
| Web frontend | Vue 3 | Composition API |
| Frontend language | TypeScript | Strict mode |
| Styling | Tailwind CSS | Shared design tokens and components |
| Web state | Pinia | Client/application state |
| Server state | TanStack Query for Vue or a documented equivalent | Avoid duplicating server cache in Pinia |
| Routing | Vue Router | Route-level access checks are not security boundaries |
| Testing | Pytest, Vitest, Playwright | Unit, integration and end-to-end coverage |
| Build/deployment | Docker | Reproducible environments |
| CI | GitHub Actions | Required quality gates |
| Cache/jobs | Redis and a selected worker system | Introduce only for defined workloads |
| Monitoring | Hosted error tracking and uptime monitoring initially; Prometheus/Grafana when justified | Keep pilot operations lightweight; add self-hosted metrics infrastructure when operational needs warrant it |

Technology versions must be pinned and upgraded deliberately. Do not adopt a library merely because it is fashionable; evaluate maintenance, security, compatibility and operational cost.

## 6. Tenancy and organisation model

A tenant represents one independent business using Esisama. A tenant may have multiple branches, registers and terminals.

Recommended hierarchy:

```text
Tenant / Business
  ├── Tenant memberships
  ├── Subscription and entitlements
  ├── Settings and tax configuration
  ├── Branches
  │    ├── Registers
  │    └── Terminals
  ├── Catalogue
  ├── Customers
  ├── Suppliers
  ├── Sales and payments
  └── Inventory and stock movements
```

A branch is not a tenant. A business with several locations should normally have one tenant and multiple branches.

A person may eventually belong to more than one tenant. User identity should therefore be separated from tenant membership.

### Tenant isolation requirements

- Every tenant-owned record must be scoped to a tenant.
- The backend must derive and verify the active tenant from authenticated identity and membership. Never trust a client-supplied `tenant_id` as proof of access.
- All repository queries and write operations must apply tenant scoping.
- PostgreSQL Row-Level Security (RLS) should be evaluated and used as defence in depth, with connection/session context set safely for every transaction.
- Background jobs, exports, reports and integration callbacks must preserve tenant context.
- Automated tests must attempt cross-tenant reads, writes, updates, deletes and identifier guessing.
- Platform-level administrative access must be explicit, limited and audited.

### Initial tenancy strategy

Use shared PostgreSQL tables with tenant identifiers for tenant-owned data. Do not begin with a separate database for every tenant. Revisit database-per-tenant only if regulatory, contractual, isolation or scale requirements justify it.

## 7. Core domain model

The following is a conceptual starting point, not a final physical schema.

### Organisation and access

- `tenants`
- `tenant_settings`
- `users`
- `tenant_memberships`
- `roles`
- `permissions`
- `role_permissions`
- `user_roles`
- `branches`
- `registers`
- `terminals`
- `terminal_credentials`

### Catalogue and inventory

- `products`
- `product_variants`
- `product_barcodes`
- `categories`
- `price_lists`
- `product_prices`
- `external_product_mappings`
- `stock_balances`
- `stock_movements`
- `stock_transfers`
- `stock_adjustments`

Product IDs must be generated and owned by Esisama. WooCommerce product and variation IDs belong in `external_product_mappings`, linked to Esisama product/variant IDs.

### Sales and payments

- `sales`
- `sale_items`
- `sale_discounts`
- `sale_taxes`
- `payments`
- `payment_allocations`
- `refunds`
- `cash_shifts`
- `cash_movements`
- `returns`
- `voids`

A completed sale should be immutable in its financial meaning. Corrections should use explicit void, return, refund or adjustment workflows with audit records rather than silently rewriting historical totals.

### Customers, suppliers and purchasing

- `customers`
- `suppliers`
- `purchase_orders`
- `purchase_order_items`
- `goods_receipts`
- `goods_receipt_items`

### Integrations and synchronisation

- `integrations`
- `integration_credentials` (store secrets securely; never plaintext)
- `external_product_mappings`
- `external_order_mappings`
- `sync_devices`
- `sync_sessions`
- `sync_cursors`
- `sync_operations`
- `sync_conflicts`
- `sync_quarantine`
- `webhook_deliveries`

### Audit and fiscal records

- `audit_events`
- `fiscal_submissions`
- `fiscal_submission_attempts`
- `tax_configurations`

Use explicit versioned database migrations. Avoid relying on ad hoc runtime column checks as the long-term migration strategy.

## 8. Offline-first desktop architecture

The desktop POS must retain local operational capability when the cloud is unavailable.

### Local responsibilities

- Authenticate an authorised terminal/user using a defined offline policy.
- Read cached products, prices and permitted customer data.
- Create and persist sales locally.
- Record tenders and payment status accurately.
- Update local stock projections.
- Print receipts.
- Persist every operation that requires cloud synchronisation in a durable outbox.
- Display clear sync status to the operator.

### Synchronisation principles

- Use stable operation IDs and idempotency keys.
- Use retry with exponential backoff and jitter.
- Distinguish pending, processing, completed, failed and quarantined operations.
- Preserve request/response metadata needed for investigation, while avoiding secrets and unnecessary personal data.
- A manual retry from quarantine must return an operation to a controlled pending state.
- A failed retry must return to quarantine with a recorded reason and attempt history.
- Do not silently discard failed operations.
- Define conflict policies per domain; do not apply one generic last-write-wins rule to all data.
- Sales should be append-oriented and reconciled using unique transaction IDs.
- Catalogue and stock changes require explicit versioning or conflict rules.
- Provide operator-visible indicators for unsynchronised sales and unresolved errors.

### Offline entitlement policy

The desktop may cache a signed entitlement snapshot and last successful verification time. Define an explicit offline grace policy.

- Essential local selling and receipt printing should not unexpectedly stop during a short connectivity outage.
- Cloud-only features may be unavailable offline.
- New tenant provisioning, subscription changes and terminal registration require connectivity.
- Cached entitlement data must be signed and verified.
- Device clock manipulation must not be the only determinant of entitlement validity.
- Revocation and expiry behaviour must be documented and tested.
- The product must never silently delete local sales or business data because a subscription expires.

## 9. Subscription and entitlement design

Esisama should have its own subscription capability initially. Do not build the future Fadron-wide SaaS control plane as part of this project.

### Core concepts

- Plans and plan prices.
- Billing intervals and currencies.
- Trials.
- Subscriptions and subscription lifecycle events.
- Invoices and payment attempts.
- Add-ons and quantities.
- Feature entitlements and usage limits.

### Suggested lifecycle states

- `trialing`
- `active`
- `past_due`
- `grace_period`
- `suspended`
- `cancelled`
- `expired`

Cancellation should not automatically mean immediate termination. A customer may cancel renewal but retain access through the paid period.

### Entitlements

Plans must be data-driven, not hardcoded throughout the codebase. Examples:

- Maximum branches.
- Maximum registered terminals.
- Maximum users.
- Inventory capabilities.
- Advanced reporting.
- WooCommerce integration.
- Multi-branch functionality.

Separate feature flags from quantitative limits. Support add-ons without requiring a full plan upgrade.

### Payment safety

- Verify payments on the server.
- Verify provider webhook signatures.
- Process webhooks idempotently.
- Do not activate subscriptions based on frontend success messages.
- Keep payment, invoice and subscription event histories.
- Abstract payment providers behind a provider interface.
- Evaluate local providers and recurring payment capabilities before selecting a provider.

### Data retention

Subscription expiry or cancellation must not automatically delete tenant data. Define read-only, export and retention policies separately, with clear customer communication.

## 10. API standards

- Use REST APIs with explicit versioning, initially `/api/v1`.
- Publish OpenAPI documentation.
- Use consistent request and response envelopes where appropriate.
- Use standard HTTP status codes.
- Validate all input at API boundaries.
- Return safe, structured error responses with stable error codes.
- Do not expose stack traces, secrets, SQL details or internal infrastructure information.
- Implement pagination, filtering and sorting consistently.
- Use idempotency keys for operations that may be retried, especially sales, payments and external callbacks.
- Apply authentication, tenant authorisation and permission checks server-side.
- Define rate limits for authentication, public endpoints and sensitive operations.
- Keep backward compatibility for supported clients and integrations.

## 11. Security standards

Security is a release requirement, not a later enhancement.

- Use a proven identity/authentication approach; do not invent cryptographic protocols.
- Hash passwords using a modern password-hashing algorithm if credentials are managed locally.
- Use short-lived access tokens and a secure refresh/session strategy.
- Enforce role and permission checks on the backend.
- Enforce tenant isolation on every tenant-owned operation.
- Store secrets in environment-specific secret management, not source control.
- Encrypt sensitive credentials at rest and use TLS in transit.
- Protect against SQL injection, XSS, CSRF where applicable, SSRF and insecure direct object references.
- Validate uploaded files and restrict size/type.
- Keep dependencies patched and scan them in CI.
- Use least-privilege service accounts and database roles.
- Audit privileged actions, authentication events, subscription changes, refunds, voids and stock adjustments.
- Avoid logging passwords, tokens, payment credentials or unnecessary personal information.
- Back up databases and test restoration procedures.
- Establish a security incident and credential-rotation procedure.

## 12. Ghana-specific tax and fiscalisation

Ghana is the initial market, but tax and fiscal rules must not be scattered through the sales code.

- Represent tax rates and tax treatments as effective-dated configuration.
- Keep jurisdiction-specific calculations in a dedicated tax/fiscalisation module.
- Record the tax calculation inputs and results used for each transaction.
- Preserve historical tax results when rates change.
- Keep fiscal submission status, payload references, responses and retry history.
- Make fiscal submissions idempotent where the external authority's interface permits.
- Do not claim regulatory compliance until the implementation has been tested against current official GRA specifications, credentials and approved test procedures.
- Confirm current rates and legal requirements with authoritative sources before release.

## 13. Engineering standards and coding practices

**Non-negotiable principle:**

> Esisama must be built as a maintainable, scalable and extensible software product. Every implementation decision must consider long-term maintainability, performance, security, reliability and ease of extension. Short-term convenience must not compromise architectural integrity. Code must be readable, testable, modular and consistently structured so another qualified developer can understand, maintain and extend it without depending on the original author's knowledge.

### General coding practices

- Use consistent naming conventions and project formatting.
- Keep functions and classes focused on one responsibility.
- Prefer composition and explicit dependencies over hidden global state.
- Avoid duplicated business logic.
- Avoid premature abstraction and unnecessary design patterns.
- Do not introduce circular dependencies between modules.
- Keep business rules out of UI components and infrastructure adapters.
- Use meaningful names and explain non-obvious decisions.
- Remove dead code, unused dependencies and temporary debugging output.
- Do not suppress type or lint errors without a documented reason.

### Python and FastAPI

- Use type hints throughout application code.
- Enable strict or appropriately rigorous static type checking.
- Use Pydantic models for external request/response validation.
- Use SQLAlchemy 2.x patterns consistently.
- Keep route handlers thin; put business logic in application/domain services.
- Use explicit transaction boundaries.
- Do not perform blocking I/O in asynchronous request handlers.
- Use dependency injection for database sessions and external clients.
- Keep configuration centralised and validate it at startup.
- Do not use broad exception handling that hides failures.

### Vue and TypeScript

- Use Vue 3 Composition API and `<script setup>` consistently.
- Enable TypeScript strict mode.
- Keep components focused and avoid embedding domain workflows in large components.
- Use Pinia for client/application state.
- Use a server-state library or a documented equivalent for API caching and request lifecycle.
- Centralise API clients and error handling.
- Avoid `any`; use explicit types and runtime validation where data crosses trust boundaries.
- Keep shared design tokens and accessible reusable components.
- Enforce route permissions in the UI for usability, but always enforce them in the backend for security.

### Electron and desktop

- Keep `contextIsolation` enabled and `nodeIntegration` disabled.
- Expose a narrow, validated preload API.
- Validate IPC inputs and authorise sensitive operations.
- Keep secrets out of renderer processes.
- Restrict navigation and remote content loading.
- Protect local database files and backups.
- Test packaging, updates, printing and device access on supported Windows environments.

### Database practices

- Use Alembic migrations for backend schema changes.
- Migrations must be reviewed, repeatable and tested against realistic data.
- Avoid destructive migrations without a documented backup and rollback/recovery plan.
- Add indexes based on query patterns and measured performance.
- Use foreign keys and constraints to protect data integrity.
- Use decimal/numeric types for monetary values; do not use binary floating point for money.
- Store timestamps consistently in UTC and convert for display.
- Define deletion, retention and archival policies.
- Test concurrency and transaction behaviour for sales, payments and stock.

## 14. Testing and quality assurance

A feature is not complete merely because it works in a developer's environment.

### Required testing levels

1. **Unit tests:** Domain rules, calculations, validation and utility behaviour.
2. **Integration tests:** Database transactions, repositories, API endpoints and external adapters.
3. **Contract tests:** API schemas and integration request/response compatibility.
4. **End-to-end tests:** Critical user workflows.
5. **Offline tests:** Disconnect/reconnect, outbox durability, retry, conflict and recovery behaviour.
6. **Security tests:** Tenant isolation, permission boundaries and input validation.
7. **Migration tests:** Upgrade from supported existing database versions.
8. **Desktop tests:** Packaging, startup, printing, scanner input and local persistence.

### Critical workflows requiring automated coverage

- Complete a sale while online.
- Complete a sale while offline.
- Prevent duplicate sale creation after retry.
- Synchronise queued sales after reconnection.
- Quarantine repeatedly failing operations.
- Retry quarantined operations and preserve attempt history.
- Apply stock movements consistently.
- Process partial and full refunds.
- Prevent unauthorised cross-tenant access.
- Enforce branch, terminal and user entitlements.
- Handle expired or unavailable subscription verification without data loss.
- Process external webhook retries idempotently.

### CI quality gates

Pull requests should run, as applicable:

- Formatting checks.
- Linting.
- Static type checking.
- Unit and integration tests.
- Frontend build.
- Backend build/import checks.
- Dependency/security scanning.
- Migration validation.

Do not merge changes that fail required checks or introduce unresolved critical defects.

## 15. Code review and definition of done

Every material change should be reviewed before merging into the main branch.

Before the first customer pilot, assess security, testing and observability against the launch-stage requirements in §27. Target-state requirements apply as the product and its operational capability mature; they must not be treated as prerequisites for the first pilot unless a specific risk or regulatory obligation makes them necessary.

A change is complete only when:

- Requirements and acceptance criteria are met.
- Code follows the engineering standards.
- Relevant tests are added or updated.
- Type checks, linting and builds pass.
- Security and tenant boundaries are considered.
- Database migrations are included and tested where needed.
- API and user-facing documentation are updated.
- Error handling and observability are adequate.
- No known critical regression remains.
- The change is compatible with supported desktop clients and existing data, or a migration plan is provided.

Avoid oversized pull requests. Separate refactoring from behaviour changes where practical.

## 16. Documentation and architecture decisions

Maintain:

- Root README with product overview and development setup.
- Module-level README files where they add value.
- API documentation generated from OpenAPI.
- Database ERD and data dictionary.
- Synchronisation protocol documentation.
- Deployment and operations runbooks.
- Backup and restore procedures.
- Security and threat-model notes.
- QA plans and release notes.
- Architecture Decision Records (ADRs).

ADRs should record significant decisions, context, alternatives, consequences and date. Examples include tenancy strategy, offline conflict policy, authentication design and fiscalisation integration.

## 17. Observability and operations

- Use structured logs with correlation/request IDs.
- Include tenant, branch and terminal identifiers only where safe and appropriate.
- Never log credentials, tokens or sensitive payment data.
- Monitor API availability, latency and error rates.
- Monitor background job queues and failures.
- Monitor sync backlog, retry counts and quarantine volume.
- Monitor database health, connection pools and storage.
- Alert on repeated fiscalisation failures and payment webhook processing failures.
- Provide health and readiness endpoints.
- Maintain tested backups and restoration runbooks.

## 18. Performance and scalability

Design for growth without prematurely distributing the system.

- Establish query and API performance baselines.
- Add indexes based on actual access patterns.
- Paginate large datasets.
- Avoid N+1 queries.
- Use background jobs for work that should not block user requests.
- Use caching only where it has a clear invalidation strategy.
- Keep reporting workloads from degrading transaction processing.
- Consider read models or materialised views when reporting volume justifies them.
- Load-test critical sales, sync and inventory workflows.
- Keep modules separable so high-load domains can be extracted later if evidence warrants it.

## 19. Existing repository evolution and migration policy

The current Esisama/WooPOS repository contains valuable functionality, including the Electron shell, SQLite persistence, outbox worker, WooCommerce connector, tax engine, barcode scanning, receipt printing and tests.

These capabilities should be assessed and preserved where sound.

### Migration rules

- Do not perform a blind global rename of `woopos` identifiers.
- Public product branding may change to Esisama before internal identifiers are migrated.
- Inventory all uses of old package names, environment variables, database tables, API routes, plugin slugs, installer IDs and stored configuration.
- Preserve compatibility for existing installations and integrations.
- Use staged migrations and compatibility aliases where required.
- Back up and test customer data migrations.
- Keep `main` stable; use focused feature or architecture branches.
- Avoid combining large branding changes, database redesign and behavioural changes in one unreviewable change.

### First architecture review tasks

1. Audit current modules and dependencies.
2. Identify WooCommerce-specific assumptions in the domain model.
3. Identify product identity and external ID dependencies.
4. Map current sale, stock, payment and outbox transaction boundaries.
5. Review tenant, branch, register and terminal concepts.
6. Review authentication and offline authorisation.
7. Document the current sync protocol and conflict behaviour.
8. Identify functionality that can be retained unchanged.
9. Produce a target ERD and migration plan.
10. Create an implementation backlog ordered by dependency and risk.

## 20. Revised delivery phases

Synchronisation, fiscal requirements, record identity, receipt numbering and cross-language calculation consistency must be investigated in Phase 1 because they influence the sales, inventory and payment schemas. Their full implementation follows later, but their design must not be deferred.

### Phase 1 — Architecture foundation and repository audit

Start with a focused audit of the current repository and the first ADR: synchronisation protocol and entity ownership. Run official Ghana tax/fiscalisation requirements research in parallel; do not treat assumptions or third-party summaries as regulatory confirmation.

- Approve this specification and establish the ADR process.
- Audit the existing repository, modules, dependencies and working functionality.
- Produce current-state and target-state architecture diagrams.
- Define synchronisation protocol, entity ownership, inbox/outbox responsibilities and conflict handling.
- Decide offline record ID generation and receipt/invoice numbering.
- Research current GRA fiscal requirements, including offline sales and receipt obligations.
- Define tax, pricing and discount consistency between TypeScript and Python.
- Decide the stock movement ledger and initial overselling policy.
- Define Mobile Money tender and reconciliation requirements.
- Define offline cashier authentication and entitlement grace policy.
- Define minimum supported desktop version and API compatibility policy.
- Establish CI quality gates.

**Exit criteria:** Decisions affecting sales, tax, receipts, inventory and synchronisation schemas are documented before those schemas are treated as stable.

### Phase 2 — Identity, tenancy, branches and terminals

- User identity and authentication.
- Tenant registration and membership.
- Roles and permissions.
- Branch, register and terminal model.
- Terminal registration and secure credentials.
- Offline cashier authentication and PIN switching policy.
- Tenant isolation tests.
- Initial signed entitlement snapshot format.

### Phase 3 — MVP retail domain and transactions

- Native product and variant identities.
- Barcode and pricing model.
- Catalogue versioning.
- Inventory movement ledger and derived stock balances.
- Sales and sale items.
- Discounts, tax calculation records and rounding rules.
- Payments and tender states.
- Shifts and cash management.
- Returns, refunds and voids.
- Receipt/invoice numbering based on Phase 1 research.
- Transactional consistency and audit history.

Build these domains to the approved synchronisation and fiscalisation contracts from the beginning.

### Phase 4 — Synchronisation and Mobile Money reconciliation

- Device registration and sync protocol.
- Durable outbox and cloud inbox/downstream change feed.
- Idempotency and duplicate prevention.
- Versioned messages and client compatibility handling.
- Catalogue bootstrap and incremental updates.
- Conflict handling and stock reconciliation.
- Retry, quarantine and manual recovery.
- Mobile Money confirmation, timeout, failure and reversal workflows.
- Reconnection, interrupted-write and power-loss recovery tests.

### Phase 5 — Fiscalisation, manual billing and first paying customers

- Implement fiscalisation according to verified official requirements.
- Complete required receipt and invoice behaviour.
- Provide manual subscription administration and prepaid billing.
- Record Mobile Money subscription payments and reconcile them before extending entitlements.
- Issue signed entitlement snapshots to terminals.
- Complete MVP operational and support runbooks.
- Pilot with a small number of retailers under an agreed support process.


#### Pilot duration and exit criteria

Run each retailer pilot for **4–6 weeks of live trading**, with the exact dates and support arrangements agreed before onboarding. A pilot is eligible to exit only when the following evidence has been reviewed:

- **Sales integrity:** zero lost sales and zero duplicate sales or tenders attributable to Esisama.
- **Payment integrity:** every Mobile Money tender is reconciled or has a documented, investigated explanation; pending and reversed states are handled correctly.
- **Reporting consistency:** daily sales, tender and tax summaries reconcile between terminal records and the cloud records, with all variances explained.
- **Recovery:** successful completion of a documented power-interruption recovery test, including preservation of locally committed sales and safe resumption of synchronisation.
- **Operational support:** support requests and incidents remain within a support-volume threshold agreed with the pilot retailer before the pilot begins.
- **Defect status:** no open critical defects at pilot exit; high-severity defects have an agreed resolution or mitigation accepted by the product owner.

Record baseline figures, incidents, test evidence, reconciliation results and retailer feedback. A pilot must not be declared successful solely because the application remained available; financial integrity and recoverability are the primary exit conditions.

The first paying customers should not be delayed until automated recurring billing is complete.

### Phase 6 — Automated subscriptions and entitlements

- Self-service plan selection and subscription management.
- Automated payment provider integration where commercially justified.
- Subscription lifecycle and grace-period automation.
- Add-ons and configurable usage limits.
- Billing, invoices, payment verification and audit history.

For the Ghana launch, prepaid periods and manual Mobile Money renewal are first-class paths. Do not assume recurring card billing is the only renewal method.

### Phase 7 — Extended retail domain and integrations

- Purchasing and goods receiving.
- Supplier management.
- Multi-branch stock transfers.
- Loyalty capabilities.
- WooCommerce connector as an optional adapter.
- Additional integrations based on customer demand.
- Advanced reporting.
- Multi-price-list promotional pricing (offline-safe scheduled activation/expiry) and promotions campaign engine (see `_docs/next-sprint-promotions-and-pricing.md`).

### Phase 8 — Production hardening and expansion

- Performance and load testing.
- Security review and remediation.
- Backup and restore testing.
- Monitoring and alerting maturity.
- Hardware compatibility certification.
- Release, update and support procedures.
- Additional market and jurisdiction readiness.

Phases may overlap where dependencies permit, but Phase 1 schema-affecting decisions must be settled before dependent implementation is treated as final.

## 21. Decisions requiring explicit validation

The following are recommendations, not claims that implementation is already complete:

- Exact Ghana tax rates and fiscalisation requirements must be checked against current official sources.
- Payment provider selection requires a commercial and technical assessment.
- Authentication provider selection and configuration require a security review.
- Offline grace duration and revocation policy require a product decision.
- Stock conflict rules need domain-specific acceptance criteria.
- Subscription pricing and limits require market validation.
- Data retention and privacy obligations require legal and operational review.
- Supported Windows versions, printers and barcode scanners need a formal hardware compatibility matrix.

## 22. Architecture Decision Records to complete first

The following ADRs must be written and reviewed during Phase 1. Each ADR should record context, decision, alternatives, consequences, operational implications and test requirements.

1. **Synchronisation protocol and entity ownership:** Define the source of truth for each entity, device-to-cloud outbox, cloud-to-device inbox/change feed, ordering, acknowledgements, retries and conflict handling.
2. **Record ID generation:** Use client-generated, globally unique, time-sortable IDs for records created offline (UUIDv7 or an equivalent strategy). IDs remain Esisama-owned even when generated on a terminal. Define collision handling and server validation.
3. **Stock model and overselling policy:** Make the stock movement ledger authoritative; treat stock balances as derived projections. Define simultaneous offline sales, negative stock and reconciliation.
4. **Tax, pricing and discount consistency:** Define calculation authority, input/output records, line-versus-total rounding, pesewa precision and cross-language test vectors.
5. **Receipt and invoice numbering:** Establish numbering rules, per-terminal sequences if required, gaps, voids, offline operation, receipt fields and fiscal references based on verified requirements.
6. **Mobile Money tender lifecycle:** Define pending, confirmed, failed, timed-out and reversed states, reconciliation, duplicate callbacks and whether goods may be released before confirmation.
7. **Offline authentication and entitlement grace:** Define cached cashier credentials, PIN switching, staff deactivation while offline, signed entitlement snapshots and acceptable grace policy.
8. **Desktop and API compatibility:** Define minimum supported desktop client version, API compatibility window, message schema versioning and handling of old terminals with queued operations. Also define installer/update signing with a trusted code-signing certificate, secure protection of signing keys, pilot and stable release channels, staged rollout, update eligibility checks, backup and rollback behaviour. Updates must not be applied while a register has an open shift or unsynchronised sales. Back up local SQLite data before schema migration; if an update or migration fails, preserve recoverable data and provide a tested rollback/recovery path.


### ADR ownership and review

Assign named people and target dates in the delivery plan before implementation begins. Until those assignments are confirmed, use the role assignments below; do not infer individual ownership.

| ADR | Accountable author | Required reviewer(s) |
|---|---|---|
| ADR 1 — Synchronisation protocol and entity ownership | Architecture Owner | Backend Reviewer, Desktop Reviewer, QA Reviewer |
| ADR 2 — Record ID generation | Backend Reviewer | Architecture Owner, Desktop Reviewer |
| ADR 3 — Stock model and overselling policy | Product/Domain Owner | Backend Reviewer, QA Reviewer |
| ADR 4 — Tax, pricing and discount consistency | Backend Reviewer | Desktop Reviewer, QA Reviewer |
| ADR 5 — Receipt and invoice numbering | Product/Domain Owner | Backend Reviewer, QA Reviewer |
| ADR 6 — Mobile Money tender lifecycle | Backend Reviewer | Product/Domain Owner, QA Reviewer |
| ADR 7 — Offline authentication and entitlement grace | Architecture Owner | Backend Reviewer, Desktop Reviewer, Security Reviewer |
| ADR 8 — Desktop and API compatibility | Desktop Reviewer | Architecture Owner, Backend Reviewer, QA Reviewer |

The Architecture Owner is responsible for ensuring decisions are consistent across ADRs. The Product/Domain Owner validates operational and commercial rules. The QA Reviewer confirms that decisions have observable acceptance criteria and test coverage. Actual names, availability and dates belong in the delivery plan.

## 23. MVP definition and commercial boundary

The first commercial MVP should be deliberately narrow and usable by a real Ghanaian retailer.

### MVP deployment scope

- One tenant.
- One branch.
- One or two terminals.

### MVP capabilities

- Native product catalogue with variants, barcodes and prices.
- Catalogue managed through the web application and synchronised to terminals.
- Offline sales.
- Cash and Mobile Money tenders; Mobile Money remains pending until provider confirmation.
- Receipt printing.
- Cashier shifts and cash-up.
- Returns and voids with audit records.
- Reliable sale synchronisation to the cloud.
- Visible sync status, retries and quarantine.
- Basic stock tracking through the movement ledger.
- Daily sales, tender and tax summary.
- Tax and fiscal behaviour implemented according to verified current requirements.
- Manual prepaid subscription administration, including Mobile Money payment recording and signed terminal entitlement snapshots.

### Explicitly deferred from the first MVP

- Purchasing and goods receiving.
- Supplier management.
- Loyalty programmes.
- Multi-branch stock transfers.
- Advanced reporting.
- Automated recurring billing.
- WooCommerce connector unless an identified launch customer requires it.
- Branch/promo price lists, offline-safe scheduled promotional pricing, and automated promotion campaigns (scheduled for next sprint; see `_docs/next-sprint-promotions-and-pricing.md`).

The MVP boundary is a delivery and commercial prioritisation tool, not a permanent product limitation.

## 24. Cross-language business calculation consistency

The desktop application uses TypeScript while the cloud backend uses Python. Business calculations that must agree include product pricing, discounts, tax, rounding, sale totals and tender reconciliation.

The initial strategy is to maintain equivalent implementations with a shared, language-neutral JSON test-vector suite.

Each vector should contain:
- Input basket and quantities.
- Product prices and applicable price rules.
- Discount inputs.
- Effective-dated tax configuration.
- Expected line amounts, taxable bases, tax amounts, rounding results and final total.

The same vectors must run in Vitest and Pytest in CI. Changes to calculation rules must include new or updated vectors. A discrepancy must fail CI.

For completed offline sales, the terminal records the calculation inputs and outputs used at the time of sale. The backend independently verifies the result against the applicable configuration and records discrepancies for investigation. It must not silently rewrite a completed sale.

The rounding policy must explicitly decide whether rounding occurs per line or at order level and at which calculation step. Sharing TypeScript types does not solve cross-language calculation consistency.

## 25. Ghanaian retail operating requirements

### Mobile Money

Model Mobile Money as an asynchronous tender. At minimum, support `pending`, `confirmed`, `failed`, `timed_out` and `reversed` states, with provider references and reconciliation history.

A timeout is not proof of payment failure. The system must support later confirmation and reconciliation without creating duplicate tenders. Offline terminals cannot confirm a live Mobile Money payment; the cashier workflow must make this limitation clear. The product must define whether goods may be released before confirmation.

### Power interruption and recovery

Power loss is an expected operating condition. Test:
- SQLite recovery after interrupted writes.
- Durability of completed sales and outbox records.
- Recovery during an outbox operation.
- Restart during printing.
- Printer reconnection and retry.
- Local backup and restore.
- Terminal replacement and restoration of unsynchronised work where feasible.

### Receipt and invoice numbering

Treat numbering as a cross-cutting domain concern involving fiscalisation, audit, synchronisation and customer receipts. Base its rules on verified legal and provider requirements. Define offline numbering, gaps, voids, failed fiscal submissions and terminal replacement.

### Data protection

Before commercial launch, review applicable Ghanaian data protection obligations, including the Data Protection Act and Data Protection Commission registration or other obligations that apply to the operator and product. Define data minimisation, retention, access, export, deletion and incident response procedures. Obtain appropriate legal advice where necessary.

### Hardware compatibility

The initial compatibility matrix should cover:
- Supported Windows versions.
- ESC/POS printer models and connection types.
- 58 mm and 80 mm receipt paper.
- Cash drawer kick through supported receipt printers.
- USB and Bluetooth barcode scanners.
- Keyboard-wedge scanner input and focus handling.
- Printer disconnection, reconnection and retry behaviour.

## 26. Desktop framework decision (authoritative)

**Electron is the selected and approved desktop framework for Esisama.**

This is the single authoritative record of the framework decision. It is based on the existing working implementation and the preference to preserve proven functionality rather than introduce an unnecessary framework migration during current product development.

- Continue with Electron for the desktop POS.
- Retain and improve the existing Electron shell, preload and IPC architecture.
- Keep `contextIsolation` enabled, `nodeIntegration` disabled and the renderer isolated from privileged Node APIs.
- Expose only narrow, validated IPC operations.
- Keep local persistence, synchronisation and hardware access behind controlled main-process or native integration boundaries.
- Test SQLite durability, barcode input, ESC/POS printing, cash drawer operation, power-loss recovery, packaging and updates on supported Windows versions.
- Do not migrate to Tauri as part of the current roadmap.
- Reconsider another desktop framework only if measured technical or commercial problems justify migration and a proof of concept demonstrates equivalent or better hardware and operational support.

Electron is the selected framework; this does not remove the requirement to keep the application secure, resource-conscious and maintainable.

## 27. Launch-stage versus target-state engineering requirements

Engineering standards remain mandatory, but implementation should distinguish launch-critical controls from capabilities that can mature after the first release.

### Required before a customer pilot

- Tenant isolation and server-side authorisation.
- Secure Electron configuration and validated IPC.
- Durable local sales and outbox persistence.
- Database migrations and tested recovery.
- Idempotency for sales and payment operations.
- Audit history for critical financial and stock actions.
- Core automated tests and CI build/type/test gates.
- Secure secret handling and TLS.
- Verified tax/fiscal requirements applicable to the pilot.
- Basic structured logs, error reporting and service uptime monitoring.
- Tested backup and restore procedure.

### Required before broad production scale

- Mature metrics, dashboards and alerting.
- Load and resilience testing at expected scale.
- Formal security assessment and remediation.
- Expanded disaster recovery objectives and exercises.
- Advanced observability and operational analytics.
- More extensive automated compatibility and upgrade testing.

Hosted error tracking and uptime monitoring may be used initially. Self-hosted Prometheus and Grafana should be introduced when the operational need justifies their maintenance burden; they are not a prerequisite for the first pilot.

## 28. Definition of architectural success

Esisama's architecture is successful when:

- A business can use Esisama without WooCommerce.
- A tenant's data is isolated from every other tenant.
- A tenant can operate multiple branches and terminals.
- A terminal can complete essential sales offline and synchronise safely later.
- Retried operations do not create duplicate sales or payments.
- Product, stock, sales and payment records remain auditable.
- Subscription restrictions are enforced without destroying customer data.
- New integrations can be added without rewriting the core retail domain.
- Developers can add features without creating uncontrolled coupling.
- Automated tests and CI provide reliable evidence that changes have not broken existing workflows.
- The system can grow from an initial Ghanaian retail deployment without requiring an avoidable architectural rewrite.

---

## Appendix A — Engineering rule

**No feature is considered complete simply because it works.** It must also meet Esisama's coding standards, testing requirements, documentation expectations, security requirements and architectural principles.

## Appendix B — Scope boundary

This document covers Esisama only. The desktop framework decision is recorded in §26.

A future central Fadron SaaS control plane for managing multiple Fadron products, including the School Management System, is explicitly deferred. Esisama should keep clean integration boundaries so that a future shared platform can be adopted without making that future platform a dependency for the initial POS product.
