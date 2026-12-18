# Hardened multi-tenant AI service

A small AI service that two clients can share safely. Each client sees only its own data. Finance gets cost per client each month.

This is a portfolio project. The scenario, tenants and data are synthetic. No real customer, person or company is involved.

## The scenario

Two invented clients, `tenant_alder` and `tenant_birch`, store notes in one service. Users ask questions about their notes or request a summary. Three things must hold:

1. A user of one tenant can never read, list, summarize or price the other tenant's data.
2. Sensitive values (emails, phone numbers, card numbers, government ids) never reach the model.
3. Finance can see tokens and cost per tenant per month.

The AI feature is simple on purpose. The hardening around it is the point.

## Architecture

```
client
  |  Authorization: Bearer <JWT with tenant_id, user_id, role>
  v
FastAPI app (app/main.py), routes under /v1
  |
  |- middleware: request id, JSON log line, trace span, counters, one usage row per request
  |- auth.py: verify signature, expiry, issuer, audience, role. Then rate limit per tenant
  |- db.py: TenantRepository(conn, tenant_id). The only code that runs SQL
  |
  |- AI request (/v1/ask, /v1/summarize)
  |    1. reject injection phrasing in the question        guardrails.py
  |    2. load the caller's documents, drop flagged ones   db.py
  |    3. mask sensitive values                            masking.py
  |    4. wrap documents in delimiters, build the prompt   guardrails.py
  |    5. call the model through one interface             llm.py (stub or Anthropic)
  |    6. check the output for leaks                       guardrails.py
  |    7. restore placeholders, return                     masking.py
  v
SQLite file (default). PostgreSQL with row-level security is the production path (sql/postgres_rls.sql, not run here).
```

Routes: `POST/GET /v1/documents`, `GET/DELETE /v1/documents/{id}`, `POST /v1/ask`, `POST /v1/summarize`, `GET /v1/usage/costs`, plus `/healthz` and `/metrics`.

Roles: `admin` can do everything inside its tenant, including delete and cost reports. `member` can read, write and use the AI routes. `viewer` can read and use the AI routes.

## Run it in 5 commands

```bash
pip install -r requirements-dev.txt
python scripts/seed.py
uvicorn app.main:app_factory --factory --port 8000 --no-access-log &
TOKEN=$(python scripts/mint_token.py --tenant tenant_alder --user ana --role admin)
curl -s -X POST localhost:8000/v1/ask -H "Authorization: Bearer $TOKEN" -H "content-type: application/json" -d '{"question":"When is the renewal due?"}'
```

Other useful commands:

```bash
pytest -q                          # security and unit tests
ruff check .                       # lint
python scripts/cost_report.py      # monthly cost table for every tenant
python scripts/check_alerts.py     # evaluate alerts/rules.json, exit 1 if an alert fires
loadtest/run.sh 16 60              # load test: 16 users, 60 seconds
```

`scripts/mint_token.py` exists for local testing only. A real deployment would use an SSO provider (OIDC). The service would verify the provider's tokens and would not mint its own.

To use a real model, set `MODEL_PROVIDER=anthropic`, `ANTHROPIC_API_KEY` and optionally `MODEL` (default `claude-haiku-5-5`). That adapter is untested. See "What is unverified".

## Threat table

Every test named below passes in this repository.

| Threat | Control | Test that proves it |
|---|---|---|
| Tenant A reads tenant B's document by id | Repository always filters on the token's tenant. Returns 404 | `test_isolation.py::test_cannot_read_other_tenants_document_by_id` |
| Tenant A lists or deletes tenant B's documents | Same repository filter | `test_list_shows_only_own_documents`, `test_cannot_delete_other_tenants_document` |
| Tenant A summarizes or asks about B's document by passing its id | Ids are resolved through the repository. The model is never called | `test_cannot_summarize_or_ask_about_other_tenants_document_by_id` |
| B's text enters A's prompt | Context is built only from the caller's rows | `test_ai_routes_only_send_own_documents_to_the_model` |
| Id guessing and SQL injection in ids | Random UUID ids, bound SQL parameters, tenant filter | `test_id_guessing_returns_nothing`, `test_document_ids_are_random_not_sequential` |
| Tenant A reads B's costs | No tenant parameter exists. Tenant comes from the token | `test_costs_cover_only_own_tenant`, `test_there_is_no_route_that_takes_a_tenant_id` |
| A developer adds a query without a tenant filter | Repository cannot be built without a tenant. SQL lives only in `db.py` | `test_repository_cannot_be_built_without_a_tenant`, `test_every_sql_statement_in_the_repository_names_tenant_id`, `test_api_code_has_no_sql_and_no_cross_tenant_reader` |
| Missing, expired, tampered or unsigned token | Signature, expiry, issuer, audience and algorithm are checked on every request | `test_auth.py` (missing, expired, tampered, wrong key, `alg: none`, bad claims) |
| Viewer writes or deletes. Member reads costs | Role checks per route | `test_viewer_cannot_write_or_delete`, `test_member_can_write_but_not_delete_or_see_costs` |
| Sensitive values sent to the model vendor | Masking before the model interface | `test_masking.py::test_model_receives_no_raw_values_from_documents`, `..._from_the_question` |
| A stored document carries instructions | Detector flags it at upload. Flagged documents are kept out of prompts. Delimiters cannot be closed from inside a document | `test_document_with_injection_is_flagged_and_kept_out_of_the_model`, `test_documents_are_wrapped_in_delimiters_and_cannot_close_them` |
| Injection in the user's question | Rejected with 400 before the model call | `test_injection_in_user_question_is_rejected_before_the_model` |
| Model output names another tenant or contains a raw sensitive value | Output check blocks the response with 422 | `test_output_check_blocks_leaks` |
| One tenant floods the service | Token bucket per tenant, 429 with `Retry-After` | `test_rate_limit_triggers_per_tenant` |
| Usage goes unbilled | One usage row per authenticated request, including 403, 404, 422, 429 and 500 | `test_one_usage_row_per_authenticated_request`, `test_unhandled_error_returns_500_and_is_metered` |
| Signing key leak | Keys have ids. A new key can be added and the old one removed | `test_key_rotation_old_key_valid_until_removed` |

Two of these controls were also checked by breaking them. With the tenant filter removed from `get_document`, 6 tests failed. With masking of document content removed, 4 tests failed. Both changes were then reverted.

## Measured load test results

Source: `loadtest/results.json`, written by the run on this machine.

| Measure | Value |
|---|---|
| Requests per second | 194.3 |
| p50 latency | 78 ms |
| p95 latency | 130 ms |
| p99 latency | 160 ms |
| Error rate | 0.0 (0 failures in 11,664 requests) |
| Concurrency | 16 Locust users, no wait time, 60 seconds |

Conditions, stated plainly:

- **The stub model was used.** It is deterministic and makes no network call. These numbers say nothing about latency with a real model.
- Hardware: 2 CPU cores, Intel Xeon 2.10 GHz (virtual machine), no GPU, Python 3.13.18, Linux.
- One uvicorn worker. Locust ran on the same machine and shared the two cores. Other jobs may have been running on the same machine.
- SQLite in WAL mode on local disk. Default console trace exporter, written to a file.
- The tenant rate limit was raised for this run so the test measured the service and not the limiter.
- Request mix: list documents, get document, ask, summarize, create document, in weights 3:2:3:2:1.
- After the run, `scripts/check_alerts.py` reported no firing alert and the usage table held 11,667 rows.

## What is unverified

- **Anthropic adapter** (`AnthropicModel` in `app/llm.py`): never called. No API key was available. Untested.
- **PostgreSQL row-level security** (`sql/postgres_rls.sql`): not run. No PostgreSQL server was available.
- **Dockerfile and docker-compose.yml**: not built or started. No Docker daemon was available. The YAML parses.
- **GitHub Actions workflow**: never executed on GitHub. The same `ruff check .` and `pytest -q` commands pass locally.
- **Terraform** (`terraform/`): unapplied and unvalidated. No cloud account and no Terraform binary were available.
- **OTLP trace export**: the code path exists but no collector was available. The console exporter was run.
- **Stub token counts** are estimates (4 characters per token). The cost report marks them with `~`.
- **Prices** in `config/prices.json` are placeholders. They are not vendor prices. The owner must set them.

## Known limitations

- **The service stores data in SQLite only.** The PostgreSQL adapter is not written. The compose file starts Postgres only so the RLS schema can be tried by hand. The Terraform describes the target, not a working production setup.
- **Isolation in SQLite is enforced by application code.** One repository class adds the tenant filter. The database itself would not stop a query that skipped it. PostgreSQL RLS is the planned second layer.
- **Masking is pattern based.** It misses names, street addresses, phone numbers with no separators, 7 digit local numbers and unusual id formats. It can also mask harmless numbers that look like cards or ids.
- **Injection detection is pattern based and partial.** A rephrased, translated or encoded instruction will pass. It also has false positives, and a flagged document is left out of AI answers until someone reviews it. The stronger controls are the delimiters, the tenant filter and the output check.
- **The output check is narrow.** It looks for other tenants' ids and raw sensitive patterns. It cannot tell whether an answer is correct.
- **The rate limiter and `/metrics` counters live in process memory.** They reset on restart and are not shared between replicas.
- **`/metrics` has no authentication.** It carries no tenant labels, but it should be reachable only from the internal network.
- **Usage rows cover authenticated requests only.** Requests with no valid token appear in `/metrics` and logs, not in the usage table.
- **Tokens cannot be revoked one by one.** They expire, or the signing key is rotated.
- **Documents are stored unmasked.** Masking protects the model call, not the database.

## What to build next

1. PostgreSQL adapter behind `db.py`, with `set_config('app.tenant_id', ...)` per transaction, and the isolation tests run against it.
2. Replace local token minting with OIDC verification against an SSO provider.
3. Run the Anthropic adapter with a key. Add a small evaluation set for answer quality and for injection attempts.
4. Shared rate limiter (Redis) and a real metrics backend, so more than one replica can run.
5. A review queue for flagged documents, and an audit log table for security events.
6. Validate and apply the Terraform in a sandbox account. Build the image in CI.

## Layout

```
app/        service code (config, auth, db, masking, guardrails, llm, metering, observability, ratelimit, main)
scripts/    mint_token.py, seed.py, cost_report.py, check_alerts.py
tests/      pytest suite
loadtest/   locustfile.py, run.sh, results.json
alerts/     rules.json
config/     prices.json (placeholder prices)
sql/        postgres_rls.sql (not run)
terraform/  AWS sketch (unapplied, unvalidated)
docs/       discovery.md, decisions.md, runbook.md
```
