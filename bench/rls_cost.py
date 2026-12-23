"""What does the second layer cost per database call?

  python -m bench.rls_cost

The same repository method runs on the same tables through two connections:
  filter only          a superuser, which row-level security does not apply to
  filter and RLS       the adapter: one extra statement sets the tenant, then the policies apply
Blocks of the two alternate. PostgreSQL runs in Docker on this machine.
"""
from __future__ import annotations

import json
import os
import random
import statistics
import time
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.db import TenantRepository
from app.postgres import PostgresDatabase, _Connection
from bench.contention import paired_p_value
from scripts.machine import machine
from scripts.throwaway_postgres import throwaway_postgres

ROOT = Path(__file__).resolve().parent.parent
TENANTS, NOTES, BLOCKS, CALLS = 100, 100, 12, 300


class FilterOnly:
    """The adapter without the tenant setting. Unsafe on purpose, so it lives in bench/."""

    name = "postgres-filter-only"

    def __init__(self, url: str):
        self._pool = ConnectionPool(url, min_size=1, max_size=2, kwargs={"row_factory": dict_row}, open=True)

    @contextmanager
    def transaction(self, tenant_id: str):
        with self._pool.connection() as conn:
            yield _Connection(conn)

    def close(self) -> None:
        self._pool.close()


def median_ms(call, choices: list) -> float:
    times = []
    for choice in choices:
        start = time.perf_counter()
        call(*choice)
        times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times)


def main() -> None:
    rng = random.Random(7)
    report = {"machine": machine(), "tenants": TENANTS, "notes_per_tenant": NOTES, "blocks": BLOCKS,
              "calls_per_block": CALLS, "calls": {}}
    with throwaway_postgres() as pg:
        rls, plain = PostgresDatabase(pg.app_url, 2), FilterOnly(pg.admin_url)
        ids: dict[str, list[str]] = {}
        for t in range(TENANTS):
            repo = TenantRepository(rls, f"tenant_{t:03}")
            ids[repo.tenant_id] = [repo.add_document(f"note {n}", "A short synthetic note. " * 8, "u", [])["id"]
                                   for n in range(NOTES)]
        with plain.transaction("") as conn:
            conn.execute("ANALYZE documents")

        def get(database, tenant):
            assert TenantRepository(database, tenant).get_document(rng.choice(ids[tenant]))

        def list_20(database, tenant):
            assert len(TenantRepository(database, tenant).list_documents(20, with_content=True)) == 20

        for name, call in (("get one note", get), ("list 20 notes", list_20)):
            medians = {"filter_only": [], "filter_and_rls": []}
            for block in range(BLOCKS + 1):
                pair = [("filter_only", plain), ("filter_and_rls", rls)]
                rng.shuffle(pair)
                for label, database in pair:
                    value = median_ms(call, [(database, rng.choice(list(ids))) for _ in range(CALLS)])
                    if block:  # the first block warms up connections and caches
                        medians[label].append(value)
            differences = [b - a for a, b in zip(*medians.values(), strict=True)]
            report["calls"][name] = {
                "filter_only_ms": round(statistics.median(medians["filter_only"]), 3),
                "filter_and_rls_ms": round(statistics.median(medians["filter_and_rls"]), 3),
                "median_added_ms": round(statistics.median(differences), 3),
                "added_ms_range": [round(min(differences), 3), round(max(differences), 3)],
                "paired_p_value": paired_p_value(differences)}
        rls.close()
        plain.close()
    report["machine"]["load_average_at_end"] = [round(x, 2) for x in os.getloadavg()]
    (ROOT / "bench" / "results" / "rls-cost.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["calls"], indent=2))


if __name__ == "__main__":
    main()
