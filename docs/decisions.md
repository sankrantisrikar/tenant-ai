# ADR 001: Tenant isolation model

Status: accepted for this project. Date: 2026-12-17. The database layer was built and tested on 2026-12-24, see ADR 002.

## Context

Two tenants share one AI service. One tenant must never see the other's data. Finance needs usage per tenant in one place. The team is small, so the operating cost of the design matters. The scenario is synthetic (see `discovery.md`).

## Options

### Option 1: Shared tables, a tenant column, and row-level security

All tenants share the same tables. Every row has a `tenant_id`. The application filters on it. In PostgreSQL, row-level security (RLS) policies make the database refuse rows from other tenants.

- For: one schema and one migration path. Cross-tenant reporting for finance is one query. Adding a tenant needs no new infrastructure. Lowest running cost.
- Against: isolation is logical, not physical. A bug in the filter or a misconfigured policy can expose data. One tenant's heavy load can slow the others. Per-tenant backup, restore and deletion are harder. Connection pools need care so a tenant setting does not carry over.

### Option 2: Schema per tenant

One database, one schema per tenant, same tables in each. The application picks the schema per request.

- For: stronger separation than a column. Per-tenant export and deletion are simpler. Permissions can be granted per schema.
- Against: every migration runs once per tenant. Tooling gets slower as tenants grow. Cross-tenant reporting needs a union over schemas. A wrong `search_path` still leaks, so tests are needed anyway. Still one database to overload.

### Option 3: Database per tenant

Each tenant has its own database, or its own instance.

- For: strongest isolation. Separate credentials, encryption keys, backups and performance. Simple answer for a tenant with strict contract terms.
- Against: highest cost and most operational work. Provisioning, migrations, monitoring and connection management multiply by the number of tenants. Finance reporting needs a separate aggregation step.

## Decision

Use **Option 1**: shared tables with a `tenant_id` column, enforced in two layers.

1. **Application layer (built and tested here).** All SQL lives in `app/db.py`. `TenantRepository` cannot be created without a tenant id. Every statement it runs names `tenant_id`. The tenant id comes only from the verified token. No route accepts a tenant id. Tests cover each of these points.
2. **Database layer (built and tested).** PostgreSQL RLS policies in `sql/postgres_rls.sql`, with the tenant set per transaction and a database role that cannot bypass RLS. SQLite does not have this layer.

Reasons:

- Two tenants and a small team do not justify the cost of separate schemas or databases.
- Finance reporting is simplest when usage for all tenants is in one table.
- The main weakness of Option 1, a forgotten filter, is reduced by a single repository and by tests that fail if the filter is removed. This was checked: removing the filter from one query made 6 tests fail.
- The design keeps a path to Option 3 for one tenant. The repository is the only place that would need a per-tenant connection.

## Consequences

- SQLite keeps only the application layer. The demo shows what that means: with the filter removed, the note leaks.
- The output check needs the list of tenant ids, and under RLS a tenant cannot see other tenants' documents. A `tenants` table holds identifiers only, and every tenant role may read it.
- The finance report reads across tenants through `OperatorReports`. No API route can reach that class, and a test checks it. On PostgreSQL it uses a separate read-only role that cannot read documents.
- Noisy neighbours are limited only by the per-tenant quota. [benchmarks.md](benchmarks.md) measures how far that goes.

## What to revisit

- If a tenant requires its own encryption key, residency or restore schedule: move that tenant to Option 3.
- If per-document permissions inside a tenant are needed: the role model here is not enough.

# Upgrade design, 2026-12-24

Written before the code for the `upgrade/tenant-ai` branch. The builder rules replaced the "wait for approval" step, so this section is the design record.

**Central idea.** Two independent layers keep tenants apart. The application adds a tenant filter to every query. PostgreSQL row-level security (RLS) refuses the rows even when that filter is missing. The project should prove the second layer works alone, not only say so.

**Baseline.** 93 tests pass on a clean install of commit `43569a2`. They run on SQLite only. The RLS file had never been executed.

**Milestones**

1. PostgreSQL adapter, and every HTTP test on both databases.
2. Attacks on the second layer: filter removed, reused pooled connection, wrong database role.
3. Close the open findings: `/metrics`, the public development key, compose, Terraform.
4. Measurements: quota contention, load test on this Mac, cost of RLS.
5. Two-tenant demo page, recording, replay, documentation.

**Out of scope.** Routing between models, provider failover and caching belong to the later LLM Gateway project. There is no cache here, so there are no cache isolation tests. No cloud deployment. No real customer data.

# ADR 002: How PostgreSQL becomes a second layer

Date: 2026-12-24.

**Set the tenant per transaction, not per connection.** `set_config('app.tenant_id', ..., true)` ends with the transaction. A session-wide setting would stay on the pooled connection and the next request could inherit it. A control test shows that the session-wide version does carry over.

**One repository method is one transaction.** The old code used one connection for a whole request. That fails here: committing after an insert would drop the tenant setting, and the read that follows would find nothing. It would also hold a pooled connection during the model call. Short transactions fix both. The cost is an extra `set_config` round trip per call, measured in [benchmarks.md](benchmarks.md).

**Treat an empty setting as no tenant.** On a connection that has used the setting before, PostgreSQL returns `''` instead of NULL. The policies use `nullif`, so both mean "match nothing".

**Refuse to start with a role that RLS does not apply to.** A wrong connection string is the likeliest way to lose this layer, and nothing would look broken. At startup the service checks that its role is not a superuser, has no BYPASSRLS, cannot act as the table owner, and that RLS is forced on all three tables. It checks once, at startup, so a later change to the role is not noticed until a restart.

**One set of SQL for both databases.** The adapter turns `?` into `%s`. An ORM would hide the statements this project is about.

**What this layer does not cover.** `app_user` chooses the tenant itself. Someone who can run arbitrary SQL as `app_user`, through injection or a stolen password, can choose any tenant. RLS protects against a forgotten filter. Bound parameters and secret handling cover the rest.

# ADR 003: Smaller decisions in this upgrade

Date: 2026-12-24.

- **Terraform removed.** 247 lines of AWS configuration had never been validated, no binary was available, and installing one was out of scope. It described a deployment that does not exist. It is still in the history at commit `43569a2`.
- **`/metrics` needs an operator token.** It is off unless `METRICS_TOKEN` is set. Tenant tokens do not open it, because the counters cover every tenant.
- **The published development key is refused.** It is in this repository, so anyone could sign a token for any tenant. The service starts with it only when `ALLOW_DEV_KEY=1`.
- **A lost usage row does not fail the request.** If the database is down when the row is written, the answer is returned and the full row goes to the error log. The other choice was to throw away a finished, already paid model answer.
- **No cache, so no cache tests.** Adding one only to test it would add a new way to leak.
- **Refused requests still write a usage row.** Finance and the alerts need them. The contention benchmark shows the price: a flood of refusals is not free.
- **A simulated model time (`STUB_LATENCY_MS`).** With an instant stub, the benchmark could not show what a quota protects. The value is a sleep, and every result that uses it says so.
- **The demo runs the real service twice.** The copy with the filter removed lives in `demo/`, outside the `app` package and the container image, so it cannot be switched on in a deployment.
- **Plain HTML, CSS and JavaScript** for the page. Each step is a data frame, so the live page and the replay share one drawing path.
- **Repository name.** `tenant-ai`, before that `tenant-safe-ai-service`.
