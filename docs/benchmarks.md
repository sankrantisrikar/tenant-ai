# Benchmarks

Every table is generated from a result file by `scripts/result_tables.py`, and CI checks that they match.

**Read this first**

- The model is an offline stub. Times exclude model time unless a table says "simulated".
- Everything ran on one Apple M4 laptop (10 cores, 16 GB). The service, the clients and PostgreSQL in Docker shared it.
- Other builds were running on the laptop. The load averages are in the table below.
- One service process, so Python runs on about one core.

<!-- table:machines -->
<!-- /table -->

## Quota contention

`python -m bench.contention sqlite | postgres | postgres-slow-model`

**Question.** Alder floods the service. What does Birch notice, and what is the quota worth?

**Method.** Birch sends 20 questions a second on a fixed schedule. Each request is timed from when it was due, so a stall cannot hide itself. Alder sends as fast as the service answers and ignores `Retry-After`. The tenants run in separate processes. There are 10 blocks. Each block runs the three conditions for 5 seconds each, in random order. The quota is 2,400 a minute with a burst of 40, which is twice what Birch needs. The p value is an exact sign-flip test on the 10 paired block values of Birch's p95.

**Slow model, simulated.** PostgreSQL, 64 flooding connections, and a stub that sleeps for 300 ms. The service handles at most 40 requests at once, so this flood can fill it. I added this setup after a short trial showed that an instant stub hides what a quota protects. Its settings were chosen before it was run and not changed afterwards.

<!-- table:contention-slow-model -->
<!-- /table -->

**Instant model, PostgreSQL.** 16 flooding connections.

<!-- table:contention-postgres -->
<!-- /table -->

**Instant model, SQLite.** 16 flooding connections.

<!-- table:contention-sqlite -->
<!-- /table -->

<!-- table:comparisons -->
<!-- /table -->

CONTENTION_NOTES

## Cost of row-level security

`python -m bench.rls_cost`

The same repository method runs on the same tables through two connections. One is a superuser, which the policies do not apply to. The other is the adapter: it sets the tenant and the policies apply. 100 tenants with 100 notes each, 12 paired blocks of 300 calls, medians per block.

<!-- table:rls-cost -->
<!-- /table -->

RLS_NOTES

## Load test

`python loadtest/run.py sqlite | postgres`

16 Locust users with no pause, for 60 seconds. The mix of list, get, ask, summarize and create is 3:2:3:2:1. The quota is raised out of the way. Traces go to a file.

<!-- table:load-test -->
<!-- /table -->

LOAD_NOTES

An earlier run is kept in [results-linux-vm.json](../loadtest/results-linux-vm.json): 194.3 requests per second, p95 130 ms, on a 2-core Linux virtual machine with an older version of the code. Different machine, different code. It is not a baseline, and the difference is not a speed-up.

## Fault check

`make mutation`

A test suite that passes proves little unless it can fail. This breaks one protection at a time in a temporary copy. The unbroken copy must pass first.

<!-- table:faults -->
<!-- /table -->

"Policies do not cover the table owner" and similar faults fail many tests because the service then refuses to start.
