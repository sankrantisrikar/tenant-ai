# Benchmarks

Every table is generated from a result file by `scripts/result_tables.py`, and CI checks that they match.

**Read this first**

- The model is an offline stub. Times exclude model time unless a table says "simulated".
- Everything ran on one Apple M4 laptop (10 cores, 16 GB). The service, the clients and PostgreSQL in Docker shared it.
- Other builds were running on the laptop. The load averages are in the table below.
- One service process, so Python runs on about one core.

<!-- table:machines -->

| Run | File | Started (UTC) | Commit | 1 minute load average |
| --- | --- | --- | --- | --- |
| Load test, SQLite | [loadtest/results-sqlite.json](../loadtest/results-sqlite.json) | 2026-12-23 18:45 | `b5391d6` | 2.9 → 4.06 |
| Load test, PostgreSQL | [loadtest/results-postgres.json](../loadtest/results-postgres.json) | 2026-12-23 18:46 | `b5391d6` | 4.21 → 7.61 |
| Cost of RLS | [bench/results/rls-cost.json](../bench/results/rls-cost.json) | 2026-12-23 18:47 | `b5391d6` | 7.16 → 6.37 |
| Contention, SQLite | [bench/results/contention-sqlite.json](../bench/results/contention-sqlite.json) | 2026-12-23 18:48 | `b5391d6` | 5.94 → 4.38 |
| Contention, PostgreSQL | [bench/results/contention-postgres.json](../bench/results/contention-postgres.json) | 2026-12-23 18:52 | `b5391d6` | 4.19 → 5.8 |
| Contention, slow model | [bench/results/contention-postgres-slow-model.json](../bench/results/contention-postgres-slow-model.json) | 2026-12-23 18:57 | `b5391d6` | 5.65 → 4.51 |
| Faults | [bench/results/mutations.json](../bench/results/mutations.json) | 2026-12-23 19:09 | `354bd27` | 8.23 |

<!-- /table -->

## Quota contention

`python -m bench.contention sqlite | postgres | postgres-slow-model`

**Question.** Alder floods the service. What does Birch notice, and what is the quota worth?

**Method.** Birch sends 20 questions a second on a fixed schedule. Each request is timed from when it was due, so a stall cannot hide itself. Alder sends as fast as the service answers and ignores `Retry-After`. The tenants run in separate processes. There are 10 blocks. Each block runs the three conditions for 5 seconds each, in random order. The quota is 2,400 a minute with a burst of 40, which is twice what Birch needs. The p value is an exact sign-flip test on the 10 paired block values of Birch's p95.

**Slow model, simulated.** PostgreSQL, 64 flooding connections, and a stub that sleeps for 300 ms. The service handles at most 40 requests at once, so this flood can fill it. I added this setup after a short trial showed that an instant stub hides what a quota protects. Its settings were chosen before it was run and not changed afterwards.

<!-- table:contention-slow-model -->

| Condition | Birch p50 | Birch p95 | p95 range over blocks | Birch answered | Alder answered / tried per second |
| --- | --- | --- | --- | --- | --- |
| Birch alone | 322.8 ms | 329.5 ms | 326.8 to 333.3 ms | 100.0% of 1,000 | quiet |
| Alder floods, quota on | 364.7 ms | 493.8 ms | 478.5 to 559.9 ms | 100.0% of 1,000 | 48 / 1,238 |
| Alder floods, no quota | 559.2 ms | 661.6 ms | 640.5 to 688.0 ms | 100.0% of 1,000 | 112 / 112 |

<!-- /table -->

**Instant model, PostgreSQL.** 16 flooding connections.

<!-- table:contention-postgres -->

| Condition | Birch p50 | Birch p95 | p95 range over blocks | Birch answered | Alder answered / tried per second |
| --- | --- | --- | --- | --- | --- |
| Birch alone | 13.7 ms | 23.2 ms | 14.7 to 53.4 ms | 100.0% of 1,000 | quiet |
| Alder floods, quota on | 24.1 ms | 40.0 ms | 29.1 to 97.6 ms | 100.0% of 1,000 | 48 / 1,237 |
| Alder floods, no quota | 26.7 ms | 37.7 ms | 32.8 to 47.0 ms | 100.0% of 1,000 | 621 / 621 |

<!-- /table -->

**Instant model, SQLite.** 16 flooding connections.

<!-- table:contention-sqlite -->

| Condition | Birch p50 | Birch p95 | p95 range over blocks | Birch answered | Alder answered / tried per second |
| --- | --- | --- | --- | --- | --- |
| Birch alone | 13.6 ms | 16.7 ms | 14.4 to 18.0 ms | 100.0% of 1,000 | quiet |
| Alder floods, quota on | 14.2 ms | 55.5 ms | 20.6 to 90.7 ms | 100.0% of 1,000 | 48 / 1,627 |
| Alder floods, no quota | 16.7 ms | 39.5 ms | 22.1 to 89.8 ms | 100.0% of 1,000 | 1,044 / 1,044 |

<!-- /table -->

<!-- table:comparisons -->

| Setup | Change | Median change in Birch's p95 | Range over 10 blocks | Paired p |
| --- | --- | --- | --- | --- |
| sqlite | alone → flood, quota on | +18.8 ms | +2.6 to +74.6 ms | 0.002 |
| sqlite | flood, quota on → flood, no quota | +1.7 ms | -68.6 to +54.6 ms | 0.555 |
| postgres | alone → flood, quota on | +13.9 ms | -21.1 to +82.4 ms | 0.025 |
| postgres | flood, quota on → flood, no quota | +1.3 ms | -62.9 to +10.7 ms | 0.693 |
| postgres-slow-model | alone → flood, quota on | +207.9 ms | +145.2 to +229.7 ms | 0.002 |
| postgres-slow-model | flood, quota on → flood, no quota | +134.6 ms | +80.6 to +182.4 ms | 0.002 |

<!-- /table -->

**What it shows**

- No request from Birch failed in any condition: 9,000 of 9,000 were answered.
- A flood slows Birch down even with the quota on. All three setups show it (p = 0.002, 0.025 and 0.002).
- With a slow model, the quota is worth about 135 ms of Birch's p95 (p = 0.002). Without it, Alder's 64 connections hold most of the 40 places in the service.
- With an instant model, the quota makes no measurable difference to latency (p = 0.55 on SQLite, 0.69 on PostgreSQL). Refusals come back faster, so the flood sends more of them, and each one still costs a token check and a ledger write.
- The quota always caps accepted work. Alder gets 48 answers a second (40 from the refill, plus the burst of 40 spread over 5 seconds) instead of 112 to 1,044.

**What it does not show**

- Real model latency, a real network, or more than one flooding tenant.
- Why the slow-model p95 with the quota on is still about 200 ms above the quiet case. Each block starts with a full burst of 40 accepted requests, which is enough to fill the service for a moment. That is the likely cause, but it was not measured.
- 10 blocks is a small sample. Single blocks vary a lot, as the ranges show.

**What would help next:** refuse floods in front of the service, and write refusals to the ledger as counts, not as one row each.

## Cost of row-level security

`python -m bench.rls_cost`

The same repository method runs on the same tables through two connections. One is a superuser, which the policies do not apply to. The other is the adapter: it sets the tenant and the policies apply. 100 tenants with 100 notes each, 12 paired blocks of 300 calls, medians per block.

<!-- table:rls-cost -->

| Call | Filter only | Filter and RLS | Added (median) | Added, range over blocks | Paired p |
| --- | --- | --- | --- | --- | --- |
| get one note | 0.505 ms | 0.673 ms | 0.167 ms | -0.014 to 0.179 ms | 0.0010 |
| list 20 notes | 0.58 ms | 0.753 ms | 0.173 ms | 0.17 to 0.192 ms | 0.0005 |

<!-- /table -->

The extra time covers the `set_config` statement, which is one more round trip, and the policy check. The benchmark does not separate the two. PostgreSQL ran in Docker on the same laptop, so a round trip was short. Over a network the added time would grow with the distance.

## Load test

`python loadtest/run.py sqlite | postgres`

16 Locust users with no pause, for 60 seconds. The mix of list, get, ask, summarize and create is 3:2:3:2:1. The quota is raised out of the way. Traces go to a file.

<!-- table:load-test -->

| Database | Requests per second | p50 | p95 | p99 | Failures |
| --- | --- | --- | --- | --- | --- |
| SQLite | 493.5 | 25 ms | 76 ms | 84 ms | 0 of 28,761 |
| PostgreSQL with RLS, in Docker | 570.3 | 26 ms | 43 ms | 76 ms | 0 of 34,116 |

<!-- /table -->

One run each, so there is no spread to report. SQLite was slower mostly on `GET /v1/documents`, which returns up to 100 notes (p50 68 ms, against 22 ms on PostgreSQL). It was faster on single notes. I did not investigate the cause, so this is not a general comparison of the two databases.

An earlier run is kept in [results-linux-vm.json](../loadtest/results-linux-vm.json): 194.3 requests per second, p95 130 ms, on a 2-core Linux virtual machine with an older version of the code. Different machine, different code. It is not a baseline, and the difference is not a speed-up.

## Fault check

`make mutation`

A test suite that passes proves little unless it can fail. This breaks one protection at a time in a temporary copy. The unbroken copy must pass first.

<!-- table:faults -->

| Protection broken on purpose | Tests that failed |
| --- | --- |
| filter missing when reading one note | 8 |
| filter missing when listing notes | 7 |
| filter missing when deleting | 3 |
| filter missing in the cost report | 1 |
| tenant set for the session, not the transaction | 3 |
| read policy allows every row | 13 |
| write policy allows every row | 2 |
| policies do not cover the table owner | 102 |
| startup accepts any database role | 7 |
| one quota shared by all tenants | 6 |
| token signature not verified | 10 |
| sensitive values reach the model | 8 |
| model output not checked | 6 |
| metrics open to everyone | 2 |

<!-- /table -->

"Policies do not cover the table owner" and similar faults fail many tests because the service then refuses to start.
