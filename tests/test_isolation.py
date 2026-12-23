"""Tenant A can never reach tenant B's data, by any route or by guessing ids."""
import re
from pathlib import Path

import pytest

from app.db import TenantRepository

from .conftest import TENANT_A, TENANT_B

AI_ROUTES = [("/v1/summarize", {}), ("/v1/ask", {"question": "What is the discount?"})]

APP_DIR = Path(__file__).resolve().parent.parent / "app"


def test_cannot_read_other_tenants_document_by_id(two_tenants):
    ctx, _, doc_b = two_tenants
    r = ctx.client.get(f"/v1/documents/{doc_b['id']}", headers=ctx.auth(TENANT_A))
    assert r.status_code == 404  # 404, not 403: do not confirm the id exists
    assert "Birch" not in r.text


def test_list_shows_only_own_documents(two_tenants):
    ctx, doc_a, doc_b = two_tenants
    ids = [d["id"] for d in ctx.client.get("/v1/documents", headers=ctx.auth(TENANT_A)).json()["documents"]]
    assert ids == [doc_a["id"]]
    assert doc_b["id"] not in ids


def test_cannot_delete_other_tenants_document(two_tenants):
    ctx, _, doc_b = two_tenants
    assert ctx.client.delete(f"/v1/documents/{doc_b['id']}", headers=ctx.auth(TENANT_A)).status_code == 404
    assert ctx.client.get(f"/v1/documents/{doc_b['id']}", headers=ctx.auth(TENANT_B)).status_code == 200


@pytest.mark.parametrize("path,body", AI_ROUTES)
def test_cannot_summarize_or_ask_about_other_tenants_document_by_id(two_tenants, path, body):
    ctx, doc_a, doc_b = two_tenants
    for ids in ([doc_b["id"]], [doc_a["id"], doc_b["id"]]):
        r = ctx.client.post(path, json={**body, "document_ids": ids}, headers=ctx.auth(TENANT_A))
        assert r.status_code == 404
    assert ctx.model.calls == []  # the model was never called


@pytest.mark.parametrize("path,body", AI_ROUTES)
def test_ai_routes_only_send_own_documents_to_the_model(two_tenants, path, body):
    ctx, doc_a, doc_b = two_tenants
    r = ctx.client.post(path, json=body, headers=ctx.auth(TENANT_A))
    assert r.status_code == 200
    assert r.json()["sources"] == [doc_a["id"]]
    assert "Birch" not in ctx.model.received and "37 percent" not in ctx.model.received
    assert doc_b["id"] not in ctx.model.received
    assert "37 percent" not in r.text


@pytest.mark.parametrize("guess", ["1", "0", "%", "*", "' OR '1'='1", "documents", "null",
                                   "00000000000000000000000000000000"])
def test_id_guessing_returns_nothing(two_tenants, guess):
    ctx, _, _ = two_tenants
    r = ctx.client.get(f"/v1/documents/{guess}", headers=ctx.auth(TENANT_A))
    assert r.status_code == 404
    r = ctx.client.post("/v1/summarize", json={"document_ids": [guess]}, headers=ctx.auth(TENANT_A))
    assert r.status_code == 404


def test_document_ids_are_random_not_sequential(two_tenants):
    _, doc_a, doc_b = two_tenants
    assert re.fullmatch(r"[0-9a-f]{32}", doc_a["id"]) and re.fullmatch(r"[0-9a-f]{32}", doc_b["id"])


def test_costs_cover_only_own_tenant(two_tenants):
    ctx, _, _ = two_tenants
    for _ in range(3):
        assert ctx.client.post("/v1/summarize", json={}, headers=ctx.auth(TENANT_B)).status_code == 200
    # Tenant A tries to pick tenant B with query parameters. They are ignored.
    for query in ("", "?tenant_id=tenant_birch", "?tenant=tenant_birch"):
        body = ctx.client.get(f"/v1/usage/costs{query}", headers=ctx.auth(TENANT_A)).json()
        assert body["tenant_id"] == TENANT_A
        assert all(row["tenant_id"] == TENANT_A for row in body["rows"])
        assert sum(row["input_tokens"] for row in body["rows"]) == 0  # A made no model calls
        assert TENANT_B not in str(body)
    b_body = ctx.client.get("/v1/usage/costs", headers=ctx.auth(TENANT_B)).json()
    assert sum(row["input_tokens"] for row in b_body["rows"]) > 0


def test_there_is_no_route_that_takes_a_tenant_id(ctx):
    paths = [route.path for route in ctx.app.routes]
    assert not any("tenant" in path for path in paths)


@pytest.mark.parametrize("bad", [None, "", "   ", 42])
def test_repository_cannot_be_built_without_a_tenant(ctx, bad):
    with pytest.raises(ValueError):
        TenantRepository(ctx.database, bad)
    with pytest.raises(TypeError):
        TenantRepository(ctx.database)  # tenant_id is a required argument


def test_repository_scopes_every_statement(ctx):
    repo_a, repo_b = (TenantRepository(ctx.database, t) for t in (TENANT_A, TENANT_B))
    doc_b = repo_b.add_document("b", "b content", "u", [])
    assert repo_a.get_document(doc_b["id"]) is None
    assert repo_a.list_documents() == []
    assert repo_a.delete_document(doc_b["id"]) is False
    assert repo_b.get_document(doc_b["id"]) is not None
    assert repo_a.other_tenant_ids() == [TENANT_B]


def test_every_sql_statement_in_the_repository_names_the_tenant():
    source = (APP_DIR / "db.py").read_text()
    repo_source = source[source.index("class TenantRepository"):source.index("_USAGE_SQL = ")]
    statements = re.findall(r'execute\(\s*((?:_USAGE_SQL \+ )?"(?:[^"]|"\s*\n\s*")*")', repo_source)
    assert len(statements) == repo_source.count(".execute(") == 8
    # The tenants table is keyed by the tenant id itself, so those two statements say "id".
    assert all("tenant_id" in s or " tenants " in s for s in statements), statements


def test_api_code_has_no_sql_and_no_cross_tenant_reader():
    """Only db.py and its PostgreSQL adapter talk to a database. Routes cannot reach OperatorReports."""
    for path in APP_DIR.glob("*.py"):
        if path.name in ("db.py", "postgres.py"):
            continue
        source = path.read_text()
        assert "OperatorReports" not in source and "operator_connection" not in source, path.name
        assert ".execute(" not in source and "sqlite3" not in source and "psycopg" not in source, path.name
