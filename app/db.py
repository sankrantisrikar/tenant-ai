"""Tenant data access. The SQL for tenant data lives here and nowhere else.

Rules enforced here:
  * API code reads and writes tenant data only through TenantRepository.
  * TenantRepository cannot be built without a tenant_id.
  * Every statement it runs filters or inserts on that tenant_id.
  * Every method is one short transaction, so no connection is held during a model call.
OperatorReports is the one cross-tenant reader. Only the operator tools use it.
No API route imports it (a test checks this).

The same SQL runs on SQLite (default, application filter only) and on PostgreSQL
(app/postgres.py, application filter plus row-level security).
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import Settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (id TEXT PRIMARY KEY);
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


ISO = "%Y-%m-%dT%H:%M:%S.%fZ"


def now_iso() -> str:
    return datetime.now(UTC).strftime(ISO)


def month_bounds(month: str) -> tuple[str, str]:
    """'2026-03' -> ('2026-03-01T...', '2026-04-01T...'). Raises ValueError if malformed."""
    start = datetime.strptime(month, "%Y-%m")
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 \
        else start.replace(month=start.month + 1)
    return start.strftime("%Y-%m-%dT00:00:00.000000Z"), end.strftime("%Y-%m-%dT00:00:00.000000Z")


class DatabaseUnavailable(Exception):
    """The database cannot be reached or has no free connection. The API answers 503."""


class Connection(Protocol):
    """What the SQL below needs. Both databases accept '?' for parameters (see postgres.py)."""

    def execute(self, sql: str, params: tuple = ()) -> Any: ...


class Database(Protocol):
    name: str

    def transaction(self, tenant_id: str) -> AbstractContextManager[Connection]:
        """One transaction for one tenant. Commits on success, rolls back on an exception."""

    def close(self) -> None: ...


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
        # Files made before the tenants table existed still need their tenants listed.
        conn.execute("INSERT OR IGNORE INTO tenants (id) SELECT DISTINCT tenant_id FROM documents")
        conn.commit()
    finally:
        conn.close()


class SqliteDatabase:
    """One file. It knows nothing about tenants, so the filter in the SQL is the only layer."""

    name = "sqlite"

    def __init__(self, path: str):
        init_db(path)
        self._path = path

    @contextmanager
    def transaction(self, tenant_id: str) -> Iterator[Connection]:
        conn = connect(self._path)
        try:
            with conn:  # commit or roll back
                yield conn
        finally:
            conn.close()

    def close(self) -> None:
        """Connections are closed after each transaction."""


def open_database(settings: Settings) -> Database:
    if settings.database_url:
        from .postgres import PostgresDatabase
        return PostgresDatabase(settings.database_url, settings.db_pool_size)
    return SqliteDatabase(settings.db_path)


@contextmanager
def operator_connection(settings: Settings) -> Iterator[Connection]:
    """Connection for OperatorReports. On PostgreSQL it is a separate role (billing_reader)
    that can read usage for every tenant and cannot read documents."""
    if settings.database_url:
        from .postgres import connect_operator
        with connect_operator(settings.operator_database_url) as conn:
            yield conn
        return
    conn = connect(settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def is_storable(text: str) -> bool:
    """False for text PostgreSQL cannot store: NUL characters and unpaired surrogates."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return "\x00" not in text


def _iso(value: str | datetime) -> str:
    """SQLite returns the text that was stored. PostgreSQL returns a datetime."""
    return value if isinstance(value, str) else value.astimezone(UTC).strftime(ISO)


def _doc(row: Any, with_content: bool = True) -> dict:
    flags = row["injection_flags"]
    doc = {"id": row["id"], "title": row["title"], "created_by": row["created_by"],
           "created_at": _iso(row["created_at"]),
           "injection_flags": json.loads(flags) if isinstance(flags, str) else flags}
    if with_content:
        doc["content"] = row["content"]
    return doc


class TenantRepository:
    """All tenant-scoped data access. There is no method that looks up by id alone."""

    def __init__(self, database: Database, tenant_id: str):
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("TenantRepository requires a non-empty tenant_id")
        self._database = database
        self.tenant_id = tenant_id

    # documents -----------------------------------------------------------
    def add_document(self, title: str, content: str, created_by: str, flags: list[str]) -> dict:
        doc_id = uuid.uuid4().hex  # random ids, so ids cannot be enumerated
        with self._database.transaction(self.tenant_id) as conn:
            conn.execute("INSERT INTO tenants (id) VALUES (?) ON CONFLICT DO NOTHING", (self.tenant_id,))
            conn.execute(
                "INSERT INTO documents (id, tenant_id, title, content, created_by, created_at,"
                " injection_flags) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (doc_id, self.tenant_id, title, content, created_by, now_iso(), json.dumps(flags)))
        return self.get_document(doc_id)

    def get_document(self, doc_id: str) -> dict | None:
        if not is_storable(doc_id):
            return None  # no such id can exist, and PostgreSQL would raise instead of answering
        with self._database.transaction(self.tenant_id) as conn:
            row = conn.execute("SELECT * FROM documents WHERE tenant_id = ? AND id = ?",
                               (self.tenant_id, doc_id)).fetchone()
        return _doc(row) if row else None

    def list_documents(self, limit: int = 100, with_content: bool = False) -> list[dict]:
        with self._database.transaction(self.tenant_id) as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE tenant_id = ? ORDER BY created_at DESC, id LIMIT ?",
                (self.tenant_id, limit)).fetchall()
        return [_doc(r, with_content) for r in rows]

    def delete_document(self, doc_id: str) -> bool:
        if not is_storable(doc_id):
            return False
        with self._database.transaction(self.tenant_id) as conn:
            cur = conn.execute("DELETE FROM documents WHERE tenant_id = ? AND id = ?",
                               (self.tenant_id, doc_id))
            return cur.rowcount > 0

    # usage ---------------------------------------------------------------
    def record_usage(self, *, user_id: str, request_id: str, method: str, route: str,
                     status: int, latency_ms: float, model: str = "", input_tokens: int = 0,
                     output_tokens: int = 0, tokens_estimated: bool = False) -> None:
        with self._database.transaction(self.tenant_id) as conn:
            conn.execute(
                "INSERT INTO usage (ts, tenant_id, user_id, request_id, method, route, status, model,"
                " input_tokens, output_tokens, tokens_estimated, latency_ms)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now_iso(), self.tenant_id, user_id, request_id, method, route, status, model,
                 input_tokens, output_tokens, tokens_estimated, latency_ms))

    def usage_by_model(self, month: str) -> list[dict]:
        start, end = month_bounds(month)
        with self._database.transaction(self.tenant_id) as conn:
            rows = conn.execute(_USAGE_SQL + " WHERE tenant_id = ? AND ts >= ? AND ts < ?"
                                " GROUP BY tenant_id, model ORDER BY model",
                                (self.tenant_id, start, end)).fetchall()
        return [dict(r) for r in rows]

    def other_tenant_ids(self) -> list[str]:
        """Identifiers of the other tenants, and nothing else about them.
        The output leak check needs these to spot another tenant's id in a response.
        The tenants table is the one table row-level security lets every tenant read."""
        with self._database.transaction(self.tenant_id) as conn:
            rows = conn.execute("SELECT id FROM tenants WHERE id <> ?",
                                (self.tenant_id,)).fetchall()
        return [r["id"] for r in rows]


_USAGE_SQL = (
    "SELECT tenant_id, model, COUNT(*) AS requests,"
    " SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,"
    " MAX(CASE WHEN tokens_estimated THEN 1 ELSE 0 END) AS tokens_estimated FROM usage")


class OperatorReports:
    """Cross-tenant reads for the service owner's tools. Never used by API routes."""

    def __init__(self, conn: Connection):
        self._conn = conn

    def usage_by_tenant_and_model(self, month: str) -> list[dict]:
        start, end = month_bounds(month)
        rows = self._conn.execute(_USAGE_SQL + " WHERE ts >= ? AND ts < ?"
                                  " GROUP BY tenant_id, model ORDER BY tenant_id, model",
                                  (start, end)).fetchall()
        return [dict(r) for r in rows]

    def requests_since(self, since_iso: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT tenant_id, status, latency_ms FROM usage WHERE ts >= ?", (since_iso,)).fetchall()
        return [dict(r) for r in rows]
