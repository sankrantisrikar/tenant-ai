# Interview preparation

The service, in one breath: several companies share one AI service. The application filters every query by tenant, and PostgreSQL refuses other tenants' rows even when that filter is missing.

## Code paths to know

1. **A request, start to end.** `get_principal` in [auth.py](../app/auth.py) verifies the token and takes one unit of quota. `get_repo` in [main.py](../app/main.py) binds a `TenantRepository` to the tenant in the token. The `observe` middleware writes one usage row.
2. **The two layers.** `TenantRepository.get_document` in [db.py](../app/db.py) is layer one. `PostgresDatabase.transaction` in [postgres.py](../app/postgres.py) sets the tenant, and the policies in [postgres_rls.sql](../sql/postgres_rls.sql) are layer two.
3. **The startup check.** `check_role` in [postgres.py](../app/postgres.py): three ways a role can bypass row-level security, and why each is refused.
4. **The proof.** `FilterRemoved` in [filter_removed.py](../demo/filter_removed.py) and the tests in [test_second_layer.py](../tests/test_second_layer.py). SQLite is the control that shows the filter is really gone.
5. **An AI request.** `_run_ai` in [main.py](../app/main.py): reject, load, mask, build the prompt, call, check the output, unmask.
6. **The token bucket.** `TenantRateLimiter.check` in [ratelimit.py](../app/ratelimit.py): refill by elapsed time, no background thread.

## Likely questions

**Why shared tables and not a database per tenant?**
Cost and operations. One schema, one migration, one finance query. The price is logical isolation, so it needs two layers and tests. A tenant with strict terms can move to its own database, because only the adapter picks the connection.

**You already filter by tenant. Why add row-level security?**
The filter is code that every new query must remember. The policy is one rule per table that no query can forget. The tests remove the filter and rerun the attacks. SQLite leaks and PostgreSQL does not.

**Can row-level security be bypassed?**
Yes. Superusers and BYPASSRLS roles skip it. Table owners skip it unless it is forced. `app_user` can also choose any tenant, so SQL injection as `app_user` would get through. The first three are checked at startup. The last is covered by bound parameters, not by RLS.

**How do connection pools break this?**
A setting made for the session stays on the connection, and the next request may inherit it. The third argument of `set_config` makes it local to the transaction. One test uses a pool of one connection and checks the backend process id, so it knows the connection was reused.

**What had to change in the old code?**
The SQLite version committed inside `add_document` and then read the note back on the same connection. With a tenant that lasts one transaction, the read after the commit would see nothing. So each repository method became one whole transaction. That also stopped a connection from being held during the model call.

**Why 404 and not 403 for another tenant's note?**
403 confirms that the id exists.

**Does the quota protect the other tenant?**
Partly. It caps accepted work, and so the estimated cost: 48 answers a second instead of up to 1,044. With a slow (simulated) model it also saved Birch about 135 ms at p95. With an instant model it made no measurable difference to latency, because each refusal is still authenticated and written to the ledger. Birch was slower during every flood, but no request failed. See [benchmarks.md](benchmarks.md).

**How did you measure latency under load?**
Birch sends on a fixed schedule, and each request is timed from when it was due. Timing from when it was sent hides stalls, because a slow answer delays the next request. This mistake is called coordinated omission.

**What happens with three replicas?**
Each has its own token bucket, so a tenant gets three times the quota. It needs a shared store. Isolation is not affected, because it does not depend on process memory.

**Where is the model?**
It is an offline stub that picks matching sentences. The Anthropic adapter is tested against a faked HTTP answer and has never called the real API.

## Answer these three without help

1. A colleague adds a `comments` table and forgets row-level security. Which checks in this repository notice, and which do not? What would you add?
2. Walk through what PostgreSQL does with `SELECT * FROM documents WHERE id = 'x'` when `app_user` runs it: with a tenant set, with none set, and on a connection that another tenant used a moment ago.
3. The flood benchmark says something unflattering about the quota. Explain the result, and design the change you would make first.

## Resume bullets

- Built a multi-tenant AI service in Python and FastAPI with two independent isolation layers. With the application's tenant filter removed on purpose, PostgreSQL row-level security still blocked every cross-tenant read, list, delete and cost query in the test suite.
- Measured noisy-neighbour effects with a paired benchmark (10 blocks, 9,000 requests from the quiet tenant, none failed). Found that per-tenant quotas cut a flood's accepted work but did not reduce latency when the model was instant, and helped by about 135 ms at p95 with a simulated 300 ms model.
