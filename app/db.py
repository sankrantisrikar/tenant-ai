"""The only module that talks to the database.

Rules enforced here:
  * API code reads and writes tenant data only through TenantRepository.
  * TenantRepository cannot be built without a tenant_id.
  * Every statement it runs filters or inserts on that tenant_id.
OperatorReports is the one cross-tenant reader. Only the CLI scripts use it.
No API route imports it (a test checks this).

SQLite is the default store. The production path is PostgreSQL with row-level
security, see sql/postgres_rls.sql (not run in this repository's test setup).
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    injection_flags TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_documents_tenant ON documents (tenant_id, created_at);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    method TEXT NOT NULL,
    route TEXT NOT NULL,
    status INTEGER NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    tokens_estimated INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_tenant_ts ON usage (tenant_id, ts);
"""


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def month_bounds(month: str) -> tuple[str, str]:
    """'2026-03' -> ('2026-03-01T...', '2026-04-01T...'). Raises ValueError if malformed."""
    start = datetime.strptime(month, "%Y-%m")
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 \
        else start.replace(month=start.month + 1)
    return start.strftime("%Y-%m-%dT00:00:00.000000Z"), end.strftime("%Y-%m-%dT00:00:00.000000Z")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(path: str) -> None:
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _doc(row: sqlite3.Row, with_content: bool = True) -> dict:
    doc = {"id": row["id"], "title": row["title"], "created_by": row["created_by"],
           "created_at": row["created_at"], "injection_flags": json.loads(row["injection_flags"])}
    if with_content:
        doc["content"] = row["content"]
    return doc


class TenantRepository:
    """All tenant-scoped data access. There is no method that looks up by id alone."""

    def __init__(self, conn: sqlite3.Connection, tenant_id: str):
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("TenantRepository requires a non-empty tenant_id")
        self._conn = conn
        self.tenant_id = tenant_id

    # documents -----------------------------------------------------------
    def add_document(self, title: str, content: str, created_by: str, flags: list[str]) -> dict:
        doc_id = uuid.uuid4().hex  # random ids, so ids cannot be enumerated
        self._conn.execute(
            "INSERT INTO documents (id, tenant_id, title, content, created_by, created_at,"
            " injection_flags) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (doc_id, self.tenant_id, title, content, created_by, now_iso(), json.dumps(flags)))
        self._conn.commit()
        return self.get_document(doc_id)

    def get_document(self, doc_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM documents WHERE tenant_id = ? AND id = ?",
            (self.tenant_id, doc_id)).fetchone()
        return _doc(row) if row else None

    def list_documents(self, limit: int = 100, with_content: bool = False) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM documents WHERE tenant_id = ? ORDER BY created_at DESC, id LIMIT ?",
            (self.tenant_id, limit)).fetchall()
        return [_doc(r, with_content) for r in rows]

    def delete_document(self, doc_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM documents WHERE tenant_id = ? AND id = ?",
                                 (self.tenant_id, doc_id))
        self._conn.commit()
        return cur.rowcount > 0

    # usage ---------------------------------------------------------------
    def record_usage(self, *, user_id: str, request_id: str, method: str, route: str,
                     status: int, latency_ms: float, model: str = "", input_tokens: int = 0,
                     output_tokens: int = 0, tokens_estimated: bool = False) -> None:
        self._conn.execute(
            "INSERT INTO usage (ts, tenant_id, user_id, request_id, method, route, status, model,"
            " input_tokens, output_tokens, tokens_estimated, latency_ms)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), self.tenant_id, user_id, request_id, method, route, status, model,
             input_tokens, output_tokens, int(tokens_estimated), latency_ms))
        self._conn.commit()

    def usage_by_model(self, month: str) -> list[dict]:
        start, end = month_bounds(month)
        rows = self._conn.execute(_USAGE_SQL + " WHERE tenant_id = ? AND ts >= ? AND ts < ?"
                                  " GROUP BY tenant_id, model ORDER BY model",
                                  (self.tenant_id, start, end)).fetchall()
        return [dict(r) for r in rows]

    def other_tenant_ids(self) -> list[str]:
        """Identifiers of the other tenants, and nothing else about them.
        The output leak check needs these to spot another tenant's id in a response."""
        rows = self._conn.execute(
            "SELECT DISTINCT tenant_id FROM documents WHERE tenant_id <> ?", (self.tenant_id,))
        return [r[0] for r in rows]


_USAGE_SQL = (
    "SELECT tenant_id, model, COUNT(*) AS requests,"
    " SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,"
    " MAX(tokens_estimated) AS tokens_estimated FROM usage")


class OperatorReports:
    """Cross-tenant reads for the service owner's CLI tools. Never used by API routes."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def usage_by_tenant_and_model(self, month: str) -> list[dict]:
        start, end = month_bounds(month)
        rows = self._conn.execute(_USAGE_SQL + " WHERE ts >= ? AND ts < ?"
                                  " GROUP BY tenant_id, model ORDER BY tenant_id, model",
                                  (start, end)).fetchall()
        return [dict(r) for r in rows]

    def requests_since(self, since_iso: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT status, latency_ms FROM usage WHERE ts >= ?", (since_iso,)).fetchall()
        return [dict(r) for r in rows]
