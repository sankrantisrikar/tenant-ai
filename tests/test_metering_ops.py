"""Usage metering, cost reports, rate limiting, logs, traces, metrics and alerts."""
import json
import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.metering import cost_rows, estimate_tokens
from app.ratelimit import TenantRateLimiter

from .conftest import TENANT_A, TENANT_B

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_alerts  # noqa: E402
import cost_report  # noqa: E402

MONTH = datetime.now(UTC).strftime("%Y-%m")


def test_one_usage_row_per_authenticated_request(two_tenants):
    ctx, doc_a, doc_b = two_tenants
    before = len(ctx.usage_rows())
    member = ctx.auth(TENANT_A, user="user-7", role="member")
    ctx.client.get("/v1/documents", headers=member)                       # 200
    ctx.client.post("/v1/summarize", json={}, headers=member)             # 200 with tokens
    ctx.client.get(f"/v1/documents/{doc_b['id']}", headers=member)        # 404 cross tenant
    ctx.client.delete(f"/v1/documents/{doc_a['id']}", headers=member)     # 403
    ctx.client.get("/v1/documents")                                       # 401: no tenant, no row
    rows = ctx.usage_rows()[before:]
    assert [(r["method"], r["route"], r["status"]) for r in rows] == [
        ("GET", "/v1/documents", 200), ("POST", "/v1/summarize", 200),
        ("GET", "/v1/documents/{doc_id}", 404), ("DELETE", "/v1/documents/{doc_id}", 403)]
    assert all(r["tenant_id"] == TENANT_A and r["user_id"] == "user-7" for r in rows)
    assert all(r["latency_ms"] > 0 and len(r["request_id"]) == 32 for r in rows)
    ai = rows[1]
    system, user = ctx.model.calls[-1]
    assert ai["model"] == "stub" and ai["tokens_estimated"] == 1
    assert ai["input_tokens"] == estimate_tokens(system + user) > 0
    assert ai["output_tokens"] > 0
    assert rows[0]["input_tokens"] == 0 and rows[0]["model"] == ""


def test_cost_endpoint_matches_recorded_tokens_and_config_prices(two_tenants):
    ctx, _, _ = two_tenants
    for _ in range(4):
        ctx.client.post("/v1/ask", json={"question": "When is the renewal due?"}, headers=ctx.auth())
    body = ctx.client.get(f"/v1/usage/costs?month={MONTH}", headers=ctx.auth()).json()
    stub = next(r for r in body["rows"] if r["model"] == "stub")
    rows = [r for r in ctx.usage_rows() if r["tenant_id"] == TENANT_A and r["model"] == "stub"]
    assert stub["requests"] == 4 == len(rows)
    assert stub["input_tokens"] == sum(r["input_tokens"] for r in rows)
    price = ctx.app.state.prices["stub"]
    expected = (stub["input_tokens"] * price["input_per_million"]
                + stub["output_tokens"] * price["output_per_million"]) / 1e6
    assert body["total_cost"] == pytest.approx(expected, abs=1e-6)
    assert "placeholder" in body["price_note"].lower()
    assert ctx.client.get("/v1/usage/costs?month=2026-13", headers=ctx.auth()).status_code == 422
    assert ctx.client.get("/v1/usage/costs?month=2020-01", headers=ctx.auth()).json()["rows"] == []


def test_cost_maths_with_explicit_prices():
    rows = [{"tenant_id": "t", "model": "m", "requests": 2, "input_tokens": 2_000_000,
             "output_tokens": 500_000, "tokens_estimated": 0}]
    prices = {"default": {"input_per_million": 3.0, "output_per_million": 10.0}}
    assert cost_rows(rows, prices)[0]["cost"] == 11.0


def test_cli_cost_report_lists_each_tenant(two_tenants):
    ctx, _, _ = two_tenants
    ctx.client.post("/v1/summarize", json={}, headers=ctx.auth(TENANT_A))
    ctx.client.post("/v1/summarize", json={}, headers=ctx.auth(TENANT_B))
    report = cost_report.build_report(ctx.settings.db_path, ctx.settings.prices_path, MONTH)
    assert "PLACEHOLDERS" in report
    for tenant in (TENANT_A, TENANT_B):
        assert any(line.startswith(tenant) and "TOTAL" in line for line in report.splitlines())


def test_rate_limit_triggers_per_tenant(make_ctx):
    ctx = make_ctx(rate_limit_per_minute=60, rate_limit_burst=5)
    statuses = [ctx.client.get("/v1/documents", headers=ctx.auth(TENANT_A)).status_code
                for _ in range(8)]
    assert statuses[:5] == [200] * 5 and 429 in statuses[5:]
    limited = ctx.client.get("/v1/documents", headers=ctx.auth(TENANT_A))
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1
    # Tenant B has its own bucket and is not affected by tenant A's traffic.
    assert ctx.client.get("/v1/documents", headers=ctx.auth(TENANT_B)).status_code == 200
    assert ctx.usage_rows()[-2]["status"] == 429  # throttled requests are metered too


def test_rate_limiter_refills_over_time():
    now = [0.0]
    limiter = TenantRateLimiter(per_minute=60, burst=2, clock=lambda: now[0])
    assert limiter.check("t") is None and limiter.check("t") is None
    assert limiter.check("t") == pytest.approx(1.0)
    now[0] += 1.0
    assert limiter.check("t") is None


def test_request_id_header_and_json_log_line(ctx, caplog):
    logger = logging.getLogger("mtai")
    logger.addHandler(caplog.handler)
    try:
        r = ctx.client.get("/v1/documents", headers=ctx.auth())
    finally:
        logger.removeHandler(caplog.handler)
    request_id = r.headers["X-Request-ID"]
    record = next(rec for rec in caplog.records if rec.getMessage() == "request")
    entry = json.loads(logger.handlers[0].formatter.format(record))
    assert entry["route"] == "/v1/documents" and entry["status"] == 200
    assert entry["tenant_id"] == TENANT_A and "latency_ms" in entry
    assert ctx.usage_rows()[-1]["request_id"] == request_id


def test_tracing_emits_request_and_model_spans(make_ctx):
    exporter = InMemorySpanExporter()
    ctx = make_ctx(span_exporter=exporter)
    ctx.add_doc(TENANT_A, "Renewal", "The renewal is due on 14 March.")
    exporter.clear()
    r = ctx.client.post("/v1/summarize", json={}, headers=ctx.auth())
    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert set(spans) == {"http.request", "model.complete"}
    assert spans["http.request"].attributes["tenant_id"] == TENANT_A
    assert spans["http.request"].attributes["request_id"] == r.headers["X-Request-ID"]
    assert spans["model.complete"].attributes["input_tokens"] > 0


def test_metrics_endpoint_counts_requests_without_tenant_labels(two_tenants):
    ctx, _, _ = two_tenants
    ctx.client.get("/v1/documents", headers=ctx.auth())
    ctx.client.get("/v1/documents")
    text = ctx.client.get("/metrics").text
    assert 'http_requests_total{method="GET",route="/v1/documents",status="200"} 1' in text
    assert 'http_requests_total{method="GET",route="/v1/documents",status="401"} 1' in text
    assert "http_request_duration_ms_count" in text
    assert TENANT_A not in text and TENANT_B not in text


def test_alert_rules_fire_on_bad_metrics_and_stay_quiet_on_good_ones():
    rules = json.loads((ROOT / "alerts" / "rules.json").read_text())
    good = check_alerts.compute_metrics([{"status": 200, "latency_ms": 20.0}] * 100)
    assert check_alerts.evaluate(rules, good) == []
    bad_rows = [{"status": 500, "latency_ms": 900.0}] * 10 + [{"status": 200, "latency_ms": 20.0}] * 90
    bad = check_alerts.compute_metrics(bad_rows)
    assert bad["error_rate_5xx"] == 0.1 and bad["p95_latency_ms"] == 900.0
    assert {a["name"] for a in check_alerts.evaluate(rules, bad)} == {"HighErrorRate", "HighP95Latency"}
    few = check_alerts.compute_metrics(bad_rows[:5])
    assert check_alerts.evaluate(rules, few) == []  # below min_requests


def test_alert_script_runs_against_recorded_usage(two_tenants):
    ctx, _, _ = two_tenants
    for _ in range(25):
        ctx.client.get("/v1/documents", headers=ctx.auth())
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_alerts.py")],  # noqa: S603
                          env={"DB_PATH": ctx.settings.db_path, "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True)
    out = json.loads(proc.stdout)
    assert proc.returncode == 0 and out["firing"] == []
    assert out["metrics"]["requests"] >= 25


def test_unhandled_error_returns_500_and_is_metered(make_ctx):
    class BrokenModel:
        def complete(self, system, user):
            raise RuntimeError("model backend down")

    ctx = make_ctx(model=BrokenModel())
    ctx.add_doc(TENANT_A, "Renewal", "The renewal is due on 14 March.")
    r = ctx.client.post("/v1/summarize", json={}, headers=ctx.auth())
    assert r.status_code == 500 and r.json() == {"detail": "internal error"}
    assert ctx.usage_rows()[-1]["status"] == 500
