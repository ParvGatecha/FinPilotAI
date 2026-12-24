# Infrastructure

## Local Docker Development

```bash
docker compose -f infrastructure/docker-compose.yml up --build
```

Services:
- `postgres`: PostgreSQL 16 (port 5432)
- `backend`: FastAPI API + automatic Alembic `upgrade head` (port 8000)
- `frontend`: Next.js dev server (port 3000)

## Target Cloud Deployment

- **Frontend**: Vercel (`frontend/` root directory, `NEXT_PUBLIC_*` env vars)
- **Backend**: Render Docker Web Service (`infrastructure/docker/backend.Dockerfile`, `DATABASE_URL` pointing to Supabase PostgreSQL)
- **Database, Auth, Storage**: Supabase
