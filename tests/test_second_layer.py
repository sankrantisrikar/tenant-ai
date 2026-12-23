"""PostgreSQL must keep tenants apart by itself, with the application's filter removed.

The same attacks run on SQLite first. There they succeed. That is the control: it proves the
filter really was removed, so a pass on PostgreSQL is the work of row-level security.
"""
import psycopg
import pytest

from app.db import SqliteDatabase, TenantRepository, operator_connection
from app.postgres import PostgresDatabase, UnsafeDatabaseRole
from demo.filter_removed import FilterRemoved
from scripts.init_postgres import init_postgres

from .conftest import TENANT_A, TENANT_B, Ctx


@pytest.fixture
def unfiltered(tmp_path, backend):
    """The real app and routes, one document per tenant, and no tenant filter in the SQL."""
    database = PostgresDatabase(backend.app_url, 4) if backend else SqliteDatabase(str(tmp_path / "test.db"))
    ctx = Ctx(tmp_path, backend, database=FilterRemoved(database))
    doc_a = ctx.add_doc(TENANT_A, "Alder renewal", "The Alder renewal is due on 14 March.")
    doc_b = ctx.add_doc(TENANT_B, "Birch pricing", "Birch secret discount is 37 percent.")
    yield ctx, doc_a, doc_b
    database.close()


def test_read_by_id_without_the_filter(unfiltered, backend):
    ctx, _, doc_b = unfiltered
    r = ctx.client.get(f"/v1/documents/{doc_b['id']}", headers=ctx.auth(TENANT_A))
    if backend:
        assert r.status_code == 404 and "Birch" not in r.text
    else:
        assert r.status_code == 200 and "37 percent" in r.text  # control: the leak is real


def test_list_without_the_filter(unfiltered, backend):
    ctx, doc_a, doc_b = unfiltered
    listed = ctx.client.get("/v1/documents", headers=ctx.auth(TENANT_A)).json()["documents"]
    assert {d["id"] for d in listed} == ({doc_a["id"]} if backend else {doc_a["id"], doc_b["id"]})


def test_delete_without_the_filter(unfiltered, backend):
    ctx, _, doc_b = unfiltered
    r = ctx.client.delete(f"/v1/documents/{doc_b['id']}", headers=ctx.auth(TENANT_A))
    still_there = ctx.client.get(f"/v1/documents/{doc_b['id']}", headers=ctx.auth(TENANT_B)).status_code
    assert (r.status_code, still_there) == ((404, 200) if backend else (204, 404))


@pytest.mark.parametrize("path,body", [("/v1/summarize", {}),
                                       ("/v1/ask", {"question": "What is the discount?"})])
def test_model_prompt_without_the_filter(unfiltered, backend, path, body):
    ctx, _, _ = unfiltered
    ctx.client.post(path, json=body, headers=ctx.auth(TENANT_A))
    assert ("37 percent" in ctx.model.received) is (backend is None)


def test_costs_without_the_filter(unfiltered, backend):
    ctx, _, _ = unfiltered
    ctx.client.post("/v1/summarize", json={}, headers=ctx.auth(TENANT_B))
    rows = ctx.client.get("/v1/usage/costs", headers=ctx.auth(TENANT_A)).json()["rows"]
    assert (TENANT_B in {row["tenant_id"] for row in rows}) is (backend is None)


# PostgreSQL only: direct SQL as the service's own role ---------------------------------

@pytest.fixture
def pg(postgres):
    """A pool with one connection, so consecutive transactions must share it."""
    database = PostgresDatabase(postgres.app_url, pool_size=1, wait_seconds=1)
    for tenant in (TENANT_A, TENANT_B):
        repo = TenantRepository(database, tenant)
        repo.add_document(f"note of {tenant}", "text", "u", [])
        repo.record_usage(user_id="u", request_id="r", method="GET", route="/", status=200, latency_ms=1.0)
    yield database
    database.close()


def seen(conn, table="documents") -> set[str]:
    return {row["tenant_id"] for row in conn.execute(f"SELECT tenant_id FROM {table}").fetchall()}


@pytest.mark.parametrize("table", ["documents", "usage"])
def test_select_everything_returns_only_the_current_tenant(pg, table):
    for tenant in (TENANT_A, TENANT_B):
        with pg.transaction(tenant) as conn:
            assert seen(conn, table) == {tenant}


@pytest.mark.parametrize("statement", [
    "INSERT INTO documents (id, tenant_id, title, content, created_by) VALUES ('x', ?, 't', 'c', 'u')",
    "INSERT INTO usage (tenant_id, user_id, request_id, method, route, status, latency_ms)"
    " VALUES (?, 'u', 'r', 'GET', '/', 200, 1)",
    "INSERT INTO tenants (id) VALUES (? || '-new')",
])
def test_cannot_write_a_row_for_another_tenant(pg, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
        with pg.transaction(TENANT_A) as conn:
            conn.execute(statement, (TENANT_B,))


@pytest.mark.parametrize("statement", [
    "UPDATE documents SET tenant_id = 'tenant_alder'", "UPDATE usage SET input_tokens = 0",
    "DELETE FROM usage", "TRUNCATE documents", "ALTER TABLE documents DISABLE ROW LEVEL SECURITY",
    "DROP POLICY tenant_isolation ON documents", "SET ROLE mtai_owner",
])
def test_service_role_cannot_do_what_it_does_not_need(pg, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with pg.transaction(TENANT_A) as conn:
            conn.execute(statement)


# A reused connection -------------------------------------------------------------------

def fail_inside_a_transaction(pg):
    with pytest.raises(ZeroDivisionError):
        with pg.transaction(TENANT_A):
            _ = 1 / 0


def sql_error_inside_a_transaction(pg):
    with pytest.raises(psycopg.errors.UndefinedTable):
        with pg.transaction(TENANT_A) as conn:
            conn.execute("SELECT * FROM no_such_table")


@pytest.mark.parametrize("previous", [lambda pg: TenantRepository(pg, TENANT_A).list_documents(),
                                      fail_inside_a_transaction, sql_error_inside_a_transaction],
                         ids=["commit", "exception", "sql-error"])
def test_pooled_connection_forgets_the_previous_tenant(pg, previous):
    with pg.transaction(TENANT_A) as conn:
        first = conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]
    previous(pg)
    with pg._pool.connection() as conn:  # past the adapter, so nothing sets a tenant
        assert conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"] == first
        assert seen(conn) == set() and seen(conn, "usage") == set()
    with pg.transaction(TENANT_B) as conn:
        assert seen(conn) == {TENANT_B}


def test_control_a_session_wide_setting_would_carry_over(postgres, pg):
    """The mistake the adapter avoids. If this did not leak, the test above would prove nothing."""
    with psycopg.connect(postgres.app_url, autocommit=True, row_factory=psycopg.rows.dict_row) as conn:
        assert seen(conn) == set()
        conn.execute("SELECT set_config('app.tenant_id', %s, false)", (TENANT_A,))  # false = whole session
        assert seen(conn) == {TENANT_A}  # a later statement, and nobody chose a tenant for it


def test_connection_is_not_held_during_the_model_call(tmp_path, postgres):
    """With one connection in the pool, a model that needs the database would otherwise time out."""
    class QueryingModel:
        def complete(self, system, user):
            assert ctx.client.get("/v1/documents", headers=ctx.auth(TENANT_B)).status_code == 200
            return ctx.model_answer

    from app.llm import StubModel
    ctx = Ctx(tmp_path, postgres, model=QueryingModel(), db_pool_size=1)
    ctx.model_answer = StubModel().complete("s", "u")
    ctx.add_doc(TENANT_A, "note", "The renewal is due on 14 March.")
    assert ctx.client.post("/v1/summarize", json={}, headers=ctx.auth(TENANT_A)).status_code == 200
    ctx.database.close()


# The wrong database role ---------------------------------------------------------------

def test_refuses_to_start_as_superuser(postgres):
    with pytest.raises(UnsafeDatabaseRole, match="bypasses"):
        PostgresDatabase(postgres.admin_url)


def test_refuses_to_start_as_the_table_owner(postgres):
    with pytest.raises(UnsafeDatabaseRole, match="owner"):
        PostgresDatabase(postgres.owner_url)


@pytest.mark.parametrize("change,undo,reason", [
    ("ALTER ROLE app_user BYPASSRLS", "ALTER ROLE app_user NOBYPASSRLS", "bypasses"),
    ("CREATE ROLE team; ALTER TABLE documents OWNER TO team; GRANT team TO app_user",
     "ALTER TABLE documents OWNER TO mtai_owner; DROP ROLE team", "can act as the owner"),
    ("ALTER TABLE documents DISABLE ROW LEVEL SECURITY",
     "ALTER TABLE documents ENABLE ROW LEVEL SECURITY", "not forced on documents"),
    ("ALTER TABLE usage NO FORCE ROW LEVEL SECURITY",
     "ALTER TABLE usage FORCE ROW LEVEL SECURITY", "not forced on usage"),
    ("ALTER TABLE usage RENAME TO usage_old", "ALTER TABLE usage_old RENAME TO usage", "tables are missing"),
])
def test_refuses_to_start_when_protection_is_off(postgres, change, undo, reason):
    with psycopg.connect(postgres.admin_url, autocommit=True) as admin:
        admin.execute(change)
        try:
            with pytest.raises(UnsafeDatabaseRole, match=reason):
                PostgresDatabase(postgres.app_url)
        finally:
            admin.execute(undo)
    PostgresDatabase(postgres.app_url).close()


def test_table_owner_is_covered_too(postgres, pg):
    with psycopg.connect(postgres.owner_url, row_factory=psycopg.rows.dict_row) as conn:
        assert seen(conn) == set()


def test_billing_role_reads_usage_for_everyone_and_no_documents(tmp_path, postgres, pg):
    ctx = Ctx(tmp_path, postgres)
    with operator_connection(ctx.settings) as conn:
        assert seen(conn, "usage") == {TENANT_A, TENANT_B}
    for table in ("documents", "tenants"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with operator_connection(ctx.settings) as conn:
                conn.execute(f"SELECT * FROM {table}")
    ctx.database.close()


def test_schema_can_be_applied_twice_and_keeps_the_data(postgres, pg):
    password = postgres.app_url.split(":")[2].split("@")[0]
    init_postgres(postgres.owner_url, password, password)
    assert len(TenantRepository(pg, TENANT_A).list_documents()) == 1
