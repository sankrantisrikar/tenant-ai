"""Shared fixtures. Tenants, users and data are synthetic."""
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.auth import mint_token  # noqa: E402
from app.config import Settings  # noqa: E402
from app.llm import StubModel  # noqa: E402
from app.main import create_app  # noqa: E402

TENANT_A, TENANT_B = "tenant_alder", "tenant_birch"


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
    def __init__(self, tmp_path, model=None, span_exporter=None, **overrides):
        defaults = {"db_path": str(tmp_path / "test.db"), "traces_exporter": "none",
                    "signing_keys": {"k1": "test-signing-key-0123456789-abcdefghij"},
                    "rate_limit_per_minute": 6000, "rate_limit_burst": 1000}
        self.settings = Settings(**{**defaults, **overrides})
        self.model = RecordingModel(model)
        self.app = create_app(self.settings, model=self.model, span_exporter=span_exporter)
        self.client = TestClient(self.app)

    def auth(self, tenant=TENANT_A, user="user-1", role="admin", **kw) -> dict:
        return {"Authorization": f"Bearer {mint_token(self.settings, tenant, user, role, **kw)}"}

    def add_doc(self, tenant, title, content, role="admin") -> dict:
        r = self.client.post("/v1/documents", json={"title": title, "content": content},
                             headers=self.auth(tenant, role=role))
        assert r.status_code == 201, r.text
        return r.json()

    def usage_rows(self) -> list[dict]:
        conn = sqlite3.connect(self.settings.db_path)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM usage ORDER BY id")]
        conn.close()
        return rows


@pytest.fixture
def make_ctx(tmp_path):
    return lambda **overrides: Ctx(tmp_path, **overrides)


@pytest.fixture
def ctx(make_ctx):
    return make_ctx()


@pytest.fixture
def two_tenants(ctx):
    """One document per tenant. Returns (ctx, doc_a, doc_b)."""
    doc_a = ctx.add_doc(TENANT_A, "Alder renewal", "The Alder renewal is due on 14 March.")
    doc_b = ctx.add_doc(TENANT_B, "Birch pricing", "Birch secret discount is 37 percent.")
    return ctx, doc_a, doc_b
