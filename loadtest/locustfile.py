"""Locust load test. Two synthetic tenants send a mix of reads, writes and AI calls.

Run through loadtest/run.sh, which starts the service with the stub model and
writes loadtest/results.json. Any non-2xx response counts as an error.
"""
import json
import os
import platform
import random
import sys
from pathlib import Path

from locust import HttpUser, constant, events, task

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.auth import mint_token  # noqa: E402
from app.config import Settings  # noqa: E402

SETTINGS = Settings()
TENANTS = ["tenant_alder", "tenant_birch"]
QUESTIONS = ["When is the renewal due?", "Who do we contact for the schedule?",
             "What happened with the exports?", "What did the vendor change?"]


class TenantUser(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        self.tenant = random.choice(TENANTS)  # noqa: S311
        token = mint_token(SETTINGS, self.tenant, f"load-{id(self)}", "admin")
        self.client.headers["Authorization"] = f"Bearer {token}"
        docs = self.client.get("/v1/documents", name="/v1/documents").json()["documents"]
        self.doc_ids = [d["id"] for d in docs]

    @task(3)
    def list_documents(self):
        self.client.get("/v1/documents", name="/v1/documents")

    @task(2)
    def get_document(self):
        self.client.get(f"/v1/documents/{random.choice(self.doc_ids)}",  # noqa: S311
                        name="/v1/documents/{doc_id}")

    @task(3)
    def ask(self):
        self.client.post("/v1/ask", json={"question": random.choice(QUESTIONS)}, name="/v1/ask")  # noqa: S311

    @task(2)
    def summarize(self):
        self.client.post("/v1/summarize", json={}, name="/v1/summarize")

    @task(1)
    def create_document(self):
        self.client.post("/v1/documents", name="POST /v1/documents", json={
            "title": "Load note", "content": "Synthetic note written by the load test. "
            "Reach the desk at desk@alder.example or 415-555-0101."})


@events.quitting.add_listener
def write_results(environment, **_):
    total = environment.stats.total
    results = {
        "tool": "locust", "model": "stub (deterministic, offline, no network call)",
        "users": environment.runner.target_user_count,
        "duration_seconds": round(total.last_request_timestamp - total.start_time, 1),
        "requests": total.num_requests, "failures": total.num_failures,
        "requests_per_second": round(total.total_rps, 1),
        "p50_latency_ms": total.get_response_time_percentile(0.50),
        "p95_latency_ms": total.get_response_time_percentile(0.95),
        "p99_latency_ms": total.get_response_time_percentile(0.99),
        "error_rate": round(total.fail_ratio, 5),
        "per_route": {name: {"requests": s.num_requests, "failures": s.num_failures,
                             "p50_ms": s.get_response_time_percentile(0.50),
                             "p95_ms": s.get_response_time_percentile(0.95)}
                      for (name, _method), s in sorted(environment.stats.entries.items())},
        "hardware": {"cpu_cores": os.cpu_count(), "cpu_model": _cpu_model(),
                     "python": platform.python_version(), "platform": platform.platform()},
        "notes": os.getenv("LOADTEST_NOTES", ""),
    }
    out = Path(os.getenv("LOADTEST_OUT", ROOT / "loadtest" / "results.json"))
    out.write_text(json.dumps(results, indent=2) + "\n")


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "unknown"
