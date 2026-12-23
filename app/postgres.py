"""PostgreSQL adapter. Every transaction names its tenant, and row-level security does the rest.

Three rules make the database a second layer, independent of the SQL in db.py:
  * The service connects as a role that row-level security applies to. It refuses to start
    as a superuser, a BYPASSRLS role, or a member of the role that owns the tables.
  * The tenant is set with set_config(..., is_local => true). PostgreSQL forgets it when the
    transaction ends, so a pooled connection cannot carry it into the next request.
  * With no tenant set, the policies match nothing.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from .db import Connection, DatabaseUnavailable

TENANT_TABLES = ("documents", "usage", "tenants")

_ROLE_SQL = "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
_TABLE_SQL = """
SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity AS protected,
       pg_has_role(current_user, c.relowner, 'MEMBER') AS is_owner
FROM pg_class c WHERE c.oid = ANY (ARRAY(SELECT to_regclass(t) FROM unnest(%s::text[]) AS t))
"""


class UnsafeDatabaseRole(RuntimeError):
    """Row-level security would not protect tenants on this connection."""


class _Connection:
    """Lets the shared SQL in db.py use '?' for parameters. Psycopg expects '%s'."""

    def __init__(self, conn: psycopg.Connection):
        self._conn = conn

    def execute(self, sql: str, params: tuple = ()) -> psycopg.Cursor:
        return self._conn.execute(sql.replace("?", "%s"), params)


def check_role(conn: psycopg.Connection) -> None:
    """Raise unless row-level security really applies to the connected role."""
    role = conn.execute(_ROLE_SQL).fetchone()
    if role["rolsuper"] or role["rolbypassrls"]:
        raise UnsafeDatabaseRole(f"role {role['rolname']} bypasses row-level security")
    tables = conn.execute(_TABLE_SQL, (list(TENANT_TABLES),)).fetchall()
    if len(tables) != len(TENANT_TABLES):
        raise UnsafeDatabaseRole("tables are missing: apply sql/postgres_rls.sql as the owner first")
    for table in tables:
        if table["is_owner"]:
            raise UnsafeDatabaseRole(f"role {role['rolname']} can act as the owner of {table['relname']}")
        if not table["protected"]:
            raise UnsafeDatabaseRole(f"row-level security is not forced on {table['relname']}")


class PostgresDatabase:
    name = "postgres"

    def __init__(self, url: str, pool_size: int = 10, wait_seconds: float = 5.0):
        with psycopg.connect(url, row_factory=dict_row, connect_timeout=10) as conn:
            check_role(conn)
        self._pool = ConnectionPool(url, min_size=1, max_size=pool_size, timeout=wait_seconds,
                                    kwargs={"row_factory": dict_row}, open=True)

    @contextmanager
    def transaction(self, tenant_id: str) -> Iterator[Connection]:
        try:
            # The pool commits on success, rolls back on an exception, then takes the connection back.
            with self._pool.connection() as conn:
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                yield _Connection(conn)
        except (PoolTimeout, psycopg.OperationalError) as error:
            raise DatabaseUnavailable(type(error).__name__) from error

    def close(self) -> None:
        self._pool.close()


@contextmanager
def connect_operator(url: str) -> Iterator[Connection]:
    if not url:
        raise ValueError("set OPERATOR_DATABASE_URL to a role that may read usage for every tenant")
    with psycopg.connect(url, row_factory=dict_row, connect_timeout=10) as conn:
        yield _Connection(conn)
