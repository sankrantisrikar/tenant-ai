# Runbook

Honest status: no deployment of this service exists. The local and compose steps below have been run. Nothing has been run in a cloud account.

## Deploy steps

### Local, on SQLite

1. `make demo` creates `.venv` and opens the two-tenant demo. The steps below run the service alone.
2. Set `JWT_SIGNING_KEYS=kid:secret` with a long random secret. For local use only, `ALLOW_DEV_KEY=1` accepts the published key instead.
3. `.venv/bin/python scripts/seed.py` loads synthetic notes (optional).
4. `.venv/bin/uvicorn app.main:app_factory --factory --port 8000 --no-access-log`
5. `curl localhost:8000/healthz` returns `{"status":"ok"}`. This says the process is up. It does not check the database.

### Containers, on PostgreSQL

1. Copy `.env.example` to `.env` and fill in the secrets.
2. `docker compose up --build --wait api`
3. `make compose-check` does the same with random secrets, attacks the result, and removes it.

### Any other PostgreSQL

1. As the table owner, with `OWNER_DATABASE_URL`, `APP_DB_PASSWORD` and `BILLING_DB_PASSWORD` set: `python scripts/init_postgres.py`. It can be run again after a schema change.
2. Start the service with `DATABASE_URL` for `app_user`. It refuses to start with a role that bypasses row-level security. The error names the reason.
3. Use `OPERATOR_DATABASE_URL` for `billing_reader` with `scripts/cost_report.py` and `scripts/check_alerts.py`.
4. The owner is covered by the policies too, so it sees no rows. A data migration needs a superuser or a temporary policy.

## Alerts

Rules live in `alerts/rules.json`. `python scripts/check_alerts.py` evaluates them over the last 5 minutes of usage rows and exits 1 if any rule fires. Rules are skipped when the window has fewer than 20 requests. The thresholds are starting points and should be tuned on real traffic.

### HighErrorRate

Meaning: more than 1% of authenticated requests returned a 5xx status.

Check:

1. Logs with `"level": "ERROR"`. Each has a `request_id` and a stack trace.
2. Which route. `/metrics` (with the operator token) shows counts by route and status.
3. If the errors are on `/v1/ask` or `/v1/summarize`, check the model provider. Is the API key valid? Is the vendor having an incident?
4. If the errors are on every route, check the database. A 503 with `database unavailable` in the log means it could not be reached or the pool was full. Is the disk full? With SQLite, is the file locked?
   Search the log for `usage row not saved`. Each line holds a usage row that must be added by hand.
5. Was there a deploy in the last hour? If yes, roll back first and investigate after.

### HighP95Latency

Meaning: 95% of requests no longer finish within 500 ms.

Check:

1. The `model.complete` spans in the traces. If they are slow, the model vendor is slow.
2. If model spans are fast, compare `http.request` spans by route to find the slow one.
3. CPU on the host. One worker handles all requests.
4. Database size and write contention. SQLite allows one writer at a time. On PostgreSQL, check whether the pool (`DB_POOL_SIZE`) is full.
5. Whether one tenant is sending most of the traffic (usage table, group by tenant).

### HighRateLimitedShare

Meaning: more than 20% of requests received a 429.

Check:

1. Which tenant is being limited: `SELECT tenant_id, COUNT(*) FROM usage WHERE status = 429 GROUP BY tenant_id`.
2. Is it a client bug such as a retry loop with no backoff? Look at request timing per user.
3. Is it real growth? Then raise `RATE_LIMIT_PER_MINUTE` after checking capacity.
4. Is it abuse? Contact the tenant administrator.

## Investigating a suspected cross-tenant leak

Treat every report as real until shown otherwise.

1. **Contain.** If the leak may be ongoing, take the affected route out of service or stop the service. Losing availability is better than leaking more.
2. **Preserve.** Copy the logs, the trace output and the database before changing anything.
3. **Find the request.** Ask the reporter for the time and, if they have it, the `X-Request-ID` header. Look up that id in the logs and in `usage.request_id`. This gives the tenant, user, route and status.
4. **Check what the caller's tenant could have reached.**
   - Does the returned document id belong to the caller's tenant? `SELECT tenant_id FROM documents WHERE id = ?`.
   - Did the content come from the caller's own documents? A tenant can store text that mentions another company. That is not a leak by the service.
5. **Check the guardrail signals.** Search the logs for `model output blocked` and for `injection phrasing`. Look at `guardrail_events_total` in `/metrics`.
6. **Check both layers.** Run `pytest tests/test_isolation.py tests/test_second_layer.py`. On PostgreSQL, confirm that `app_user` is not a superuser, has no BYPASSRLS, and that `relrowsecurity` and `relforcerowsecurity` are true for `documents`, `usage` and `tenants`. Review recent changes to `app/db.py` and any new SQL outside it.
7. **Check token issuance.** Could the user hold a token for the wrong tenant? Review how the token was minted and by whom. If the signing key may be exposed, rotate it now (next section).
8. **Check the model path.** With a real model, review whether the vendor keeps prompts and whether prompts could be shared across tenants. In this service each prompt holds one tenant's documents only.
9. **Scope.** List every request from the affected tenant and user in the time range, using the usage table.
10. **Report and fix.** Tell the security owner and the affected tenants what was exposed, to whom, and for how long. Add a failing test that reproduces the leak before fixing it.

## Rotating the signing key

Keys are set in `JWT_SIGNING_KEYS` as `kid:secret` pairs, comma separated. The first pair signs new tokens. All listed pairs are accepted for verification. This flow is covered by `test_key_rotation_old_key_valid_until_removed`.

Planned rotation:

1. Generate a new secret: `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
2. Put the new key first and keep the old one: `JWT_SIGNING_KEYS=k2:<new>,k1:<old>`. Restart the service. New tokens use `k2`. Old tokens still verify.
3. Wait for the longest token lifetime to pass (one hour by default for minted tokens).
4. Remove the old key: `JWT_SIGNING_KEYS=k2:<new>`. Restart. Tokens signed with `k1` now get 401.

Emergency rotation (key may be exposed):

1. Replace the key at once: `JWT_SIGNING_KEYS=k2:<new>`. Restart. Every existing token stops working and users must sign in again.
2. Review the usage table for requests made with the old key during the exposure window.

With an SSO provider in production, the provider holds the signing keys and publishes the public keys. Rotation then happens at the provider, and this service only refreshes the key set.
