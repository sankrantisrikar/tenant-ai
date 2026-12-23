"""Shared fixtures. Tenants, users and data are synthetic.

Every test that uses ctx, make_ctx or two_tenants runs twice: on SQLite and on PostgreSQL.
PostgreSQL comes from TEST_POSTGRES_URL (a superuser on a disposable server) or from a
throwaway Docker container. Without either, those tests are skipped, unless REQUIRE_POSTGRES=1.
"""
import os
import sqlite3
import sys
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.auth import mint_token  # noqa: E402
from app.config import Settings  # noqa: E402
from app.llm import StubModel  # noqa: E402
from app.main import create_app  # noqa: E402
from scripts.throwaway_postgres import create_database, docker_available, throwaway_server  # noqa: E402

TENANT_A, TENANT_B = "tenant_alder", "tenant_birch"
METRICS_TOKEN = "test-metrics-token"


class RecordingModel:
    """Wraps the stub and keeps every prompt, so tests can assert on what the model received."""

    def __init__(self, inner=None):
        self.inner = inner or StubModel()
        self.calls: list[tuple[str, str]] = []

    def complete(self, system, user):
        self.calls.append((system, user))
        return self.inner.complete(system, user)

    @property
    def received(self) -> str:
        return "\n".join(system + "\n" + user for system, user in self.calls)


class Ctx:
    def __init__(self, tmp_path, postgres=None, model=None, span_exporter=None, database=None, **overrides):
        defaults = {"db_path": str(tmp_path / "test.db"), "traces_exporter": "none",
                    "signing_keys": {"k1": "test-signing-key-0123456789-abcdefghij"},
                    "metrics_token": METRICS_TOKEN,
                    "rate_limit_per_minute": 6000, "rate_limit_burst": 1000}
        if postgres:
            defaults |= {"database_url": postgres.app_url, "operator_database_url": postgres.operator_url,
                         "db_pool_size": 4}
        self.postgres = postgres
        self.settings = Settings(**{**defaults, **overrides})
        self.model = RecordingModel(model)
        self.app = create_app(self.settings, model=self.model, span_exporter=span_exporter, database=database)
        self.database = self.app.state.database
        self.client = TestClient(self.app)

    def metrics(self) -> str:
        r = self.client.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
        assert r.status_code == 200
        return r.text

    def script_env(self) -> dict:
        return {"DB_PATH": self.settings.db_path, "DATABASE_URL": self.settings.database_url,
                "OPERATOR_DATABASE_URL": self.settings.operator_database_url, "PATH": "/usr/bin:/bin"}

    def auth(self, tenant=TENANT_A, user="user-1", role="admin", **kw) -> dict:
        return {"Authorization": f"Bearer {mint_token(self.settings, tenant, user, role, **kw)}"}

    def add_doc(self, tenant, title, content, role="admin") -> dict:
        r = self.client.post("/v1/documents", json={"title": title, "content": content},
                             headers=self.auth(tenant, role=role))
        assert r.status_code == 201, r.text
        return r.json()

    def usage_rows(self) -> list[dict]:
        """Every row for every tenant, read past the service as an administrator."""
        if self.postgres:
            with psycopg.connect(self.postgres.admin_url, row_factory=psycopg.rows.dict_row) as conn:
                return conn.execute("SELECT * FROM usage ORDER BY id").fetchall()
        conn = sqlite3.connect(self.settings.db_path)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM usage ORDER BY id")]
        conn.close()
        return rows


@pytest.fixture(scope="session")
def postgres_database():
    if url := os.getenv("TEST_POSTGRES_URL"):
        yield create_database(url)
    elif docker_available():
        with throwaway_server(durable=False) as url:
            yield create_database(url)
    elif os.getenv("REQUIRE_POSTGRES") == "1":
        pytest.fail("PostgreSQL is required: set TEST_POSTGRES_URL or start Docker")
    else:
        pytest.skip("no PostgreSQL: set TEST_POSTGRES_URL or start Docker")


@pytest.fixture
def postgres(postgres_database):
    """The same database for every test, emptied first."""
    with psycopg.connect(postgres_database.admin_url) as conn:
        conn.execute("TRUNCATE documents, usage, tenants")
    return postgres_database


@pytest.fixture(params=["sqlite", "postgres"])
def backend(request):
    """None for SQLite, or the PostgreSQL connection details."""
    return request.getfixturevalue("postgres") if request.param == "postgres" else None


@pytest.fixture
def make_ctx(tmp_path, backend):
    made = []

    def make(**overrides):
        made.append(Ctx(tmp_path, backend, **overrides))
        return made[-1]

    yield make
    for ctx in made:
        ctx.database.close()


@pytest.fixture
def ctx(make_ctx):
    return make_ctx()


@pytest.fixture
def two_tenants(ctx):
    """One document per tenant. Returns (ctx, doc_a, doc_b)."""
    doc_a = ctx.add_doc(TENANT_A, "Alder renewal", "The Alder renewal is due on 14 March.")
    doc_b = ctx.add_doc(TENANT_B, "Birch pricing", "Birch secret discount is 37 percent.")
    return ctx, doc_a, doc_b
