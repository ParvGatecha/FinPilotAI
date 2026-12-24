# FinPilot AI — Deployment, Operations & Free-Tier Hosting Runbook

This guide documents production deployment for **FinPilot AI** across low-cost / free-tier cloud infrastructure (**Vercel + Render + Supabase**) as well as portable **Docker VPS** hosting.

---

## 1. Architecture & Security Boundaries

```
  [Browser] ──HTTPS──▶ [Vercel: Next.js Frontend]
                           │
                           │ REST + Bearer JWT + X-Organization-ID
                           ▼
                       [Render: FastAPI Backend]
                           ├──▶ [Supabase PostgreSQL (Transaction Pooler :6543 + RLS)]
                           ├──▶ [Supabase Auth (GoTrue JWT Verification)]
                           ├──▶ [Supabase Storage (Private Bucket: finpilot-documents)]
                           └──▶ [Sentry / Webhook Alerting]

  [Customer Windows PC: TallyPrime (localhost:9000)]
         ▲
         │ Outbound HTTPS polling only (zero public inbound Tally ports)
  [FinPilot Tally Agent] ──POST /heartbeat, /commands/next, /result──▶ [Render Backend]
```

**Core Safety Rules Enforced in Code**:
- **Zero ephemeral disk persistence in production**: `backend/app/core/storage.py` enforces `SupabaseStorageClient` in `production` (and fails deployment checks if local filesystem storage is left active without `ALLOW_LOCAL_STORAGE_VOLUME=true` for Docker volumes).
- **Zero frontend service-role leakage**: `SUPABASE_SERVICE_ROLE_KEY` and `DATABASE_URL` exist exclusively in the backend runtime. Frontend uses only `NEXT_PUBLIC_*` public configuration.
- **Tally stays private**: TallyPrime runs on the customer's private workstation/LAN; the lightweight `tally-agent` polls the Render backend outbound over TLS using a scoped hashed agent token.
- **Idempotent financial jobs**: Tally voucher creation, checker postings, and workflow executions enforce `Idempotency-Key` uniqueness before dispatching.

---

## 2. Step-by-Step Low-Cost Cloud Deployment

### Step A — Supabase Setup (Database, Auth & Storage)
1. Create a Supabase project (Free Tier: 500 MB Postgres, 1 GB Storage, 50,000 MAUs).
2. In **Authentication -> URL Configuration**, set **Site URL** to your Vercel domain (e.g. `https://finpilot-ai.vercel.app`) and add `https://*.vercel.app/**` if using preview branches.
3. In **Project Settings -> Database**, copy the **Transaction Pooler** URI (`port 6543`, `?sslmode=require`). Append `+psycopg` or leave `postgresql://...` (FinPilot auto-normalizes `postgres://` and `postgresql://` to `postgresql+psycopg://` and enables `NullPool` with `prepare_threshold=None` for port `6543`).
4. In **Project Settings -> API**, copy:
   - `SUPABASE_URL`
   - `SUPABASE_ANON_KEY`
   - `SUPABASE_SERVICE_ROLE_KEY` *(Backend ONLY — never put in Vercel)*
   - `SUPABASE_JWT_SECRET`
5. Run [`infrastructure/supabase/storage_policies.sql`](../infrastructure/supabase/storage_policies.sql) in the **Supabase SQL Editor** to create the private `finpilot-documents` bucket (`public = false`, 20 MB per-object limit) and tenant folder policies.

### Step B — GitHub CI Verification
Push to `main`. [`.github/workflows/ci-deploy.yml`](../.github/workflows/ci-deploy.yml) automatically validates:
- Backend `ruff check`, `ruff format --check`, `mypy app`, `alembic upgrade head`, and `pytest -q`.
- Frontend `prettier --check`, `tsc --noEmit`, `eslint .`, `node --test`, and `next build`.

### Step C — Backend Deployment on Render
1. Connect your GitHub repository in Render using [`render.yaml`](../render.yaml) (Blueprint deploy).
2. Set all secret variables (`sync: false`) in Render Dashboard from [`backend/.env.production.example`](../backend/.env.production.example):
   - `DATABASE_URL` (Supabase Transaction Pooler port `6543`)
   - `CORS_ORIGINS=["https://your-app.vercel.app"]`
   - `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET`
   - `SENTRY_DSN` (or `ERROR_WEBHOOK_URL`)
3. Render automatically runs the pre-deploy command before swapping traffic:
   ```bash
   alembic upgrade head && python -m app.core.deployment_check
   ```
4. Render starts the service with 1 worker (optimal for Free Tier 512 MB RAM):
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
   ```

### Step D — Frontend Deployment on Vercel
1. Import the GitHub repository in Vercel and set **Root Directory** to `frontend`.
2. Framework preset: **Next.js** ([`frontend/vercel.json`](../frontend/vercel.json) supplies strict security headers `X-Frame-Options`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`).
3. Configure environment variables from [`frontend/.env.production.example`](../frontend/.env.production.example) (`NEXT_PUBLIC_API_URL` pointing to your Render HTTPS URL).
4. Deploy. Verify `CORS_ORIGINS` on Render includes the exact assigned `https://<project>.vercel.app` URL.

### Step E — Portable Docker VPS Migration (Alternative / Future Scale-Up)
1. Copy `.env` values from [`backend/.env.production.example`](../backend/.env.production.example) and [`frontend/.env.production.example`](../frontend/.env.production.example) into `infrastructure/.env` (never use sample passwords — Docker Compose fails cleanly if required variables are unset).
2. Build and launch behind your VPS TLS reverse proxy (Nginx / Caddy):
   ```bash
   docker compose -f infrastructure/docker-compose.prod.yml --env-file infrastructure/.env up -d --build
   ```

---

## 3. Environment Variable Reference

### Backend (`Render` / `backend/.env.production.example`)
| Variable | Secret? | Required (Prod) | Purpose |
|---|---|---|---|
| `ENVIRONMENT` | No | Yes | Set to `production` (disables Swagger docs, demo seeding, debug mode) |
| `DEBUG` | No | Yes | Must be `false` in production |
| `LOG_LEVEL` | No | Yes | `INFO` (structured JSON output to stdout with token redaction) |
| `DATABASE_URL` | **Yes** | Yes | Supabase PostgreSQL URI (`:6543/postgres?sslmode=require`) |
| `DB_USE_NULL_POOL` | No | Yes | `true` for PgBouncer transaction pooler (`:6543`) |
| `DB_STATEMENT_TIMEOUT_MS` | No | No | Query timeout guard (default `15000` ms) |
| `CORS_ORIGINS` | No | Yes | JSON array of allowed HTTPS frontend URLs (no `*`) |
| `SUPABASE_URL` | No | Yes | `https://<ref>.supabase.co` |
| `SUPABASE_ANON_KEY` | No | Yes | Public Supabase client key used during auth proxy |
| `SUPABASE_SERVICE_ROLE_KEY` | **Yes** | Yes | Backend-only secret for Supabase Storage object access |
| `SUPABASE_JWT_SECRET` | **Yes** | Yes | HS256 secret verifying user bearer tokens |
| `SUPABASE_STORAGE_BUCKET` | No | Yes | Private storage bucket name (`finpilot-documents`) |
| `STORAGE_BACKEND` | No | Yes | `supabase` (blocks ephemeral local filesystem in prod) |
| `ALLOW_LOCAL_STORAGE_VOLUME` | No | VPS only | Set `true` only if mounting a persistent Docker volume on VPS |
| `SENTRY_DSN` | **Yes** | Yes* | Sentry error envelope endpoint (*or set `ERROR_WEBHOOK_URL`) |
| `ERROR_WEBHOOK_URL` | **Yes** | Optional | Webhook URL for Slack/Discord/PagerDuty unhandled `500` alerts |
| `LLM_PROVIDER` / `LLM_API_KEY` | **Yes** | Optional | `deterministic` (free) or `openai`/`gemini`/`anthropic` |

### Frontend (`Vercel` / `frontend/.env.production.example`)
| Variable | Public (`NEXT_PUBLIC_*`) | Required | Purpose |
|---|---|---|---|
| `NEXT_PUBLIC_API_URL` | Yes | Yes | Render backend base URL (`https://...onrender.com`) |
| `NEXT_PUBLIC_APP_NAME` | Yes | Yes | UI title (`FinPilot AI`) |
| `NEXT_PUBLIC_ENVIRONMENT` | Yes | Yes | `production` (hides dev-only demo seed UI button) |
| `NEXT_PUBLIC_SUPABASE_URL` | Yes | Yes | Supabase project URL |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | Yes | Yes | Public anon key only (never service role!) |
| `NEXT_PUBLIC_SENTRY_DSN` | Yes | Optional | Browser error monitoring DSN |

---

## 4. Database Migration Instructions

1. **Before running migrations**, inspect current head and pending history:
   ```bash
   cd backend
   alembic current
   alembic history
   ```
2. **Apply migrations cleanly** (runs automatically in Render `preDeployCommand` before new code takes traffic):
   ```bash
   alembic upgrade head
   ```
3. **Verify startup schema parity**:
   ```bash
   curl -fsS https://<your-api>.onrender.com/health/startup
   ```
   Expected response: `{"status":"ok","database":"connected","alembic_revision":"013_payroll_automation"}`.

> **Note on Supabase RLS**: Migration `002_auth_rbac_rls` creates `app_current_organization_id()` / `app_current_user_id()` functions on PostgreSQL. Ensure the DB user in `DATABASE_URL` is a non-superuser role when validating strict database-enforced `FORCE ROW LEVEL SECURITY` in production.

---

## 5. Health Checks & Monitoring

| Endpoint | Checks | Purpose |
|---|---|---|
| `GET /health` | Process liveness, `environment`, `uptime_seconds`, `storage_backend` | Fast Render / Docker healthcheck without DB overhead |
| `GET /health/ready` | Database `SELECT 1` + Supabase Storage bucket check (`200` / `503`) | Traffic readiness gate and external uptime alerting |
| `GET /health/startup` | Database connectivity + `alembic_version` revision (`200` / `503`) | Post-deploy migration verification |

- **Keep-alive suggestion**: Configure an external free monitor (e.g., UptimeRobot / BetterStack) pinging `GET https://<your-api>.onrender.com/health` every 14 minutes if you want to reduce cold starts during business hours (note Render free monthly instance hours cap applies).
- **Error monitoring**: Unhandled HTTP `500` exceptions trigger structured JSON logs (with automatic redaction of tokens/passwords) and send async Sentry Envelopes (`SENTRY_DSN`) or webhook payloads (`ERROR_WEBHOOK_URL`) tagged with `request_id`, `organization_id`, and `user_id`.

---

## 6. Rollback Instructions

1. **Frontend (Vercel)**: Open **Vercel Dashboard -> Deployments**, select the previous known-good production deployment, and click **Promote to Production** (instant rollback).
2. **Backend Code (Render)**: Open **Render Dashboard -> Events / Deploys** on `finpilot-ai-api` and click **Rollback to this deploy** for the last healthy commit.
3. **Database Schema Rollback** *(only if a migration introduced breaking DDL)*:
   - First prefer forward-fix migrations over destructive downgrades.
   - If rolling back one revision:
     ```bash
     cd backend
     alembic downgrade -1
     ```
   - For point-in-time recovery on paid Supabase plans or backups taken before deploy, restore the pre-deployment PostgreSQL snapshot from **Supabase Dashboard -> Database -> Backups**.

---

## 7. Known Free-Tier Limitations & Mitigations

| Provider | Free-Tier Constraint | Impact | FinPilot AI Mitigation |
|---|---|---|---|
| **Render Web Service** | Sleeps after **15 min** inactivity; **30–60s cold start**; **512 MB RAM**; ephemeral filesystem | First request after sleep pauses; multiple workers or heavy OCR libraries can OOM; local disk wipes on redeploy | `--workers 1`; lightweight `/health` probe; `SupabaseStorageClient` for persistent PDFs/photos; deterministic PyMuPDF/OpenCV pipeline (`LLM_PROVIDER=deterministic`) avoids multi-GB models |
| **Supabase Free Tier** | **500 MB** Postgres DB; **1 GB** Storage; **200** pooler / **60** direct connections; **pauses after 7 days** inactivity | Connection exhaustion or project pause on inactive dev workspaces | Auto-enabled `NullPool` on transaction pooler port `6543`; `15s` statement timeout; 20 MB per-file cap + SHA256 deduplication |
| **Vercel Hobby** | **10s** serverless execution timeout; **4.5 MB** payload limit | Large PDF/Excel uploads through Next.js API routes would fail | Browser uploads send directly to Render backend API (`NEXT_PUBLIC_API_URL`) rather than proxying through Vercel serverless functions |
| **GitHub Actions** | Public repo free minutes / 2,000 private minutes/mo | CI runs on `push`/`pull_request` to `main` | Single lightweight matrix checking backend & frontend without browser binary downloads |
