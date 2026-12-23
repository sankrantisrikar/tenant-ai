# ADR 001: Tenant isolation model

Status: accepted for this project. Date: 2026-12-17.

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
2. **Database layer (designed, not run here).** PostgreSQL RLS policies in `sql/postgres_rls.sql`, with the tenant set per transaction and a database role that cannot bypass RLS.

Reasons:

- Two tenants and a small team do not justify the cost of separate schemas or databases.
- Finance reporting is simplest when usage for all tenants is in one table.
- The main weakness of Option 1, a forgotten filter, is reduced by a single repository and by tests that fail if the filter is removed. This was checked: removing the filter from one query made 6 tests fail.
- The design keeps a path to Option 3 for one tenant. The repository is the only place that would need a per-tenant connection.

## Consequences

- Today, with SQLite, only the application layer exists. That is one layer, not two. This is the largest gap in the project and it is stated in the README.
- The output check needs the list of tenant ids. In SQLite this reads distinct ids from the documents table. Under RLS that query would return only the caller's rows, so a small tenants table is needed.
- The finance CLI reads across tenants through `OperatorReports`. No API route can reach that class, and a test checks it. Under PostgreSQL it would use a separate read-only role.
- Noisy neighbours are limited only by the per-tenant rate limit.

## What to revisit

- When the PostgreSQL adapter is written: run the isolation tests against it, with and without the application filter, to prove RLS works alone.
- If a tenant requires its own encryption key, residency or restore schedule: move that tenant to Option 3.
- If the tenant count grows to where one tenant's load affects the others: consider partitioning by tenant or splitting large tenants out.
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
