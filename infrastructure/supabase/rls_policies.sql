-- FinPilot AI PostgreSQL Row Level Security (RLS) Reference
-- Applied automatically by Alembic migration 002_auth_rbac_rls when running on PostgreSQL.
-- Note: For production deployments, ensure the application database connection uses a
-- non-superuser PostgreSQL role so FORCE ROW LEVEL SECURITY is always enforced.

CREATE OR REPLACE FUNCTION app_current_organization_id() RETURNS uuid AS $$
    SELECT NULLIF(current_setting('app.current_organization_id', true), '')::uuid;
$$ LANGUAGE SQL STABLE;

CREATE OR REPLACE FUNCTION app_current_user_id() RETURNS uuid AS $$
    SELECT NULLIF(current_setting('app.current_user_id', true), '')::uuid;
$$ LANGUAGE SQL STABLE;

-- Every tenant-owned table enforces strict organization_id isolation:
-- ALTER TABLE <table> ENABLE ROW LEVEL SECURITY;
-- ALTER TABLE <table> FORCE ROW LEVEL SECURITY;
-- CREATE POLICY <table>_tenant_isolation ON <table>
--     USING (organization_id = app_current_organization_id())
--     WITH CHECK (organization_id = app_current_organization_id());
