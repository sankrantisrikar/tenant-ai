"""Does one tenant's flood hurt the other tenant?

  python -m bench.contention sqlite
  python -m bench.contention postgres
  python -m bench.contention postgres-slow-model    the stub waits 300 ms, like a slow real model

Birch sends 20 questions a second, on a fixed schedule. Alder either stays quiet or floods
with no pause between requests. Three conditions, in random order inside each block:
  alone           Birch only
  flood, quota    Alder floods and the per-tenant quota is on
  flood, no quota Alder floods and the quota is raised out of the way (what the quota is worth)

Birch's latency is counted from the moment each request was due, not from when it was sent.
Otherwise a stalled service would delay the next request and hide its own slowness.
The two tenants run in separate processes, so the flood cannot slow Birch's clock.
"""
from __future__ import annotations

import http.client
import itertools
import json
import multiprocessing
import os
import random
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from app import db
from app.auth import mint_token
from app.config import Settings
from scripts.machine import machine
from scripts.running_service import random_signing_key, running_service
from scripts.seed import seed
from scripts.throwaway_postgres import throwaway_postgres

ROOT = Path(__file__).resolve().parent.parent
BLOCKS, SECONDS = 10, 5
BIRCH_PER_SECOND, BIRCH_THREADS = 20, 16
# The service runs at most 40 requests at once (its thread pool). 64 connections can fill it.
KINDS = {"sqlite": (16, 0), "postgres": (16, 0), "postgres-slow-model": (64, 300)}  # connections, model ms
QUOTA = {"RATE_LIMIT_PER_MINUTE": "2400", "RATE_LIMIT_BURST": "40"}  # twice what Birch needs
NO_QUOTA = {"RATE_LIMIT_PER_MINUTE": "60000000", "RATE_LIMIT_BURST": "1000000"}
CONDITIONS = ["alone", "flood_with_quota", "flood_without_quota"]


def ask(connection: http.client.HTTPConnection, token: str) -> int:
    connection.request("POST", "/v1/ask", json.dumps({"question": "When is the renewal due?"}),
                       {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    response = connection.getresponse()
    response.read()
    return response.status


def steady_tenant(address: str, token: str, start: float, out) -> None:
    """Send on a fixed schedule. Puts [(status, latency_ms), ...] on the queue."""
    assert time.time() < start, "the client process started late"
    results, lock = [], threading.Lock()
    due_times = [start + i / BIRCH_PER_SECOND for i in range(BIRCH_PER_SECOND * SECONDS)]

    def work(mine: list[float]) -> None:
        connection = http.client.HTTPConnection(address, timeout=30)
        for due in mine:
            time.sleep(max(0.0, due - time.time()))
            status = ask(connection, token)
            with lock:
                results.append((status, (time.time() - due) * 1000))

    run_threads([(work, (due_times[i::BIRCH_THREADS],)) for i in range(BIRCH_THREADS)])
    out.put(results)


def flooding_tenant(address: str, token: str, start: float, connections: int, out) -> None:
    """Send as fast as the service answers, and ignore Retry-After."""
    counts, lock = {}, threading.Lock()

    def work() -> None:
        connection = http.client.HTTPConnection(address, timeout=30)
        time.sleep(max(0.0, start - time.time()))
        while time.time() < start + SECONDS:
            status = ask(connection, token)
            with lock:
                counts[status] = counts.get(status, 0) + 1

    run_threads([(work, ())] * connections)
    out.put(counts)


def run_threads(jobs) -> None:
    threads = [threading.Thread(target=target, args=args) for target, args in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def run_condition(url: str, tokens: dict[str, str], connections: int) -> dict:
    """connections is how many Alder floods with. 0 means Alder is quiet."""
    address, start = urlsplit(url).netloc, time.time() + 2.5  # let both processes start first
    birch_out, alder_out = multiprocessing.Queue(), multiprocessing.Queue()
    processes = [multiprocessing.Process(target=steady_tenant, args=(address, tokens["birch"], start, birch_out))]
    if connections:
        processes.append(multiprocessing.Process(target=flooding_tenant,
                                                 args=(address, tokens["alder"], start, connections, alder_out)))
    for p in processes:
        p.start()
    birch, alder = birch_out.get(timeout=120), alder_out.get(timeout=120) if connections else {}
    for p in processes:
        p.join()
    return {"birch": birch, "alder": alder}


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def paired_p_value(differences: list[float]) -> float:
    """Exact sign-flip test: how often would random signs give a mean at least this far from zero?"""
    observed = abs(sum(differences)) - 1e-9
    flips = [abs(sum(s * d for s, d in zip(signs, differences, strict=True))) >= observed
             for signs in itertools.product((1, -1), repeat=len(differences))]
    return sum(flips) / len(flips)


def summarize(runs: list[dict]) -> dict:
    birch = [r for run in runs for r in run["birch"]]
    block_p95 = [percentile([ms for _, ms in run["birch"]], 0.95) for run in runs]
    alder: dict[str, int] = {}
    for run in runs:
        for status, n in run["alder"].items():
            alder[str(status)] = alder.get(str(status), 0) + n
    return {
        "birch_requests": len(birch),
        "birch_success_rate": sum(status == 200 for status, _ in birch) / len(birch),
        "birch_p50_ms": round(percentile([ms for _, ms in birch], 0.50), 1),
        "birch_p95_ms": round(percentile([ms for _, ms in birch], 0.95), 1),
        "birch_p95_ms_by_block": [round(x, 1) for x in block_p95],
        "alder_attempts_per_second": round(sum(alder.values()) / (len(runs) * SECONDS)),
        "alder_accepted_per_second": round(alder.get("200", 0) / (len(runs) * SECONDS)),
        "alder_by_status": alder,
    }


def compare(results: dict, first: str, second: str) -> dict:
    a, b = (results[name]["birch_p95_ms_by_block"] for name in (first, second))
    differences = [y - x for x, y in zip(a, b, strict=True)]
    return {"from": first, "to": second, "median_change_in_birch_p95_ms": round(statistics.median(differences), 1),
            "range_ms": [round(min(differences), 1), round(max(differences), 1)],
            "paired_p_value": paired_p_value(differences)}


def measure(database_env: dict[str, str], connections: int, model_ms: int) -> dict:
    keys = random_signing_key()
    settings = Settings(signing_keys=dict([keys.split(":", 1)]))
    tokens = {name: mint_token(settings, f"tenant_{name}", "bench", "member") for name in ("alder", "birch")}
    env = {**database_env, "JWT_SIGNING_KEYS": keys, "OTEL_TRACES_EXPORTER": "none", "MODEL_PROVIDER": "stub",
           "STUB_LATENCY_MS": str(model_ms)}
    runs: dict[str, list[dict]] = {name: [] for name in CONDITIONS}
    order = random.Random(7)
    with tempfile.TemporaryDirectory() as logs, \
            running_service(Path(logs) / "quota.log", **env, **QUOTA) as with_quota, \
            running_service(Path(logs) / "open.log", **env, **NO_QUOTA) as without_quota:
        for url in (with_quota, without_quota):
            run_condition(url, tokens, 0)  # warm up, not counted
        for block in range(BLOCKS):
            for name in order.sample(CONDITIONS, len(CONDITIONS)):
                url = without_quota if name == "flood_without_quota" else with_quota
                runs[name].append(run_condition(url, tokens, 0 if name == "alone" else connections))
                time.sleep(1)  # the quota refills at 40 a second, so both buckets are full again
            print(f"block {block + 1} of {BLOCKS}", flush=True)
    results = {name: summarize(runs[name]) for name in CONDITIONS}
    return {"conditions": results, "comparisons": [compare(results, "alone", "flood_with_quota"),
                                                   compare(results, "flood_with_quota", "flood_without_quota")]}


def main() -> None:
    kind = sys.argv[1]
    connections, model_ms = KINDS[kind]
    report = {"machine": machine(), "database": kind,
              "model": f"stub (offline), {model_ms} ms of simulated model time",
              "setup": {"blocks": BLOCKS, "seconds_per_condition": SECONDS, "birch_per_second": BIRCH_PER_SECOND,
                        "alder_connections": connections, "quota_per_minute": QUOTA["RATE_LIMIT_PER_MINUTE"],
                        "quota_burst": QUOTA["RATE_LIMIT_BURST"], "service_processes": 1,
                        "clients": "same machine, one process per tenant"}}
    if kind == "sqlite":
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(db_path=os.path.join(folder, "bench.db"), database_url="")
            seed(db.open_database(settings))
            report |= measure({"DB_PATH": settings.db_path, "DATABASE_URL": ""}, connections, model_ms)
    else:
        with throwaway_postgres() as pg:
            database = db.open_database(Settings(database_url=pg.app_url))
            seed(database)
            database.close()
            report |= measure({"DATABASE_URL": pg.app_url}, connections, model_ms)
    report["machine"]["load_average_at_end"] = [round(x, 2) for x in os.getloadavg()]
    out = ROOT / "bench" / "results" / f"contention-{kind}.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("conditions", "comparisons")}, indent=2))


if __name__ == "__main__":
    main()
