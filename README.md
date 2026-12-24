# FinPilot AI

Multi-tenant accounting and finance automation SaaS built as a modular monolith.

## Repository Structure

```text
.
├── frontend/        # Next.js (TypeScript, Tailwind, shadcn/ui, React Query, RHF, Zod)
├── backend/         # FastAPI modular monolith (SQLAlchemy, Alembic, Pydantic)
├── tally-agent/     # On-premise/bridge connector scaffold for accounting software sync
├── infrastructure/  # Docker, Compose, DB init, and deployment configs (Vercel/Render/Supabase)
└── docs/            # Architecture, security, and operational documentation
```

## Quick Start

See [docs/architecture.md](docs/architecture.md) and service READMEs:
- Backend: `cd backend && uv run uvicorn app.main:app --reload`
- Frontend: `cd frontend && npm run dev`
- Docker Dev: `docker compose -f infrastructure/docker-compose.yml up --build`
