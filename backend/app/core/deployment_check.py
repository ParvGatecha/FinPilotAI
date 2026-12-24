"""Pre-deployment configuration and database verification gate."""

from __future__ import annotations

import sys

from sqlalchemy import text

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.storage import get_storage_client


def main() -> int:
    settings = get_settings()
    issues = settings.audit_production_readiness()
    if issues:
        for issue in issues:
            print(f"[BLOCKER] {issue}", file=sys.stderr)
        return 1

    with SessionLocal() as db:
        db.execute(text("SELECT 1"))

    if settings.environment == "production":
        ok, detail = get_storage_client(settings).check_health()
        if not ok:
            print(f"[BLOCKER] Persistent storage health failed: {detail}", file=sys.stderr)
            return 1

    print(
        "Deployment check passed "
        f"(env={settings.environment}, storage={settings.resolved_storage_backend})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
