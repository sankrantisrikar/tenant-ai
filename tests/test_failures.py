"""Concurrency, a missing database, unusual text and unsafe configuration."""
import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import httpx2  # the HTTP client the anthropic SDK uses
import pytest

from app import db
from app.config import DEV_KEY, Settings, _parse_keys
from app.db import DatabaseUnavailable, SqliteDatabase, TenantRepository
from app.main import create_app
from app.postgres import PostgresDatabase

from .conftest import METRICS_TOKEN, TENANT_A, TENANT_B, Ctx


def test_parallel_requests_never_mix_tenants(two_tenants):
    """More threads than pooled connections, tenants alternating, every answer checked."""
    ctx, doc_a, doc_b = two_tenants
    own = {TENANT_A: doc_a["id"], TENANT_B: doc_b["id"]}

    def call(i: int):
        tenant = (TENANT_A, TENANT_B)[i % 2]
        body = ctx.client.post("/v1/summarize", json={}, headers=ctx.auth(tenant)).json()
        return body["sources"] == [own[tenant]]

    with ThreadPoolExecutor(12) as threads:
        assert all(threads.map(call, range(200)))


def test_flood_from_one_tenant_leaves_the_other_its_full_quota(make_ctx):
    """No refill (0 per minute), so the counts are exact even with parallel requests."""
    ctx = make_ctx(rate_limit_per_minute=0, rate_limit_burst=20)

    def call(tenant):
        return tenant, ctx.client.get("/v1/documents", headers=ctx.auth(tenant)).status_code

    with ThreadPoolExecutor(12) as threads:
        results = list(threads.map(call, ([TENANT_A] * 9 + [TENANT_B]) * 20))
    count = {key: results.count(key) for key in set(results)}
    assert count == {(TENANT_A, 200): 20, (TENANT_A, 429): 160, (TENANT_B, 200): 20}
    # The ledger agrees with what the callers saw, refused requests included.
    ledger = [(row["tenant_id"], row["status"]) for row in ctx.usage_rows()]
    assert {key: ledger.count(key) for key in set(ledger)} == count


class Unreachable:
    name = "unreachable"

    @contextmanager
    def transaction(self, tenant_id):
        raise DatabaseUnavailable("OperationalError")
        yield

    def close(self):
        pass


def test_unreachable_database_is_503_and_the_usage_row_goes_to_the_log(tmp_path, caplog):
    ctx = Ctx(tmp_path, database=Unreachable())
    logger = logging.getLogger("mtai")
    logger.addHandler(caplog.handler)
    try:
        r = ctx.client.get("/v1/documents", headers=ctx.auth(TENANT_A))
    finally:
        logger.removeHandler(caplog.handler)
    assert r.status_code == 503 and r.headers["Retry-After"] == "5"
    assert r.json() == {"detail": "database unavailable"}
    lost = next(rec for rec in caplog.records if rec.getMessage() == "usage row not saved")
    assert lost.usage_row["tenant_id"] == TENANT_A and lost.usage_row["status"] == 503
    assert 'guardrail_events_total{kind="usage_row_lost"} 1' in ctx.metrics()
    assert ctx.client.get("/healthz").status_code == 200


def test_exhausted_pool_is_reported_and_recovers(postgres):
    database = PostgresDatabase(postgres.app_url, pool_size=1, wait_seconds=0.2)
    repo = TenantRepository(database, TENANT_A)
    with database.transaction(TENANT_B):
        with pytest.raises(DatabaseUnavailable):
            repo.list_documents()
    assert repo.list_documents() == []
    database.close()


@pytest.mark.parametrize("text", ["nul \x00 inside", "half a pair \ud800"])
def test_text_the_database_cannot_store_is_a_422_not_a_500(ctx, text):
    body = json.dumps({"title": "t", "content": text})  # escapes, as a client could send them
    r = ctx.client.post("/v1/documents", content=body,
                        headers={**ctx.auth(), "content-type": "application/json"})
    assert r.status_code == 422, r.text


def test_nul_in_an_id_is_an_ordinary_404(ctx):
    assert ctx.client.get("/v1/documents/%00", headers=ctx.auth()).status_code == 404
    assert ctx.client.delete("/v1/documents/a%00b", headers=ctx.auth()).status_code == 404
    r = ctx.client.post("/v1/summarize", json={"document_ids": ["\x00"]}, headers=ctx.auth())
    assert r.status_code == 404


def test_metrics_need_the_operator_token(ctx, make_ctx):
    get = ctx.client.get
    assert get("/metrics").status_code == 401
    assert get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert get("/metrics", headers=ctx.auth(role="admin")).status_code == 401  # tenant admin, not operator
    assert get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"}).status_code == 200
    off = make_ctx(metrics_token="")
    assert off.client.get("/metrics", headers={"Authorization": "Bearer "}).status_code == 404


def test_service_refuses_the_published_signing_key(tmp_path):
    path = str(tmp_path / "x.db")
    with pytest.raises(RuntimeError, match="JWT_SIGNING_KEYS"):
        create_app(Settings(db_path=path, signing_keys=_parse_keys(DEV_KEY), allow_dev_key=False))
    renamed = _parse_keys("prod:" + DEV_KEY.partition(":")[2])  # same secret under another name
    with pytest.raises(RuntimeError):
        create_app(Settings(db_path=path, signing_keys=renamed, allow_dev_key=False))


def test_older_sqlite_file_gets_its_tenants_listed(tmp_path):
    path = str(tmp_path / "old.db")
    db.init_db(path)
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO documents VALUES ('1', ?, 't', 'c', 'u', '2026-01-01T00:00:00.000000Z', '[]')",
                 (TENANT_B,))
    conn.execute("DROP TABLE tenants")
    conn.commit()
    conn.close()
    assert TenantRepository(SqliteDatabase(path), TENANT_A).other_tenant_ids() == [TENANT_B]


def test_anthropic_adapter_against_a_faked_http_answer(monkeypatch):
    """Checks the request we build and the counts we read. It never reaches the real API."""
    import anthropic

    from app.llm import AnthropicModel
    sent = {}

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.update(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn",
            "stop_sequence": None, "content": [{"type": "text", "text": "Due on 14 March."}],
            "usage": {"input_tokens": 21, "output_tokens": 7}})

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    model = AnthropicModel("some-model")
    model._client = anthropic.Anthropic(http_client=httpx2.Client(transport=httpx2.MockTransport(answer)))
    result = model.complete("system text", "user text")
    assert sent["system"] == "system text" and sent["model"] == "some-model"
    assert sent["messages"] == [{"role": "user", "content": "user text"}]
    assert (result.text, result.input_tokens, result.output_tokens) == ("Due on 14 March.", 21, 7)
    assert result.tokens_estimated is False
