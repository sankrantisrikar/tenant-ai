-- PostgreSQL schema with row-level security (RLS).
-- Apply as the owner: python scripts/init_postgres.py. Safe to run again.
-- Tests in tests/test_postgres_rls.py run this exact file on PostgreSQL 16.
--
-- Model: shared tables with a tenant_id on every row. RLS makes the database refuse
-- another tenant's rows even if the application forgets a WHERE clause.
--
-- What RLS does not do: app_user chooses the tenant with set_config, so someone who can
-- run arbitrary SQL as app_user can choose any tenant. RLS covers a forgotten filter.
-- It does not cover a stolen database password or SQL injection.

CREATE TABLE IF NOT EXISTS tenants (
    id text PRIMARY KEY CHECK (id <> '')
);

CREATE TABLE IF NOT EXISTS documents (
    id              text PRIMARY KEY,
    tenant_id       text NOT NULL REFERENCES tenants (id),
    title           text NOT NULL,
    content         text NOT NULL,
    created_by      text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    injection_flags jsonb NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_documents_tenant ON documents (tenant_id, created_at);

CREATE TABLE IF NOT EXISTS usage (
    id               bigserial PRIMARY KEY,
    ts               timestamptz NOT NULL DEFAULT now(),
    tenant_id        text NOT NULL,
    user_id          text NOT NULL,
    request_id       text NOT NULL,
    method           text NOT NULL,
    route            text NOT NULL,
    status           integer NOT NULL,
    model            text NOT NULL DEFAULT '',
    input_tokens     integer NOT NULL DEFAULT 0,
    output_tokens    integer NOT NULL DEFAULT 0,
    tokens_estimated boolean NOT NULL DEFAULT false,
    latency_ms       double precision NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_tenant_ts ON usage (tenant_id, ts);

-- app_user is the API. billing_reader is the finance report. Neither owns a table or has
-- BYPASSRLS. scripts/init_postgres.py gives them passwords; none are stored here.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_user') THEN
        CREATE ROLE app_user NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'billing_reader') THEN
        CREATE ROLE billing_reader NOLOGIN;
    END IF;
END $$;

GRANT SELECT, INSERT ON tenants TO app_user;
GRANT SELECT, INSERT, DELETE ON documents TO app_user;
GRANT SELECT, INSERT ON usage TO app_user;
GRANT USAGE ON SEQUENCE usage_id_seq TO app_user;
GRANT SELECT ON usage TO billing_reader;

-- FORCE applies the policies to the table owner as well.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
ALTER TABLE usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage FORCE ROW LEVEL SECURITY;

-- The setting is NULL on a new connection, and '' on a connection that used it before.
-- nullif turns both into NULL. NULL equals nothing, so a transaction that set no tenant
-- sees zero rows and can write none.
CREATE OR REPLACE FUNCTION current_tenant() RETURNS text LANGUAGE sql STABLE
    AS $$ SELECT nullif(current_setting('app.tenant_id', true), '') $$;

DROP POLICY IF EXISTS tenant_isolation ON documents;
CREATE POLICY tenant_isolation ON documents FOR ALL TO app_user
    USING (tenant_id = current_tenant())
    WITH CHECK (tenant_id = current_tenant());

DROP POLICY IF EXISTS tenant_isolation ON usage;
CREATE POLICY tenant_isolation ON usage FOR ALL TO app_user
    USING (tenant_id = current_tenant())
    WITH CHECK (tenant_id = current_tenant());

DROP POLICY IF EXISTS billing_read_all ON usage;
CREATE POLICY billing_read_all ON usage FOR SELECT TO billing_reader USING (true);

-- The output check must recognise other tenants' identifiers, so app_user may read every
-- tenant id. It may add only its own. This table holds identifiers and nothing else.
DROP POLICY IF EXISTS tenants_read_all ON tenants;
CREATE POLICY tenants_read_all ON tenants FOR SELECT TO app_user USING (true);
DROP POLICY IF EXISTS tenants_add_self ON tenants;
CREATE POLICY tenants_add_self ON tenants FOR INSERT TO app_user WITH CHECK (id = current_tenant());
