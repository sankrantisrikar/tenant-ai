-- PRODUCTION PATH. NOT RUN HERE: no PostgreSQL server was available when this
-- repository was written. Treat this file as a reviewed design, not tested code.
--
-- Model: shared tables, a tenant_id column on every row, and row-level security
-- (RLS) so the database itself refuses cross-tenant rows even if the application
-- forgets a WHERE clause. See docs/decisions.md.
--
-- How the application must use it:
--   BEGIN;
--   SELECT set_config('app.tenant_id', '<tenant id from the verified token>', true);
--   ... queries ...
--   COMMIT;
-- The third argument (true) makes the setting local to the transaction, so a
-- pooled connection cannot carry one tenant's id into the next request.

CREATE TABLE documents (
    id              text PRIMARY KEY,
    tenant_id       text NOT NULL,
    title           text NOT NULL,
    content         text NOT NULL,
    created_by      text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    injection_flags jsonb NOT NULL DEFAULT '[]'
);
CREATE INDEX idx_documents_tenant ON documents (tenant_id, created_at);

CREATE TABLE usage (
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
CREATE INDEX idx_usage_tenant_ts ON usage (tenant_id, ts);

-- The API connects as app_user. It does not own the tables and has no BYPASSRLS.
-- Set a password or IAM authentication out of band. Do not put one in this file.
CREATE ROLE app_user NOLOGIN;
GRANT SELECT, INSERT, DELETE ON documents TO app_user;
GRANT SELECT, INSERT ON usage TO app_user;
GRANT USAGE ON SEQUENCE usage_id_seq TO app_user;

ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;  -- applies to the table owner too
ALTER TABLE usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage FORCE ROW LEVEL SECURITY;

-- current_setting(..., true) returns NULL when the setting is missing. NULL never
-- equals a tenant_id, so a request that forgot to set the tenant sees zero rows.
CREATE POLICY tenant_isolation ON documents FOR ALL TO app_user
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON usage FOR ALL TO app_user
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

-- The finance CLI connects as a separate read-only role that can see usage for
-- every tenant, and nothing in documents.
CREATE ROLE billing_reader NOLOGIN;
GRANT SELECT ON usage TO billing_reader;
CREATE POLICY billing_read_all ON usage FOR SELECT TO billing_reader USING (true);

-- Known gap to close when wiring this up: the output check needs the list of
-- tenant ids. Under RLS, app_user cannot read other tenants' rows, so that list
-- should come from a small tenants table that app_user may read.
