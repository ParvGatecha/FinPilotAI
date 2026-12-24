# FinPilot AI — System Architecture

## 1. Architectural Style: Modular Monolith

FinPilot AI is structured as a **modular monolith** to provide strong domain boundaries, transactional integrity across financial workflows, and low operational overhead in early growth, while preserving clean module seams for future service extraction.

### Repository Layout

```text
frontend/        -> Next.js App Router UI, feature modules, API client, Playwright E2E
backend/         -> FastAPI application, core infrastructure, 12 domain modules, Alembic
tally-agent/     -> Standalone edge connector for local accounting ERP (Tally) sync
infrastructure/  -> Dockerfiles, Compose dev stack, DB init, Render/Vercel deployment specs
docs/            -> Architecture & engineering standards
```

### Strict Separation of Concerns

1. **Frontend (`frontend/`)**: Presentation, client-side validation (Zod + React Hook Form), server-state caching (React Query), and route protection. No business rules or ledger math live in the browser.
2. **Backend (`backend/app/`)**:
   - `core/`: Configuration, database session management, structured JSON logging, centralized exception handlers, RBAC guards, tenant context, idempotency helpers, deterministic decimal utilities.
   - `modules/<domain>/`: Self-contained vertical slices (`router.py`, `schemas.py`, `models.py`, `service.py`, `repository.py`). Modules interact through explicit service interfaces and domain events rather than cross-reaching into another module's internal tables.
   - `integrations/` & `tally-agent/`: External system adapters isolated behind domain ports so third-party schemas (Tally XML, OCR output, Supabase Storage) never leak into core accounting entities.

---

## 2. Core Architectural Invariants

### Multi-Tenancy (`organizations`)
- Every business record belongs to an `organization_id` (`UUID`, indexed, non-null, foreign-keyed to `organizations.id`).
- Shared base mixin `TenantScopedMixin` enforces `organization_id` on all tenant-owned SQLAlchemy models.
- Every API request resolves a `TenantContext` from verified auth claims and organization membership before reaching domain services.

### Role-Based Access Control (`authentication`, `users`, `organizations`)
- Supabase Auth issues JWTs verified by the backend `authentication` layer.
- `OrganizationMembership` maps users to organizations with explicit roles:
  - `owner`: Full organizational & billing control.
  - `admin`: User/role management, integrations, configuration.
  - `accountant`: Prepare vouchers, reconciliations, invoices, tax filings (cannot self-approve restricted postings).
  - `approver`: Review and approve/reject financial postings.
  - `viewer`: Read-only access to dashboards and reports.

### Deterministic Financial Calculations
- Floating-point arithmetic (`float`) is strictly prohibited for monetary quantities, tax rates, and quantities.
- All monetary columns use SQL `NUMERIC(18, 4)` and Python `decimal.Decimal` with explicit rounding rules (`ROUND_HALF_UP` / `ROUND_HALF_EVEN` per accounting policy).

### Human-in-the-Loop Financial Approvals (`approvals`, `workflows`)
- Automated OCR extraction, reconciliation matches, and AI suggestions create *draft* or *pending_approval* state records.
- No financial posting mutates posted general ledger balances without an associated `ApprovalRequest` transitioning through explicit approval state (`pending` -> `approved` | `rejected`).

### Idempotency for Financial Operations
- Mutating financial endpoints accept an `Idempotency-Key` header scoped per `(organization_id, endpoint, idempotency_key)` in `idempotency_records`.
- Replayed requests with matching payload hash return the stored response without re-executing ledger or approval mutations; payload mismatches fail with HTTP `409 Conflict`.

### Comprehensive Audit Logging (`audit`)
- All security-sensitive and financial mutations emit immutable `AuditLog` entries capturing `organization_id`, `actor_user_id`, `action`, `resource_type`, `resource_id`, `request_id`, `before_state`, `after_state`, and UTC timestamp.

### Centralized Error Handling & Structured Logging
- Every request is assigned a correlation `X-Request-ID`.
- Logs are emitted as structured JSON (`timestamp`, `level`, `logger`, `message`, `request_id`, `organization_id`, `user_id`) with automatic secret redaction.
- All domain, validation, and unhandled exceptions pass through FastAPI global exception handlers returning a uniform `ErrorResponse` envelope (`code`, `message`, `details`, `request_id`).

---

## 3. Domain Modules

### Backend Modules (`backend/app/modules/`)
| Module | Responsibility |
| --- | --- |
| `authentication` | JWT verification, session context, auth dependency injection |
| `organizations` | Tenant lifecycle, fiscal settings, organization metadata |
| `users` | User profiles, organization memberships, RBAC role assignments |
| `accounting` | Chart of accounts, journals, ledgers, GST/TDS posting rules |
| `documents` | Document ingestion, Supabase Storage metadata, PyMuPDF/PaddleOCR/OpenCV/ezdxf pipelines |
| `integrations` | External ERP connectors, Tally Agent sync endpoints, webhook verification |
| `workflows` | Configurable multi-step automation & routing rules |
| `approvals` | Human-in-the-loop approval queues, sign-off policies |
| `reconciliation` | Bank, GSTR-2B, and vendor statement matching |
| `notifications` | Email/in-app alerts for approvals, exceptions, and filings |
| `reporting` | Trial balance, P&L, balance sheet, GST/TDS summaries (Pandas/OpenPyXL) |
| `audit` | Immutable audit trail queries and compliance exports |

### Frontend Modules (`frontend/src/modules/`)
`dashboard`, `invoices`, `purchases`, `sales`, `reconciliation`, `work-orders`, `payroll`, `gst`, `tds`, `material-indent`, `approvals`, `settings`.

---

## 4. Infrastructure & Deployment Topology

| Component | Local Dev | Production Target |
| --- | --- | --- |
| Frontend | Next.js dev server (`:3000`) | Vercel |
| Backend API | Uvicorn / FastAPI (`:8000`) | Render Web Service (Docker) |
| Database | Docker PostgreSQL 16 (or SQLite for unit tests) | Supabase PostgreSQL |
| Auth & Object Storage | Supabase Auth / Local / Supabase Project | Supabase Auth & Storage |
| ERP Sync | `tally-agent` local process | Customer Windows Host |
