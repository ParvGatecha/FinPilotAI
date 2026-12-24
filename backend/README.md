# FinPilot AI Backend

Modular monolith built with FastAPI, SQLAlchemy 2.0, Alembic, and Pydantic v2.

## Local Setup

```bash
cd backend
uv sync --extra dev
cp .env.example .env
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
```

## Verification

```bash
uv run ruff check app tests
uv run ruff format --check app tests
uv run pytest
```
