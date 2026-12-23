"""The same database with the application's tenant filter taken out. For tests and the demo only.

It rewrites the SQL on its way to the database, so "tenant_id = <caller>" is always true.
Everything else is the real code. On SQLite this leaks. On PostgreSQL the row-level
security policies still have to hold.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from app.db import Connection, Database

FILTER = "tenant_id = ?"
ALWAYS_TRUE = "CAST(? AS TEXT) IS NOT NULL"  # keeps the parameter count the same


class _Unfiltered:
    def __init__(self, conn: Connection):
        self._conn = conn

    def execute(self, sql: str, params: tuple = ()):
        return self._conn.execute(sql.replace(FILTER, ALWAYS_TRUE), params)


class FilterRemoved:
    def __init__(self, inner: Database):
        self._inner = inner
        self.name = inner.name

    @contextmanager
    def transaction(self, tenant_id: str) -> Iterator[Connection]:
        with self._inner.transaction(tenant_id) as conn:
            yield _Unfiltered(conn)

    def close(self) -> None:
        self._inner.close()
