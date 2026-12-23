# Tenant AI

One AI service that several companies can share, without one reading another's notes or using up another's quota.

[![ci](https://github.com/sankrantisrikar/tenant-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/sankrantisrikar/tenant-ai/actions/workflows/ci.yml)

![Recording of the guided demo: Alder asks for Birch's note and is refused by the application filter, then the filter is removed and PostgreSQL refuses it, then Alder floods the service and only Alder is limited](docs/media/demo.gif)

This is a real recording of the demo running locally on PostgreSQL. [Watch it as a sharper video](docs/media/demo.mp4), or [click through the recorded run in your browser](https://sankrantisrikar.github.io/tenant-ai/demo/). That page replays saved answers. No service is running behind it.

```bash
git clone https://github.com/sankrantisrikar/tenant-ai.git
cd tenant-ai
make demo
```

You need `make` and Python 3.12 or newer (tested on 3.13). No Docker, API key or account. `make demo` runs on SQLite, which has only one of the two isolation layers, and step 4 shows what that costs. With Docker running, `make demo-postgres` shows both layers. The companies and their notes are invented.

![The filter has been removed, and the page shows the request passing the token and quota checks and stopping at the database policy](docs/media/refused.png)

## The problem

Sharing one service between customers is cheap, and one forgotten `WHERE tenant_id = ...` leaks a customer's data. Careful code is not enough, because every new query is a new chance to forget.

So there are two layers. The application adds the tenant filter. PostgreSQL row-level security refuses other tenants' rows even when the filter is missing. This project removes the first layer on purpose, to prove that the second one works alone.

Sharing also raises two smaller questions: whether one customer's flood hurts the others, and who pays for what.

## How it works

```mermaid
flowchart LR
    A["Request with<br/>a signed token"] --> T{"Token<br/>which tenant?"}
    T --> Q{"Quota<br/>per tenant"}
    Q --> F["App filter<br/>WHERE tenant_id = ..."]
    F --> P{"Database policy<br/>row-level security"}
    P --> D[("Shared tables")]
    P -->|"own notes only"| M["Mask, call the model,<br/>check the output"]
    T -. "every request with a valid token" .-> L[("Usage ledger")]
```

- The tenant comes only from the verified token. No route accepts a tenant id.
- Each database call is one short transaction that names its tenant. PostgreSQL forgets the tenant when the transaction ends, so a pooled connection cannot carry it into the next request.
- The service refuses to start if its database role could bypass the policies.
- Emails, phone, card and government numbers are masked before the model sees the text.
- Another tenant's note gives 404, the same answer as a note that does not exist.

## Results

### Does the second layer work alone?

The same attacks, with the application's filter removed from the SQL:

| Attack by Alder | SQLite (one layer) | PostgreSQL (two layers) |
|---|---|---|
| Read Birch's note by its real id | leaked | refused |
| List every note | leaked | own notes only |
| Delete Birch's note | deleted | refused |
| Summarize or ask, with Birch's text in the prompt | leaked | own notes only |
| Cost report | leaked | own costs only |

SQLite is the control. It shows that the filter really was gone. Each row is a test in [test_second_layer.py](tests/test_second_layer.py).

### What does the second layer cost?

<!-- table:rls-cost -->

| Call | Filter only | Filter and RLS | Added (median) | Added, range over blocks | Paired p |
| --- | --- | --- | --- | --- | --- |
| get one note | 0.505 ms | 0.673 ms | 0.167 ms | -0.014 to 0.179 ms | 0.0010 |
| list 20 notes | 0.58 ms | 0.753 ms | 0.173 ms | 0.17 to 0.192 ms | 0.0005 |

<!-- /table -->

About 0.17 ms per database call here, on calls of 0.5 to 0.6 ms. PostgreSQL ran in Docker on the same laptop, so each extra round trip was short. Across a network it would cost more.

### Does one tenant's flood hurt the other?

Birch sends 20 questions a second while Alder floods. Here each model call takes 300 ms, which is **simulated**:

<!-- table:contention-slow-model -->

| Condition | Birch p50 | Birch p95 | p95 range over blocks | Birch answered | Alder answered / tried per second |
| --- | --- | --- | --- | --- | --- |
| Birch alone | 322.8 ms | 329.5 ms | 326.8 to 333.3 ms | 100.0% of 1,000 | quiet |
| Alder floods, quota on | 364.7 ms | 493.8 ms | 478.5 to 559.9 ms | 100.0% of 1,000 | 48 / 1,238 |
| Alder floods, no quota | 559.2 ms | 661.6 ms | 640.5 to 688.0 ms | 100.0% of 1,000 | 112 / 112 |

<!-- /table -->

With a stub model that takes no time:

<!-- table:contention-postgres -->

| Condition | Birch p50 | Birch p95 | p95 range over blocks | Birch answered | Alder answered / tried per second |
| --- | --- | --- | --- | --- | --- |
| Birch alone | 13.7 ms | 23.2 ms | 14.7 to 53.4 ms | 100.0% of 1,000 | quiet |
| Alder floods, quota on | 24.1 ms | 40.0 ms | 29.1 to 97.6 ms | 100.0% of 1,000 | 48 / 1,237 |
| Alder floods, no quota | 26.7 ms | 37.7 ms | 32.8 to 47.0 ms | 100.0% of 1,000 | 621 / 621 |

<!-- /table -->

- **Birch was always answered, but not always as fast.** All of Birch's requests succeeded in every condition. Its p95 still rose during a flood, with or without the quota.
- **With a slow model, the quota helps.** It kept Alder from filling the service: Birch's p95 was 494 ms instead of 662 ms. Alone, it was 330 ms.
- **With an instant model, the quota made no measurable difference to Birch's latency** (paired p = 0.69). Refusing over a thousand requests a second is work too: each one is authenticated and written to the ledger.
- In every case the quota cut Alder's accepted requests to 48 a second. That is what caps the bill.

### Load test

16 users with no pause for 60 seconds. **The model is a stub, so these times exclude model time.**

<!-- table:load-test -->

| Database | Requests per second | p50 | p95 | p99 | Failures |
| --- | --- | --- | --- | --- | --- |
| SQLite | 493.5 | 25 ms | 76 ms | 84 ms | 0 of 28,761 |
| PostgreSQL with RLS, in Docker | 570.3 | 26 ms | 43 ms | 76 ms | 0 of 34,116 |

<!-- /table -->

SQLite was slower mostly on one route, listing up to 100 notes. I did not investigate why. This is one run each, not a comparison of the two databases.

All results: Apple M4 with 10 cores and 16 GB, one service process, clients on the same machine, other work running. Methods, spread and raw files are in [docs/benchmarks.md](docs/benchmarks.md).

## What was tested

233 automated tests. Every HTTP test runs on both databases. They include these attempts to break it:

| Attempt | Result |
|---|---|
| Read, list, delete, summarize or price another tenant's data | 404, or own data only |
| The same with the application filter removed | PostgreSQL refuses, SQLite leaks |
| Write a row in another tenant's name | PostgreSQL rejects it |
| Reuse a pooled connection after success, an exception or an SQL error | The previous tenant is gone |
| Start as superuser, table owner or BYPASSRLS role, or with a policy switched off | The service refuses to start |
| 200 parallel requests from two tenants over 4 connections | No answer is mixed |
| 180 requests from one tenant against a quota of 20 | Exactly 20 accepted, the other tenant keeps all of its own |
| Forged, expired, unsigned or tampered token, or the signing key published in this repository | 401, or the service refuses to start |
| Prompt injection in a note or a question | Kept out of the prompt, or 400. Known phrasings only |
| Database unreachable or pool exhausted | 503, and the usage row goes to the log |
| NUL characters and broken Unicode | 404 or 422, not a crash |

To check the tests themselves, `make mutation` breaks 14 protections one at a time. All 14 were caught ([list](docs/benchmarks.md#fault-check)).

The Compose stack was built, started and attacked with `make compose-check`.

## Design trade-offs

| Choice | Gains | Costs |
|---|---|---|
| Shared tables, not a database per tenant | One schema, one finance query, low cost | Isolation is logical, so it needs two layers and tests |
| Tenant set per transaction | A pooled connection cannot leak it | One more round trip per database call |
| SQLite by default | The demo needs no Docker | Only one isolation layer |
| Every refused request is recorded | Complete ledger, useful alerts | A flood of refusals still costs a write each |
| Quota in process memory | No extra service | Each replica would allow the full quota |

More in [docs/decisions.md](docs/decisions.md).

## Limitations

- **Row-level security covers a forgotten filter, not a stolen database password.** The service's role chooses the tenant, so anyone who can run arbitrary SQL as that role can choose any tenant.
- **No real model has been called.** The Anthropic adapter is tested against a faked HTTP answer only. Token counts from the stub are estimates (4 characters per token).
- **Costs are estimates.** The prices in `config/prices.json` are placeholders, not vendor prices.
- **A quota does not make a flood free.** Refusals use CPU and a database write. A real deployment would also limit traffic in front of the service.
- **Masking and injection detection match patterns.** They miss names, addresses, unusual formats and rephrased instructions.
- **One process.** The quota and the counters reset on restart and are not shared between replicas.
- **Tokens are signed locally.** A real deployment would verify tokens from an identity provider. Single tokens cannot be revoked.
- Never deployed. OpenTelemetry export over OTLP was not tried.

## Commands

| Command | What it runs |
|---|---|
| `make demo` | Two-tenant demo on SQLite |
| `make demo-postgres` | The same on PostgreSQL, in a throwaway container |
| `make test` | Every test. PostgreSQL tests are skipped, with a message, if there is no Docker and no `TEST_POSTGRES_URL` |
| `make lint` | Ruff, and a check that the tables here match the result files |
| `make mutation` | Breaks 14 protections one at a time |
| `make bench` | Every measurement, about 16 minutes |
| `make record` | Re-creates the video, screenshots and replay |
| `make compose-check` | Builds, starts, attacks and removes the Compose stack |

To run the service alone, see the [runbook](docs/runbook.md).

```
app/        the service. db.py and postgres.py are the isolation layers
sql/        PostgreSQL schema, policies and roles
demo/       the page, and the copy of the service with the filter removed
tests/      pytest suite
bench/      contention and row-level security measurements
loadtest/   Locust load test
scripts/    seed, tokens, cost report, alerts, fault check
docs/       benchmarks, decisions, runbook, interview notes, recorded demo
```

## Credits and license

Built by Srikar Sankranti with substantial help from Claude, Anthropic's AI model, which wrote much of the code, tests and documentation under my direction.

This repository was named `tenant-safe-ai-service` before December 2026. The code is under the [MIT License](LICENSE).
