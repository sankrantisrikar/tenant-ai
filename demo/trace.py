"""Records the SQL each request sent and how many rows came back, so the demo can show
which layer refused. It wraps the real database and changes nothing."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager

from app.db import Connection, Database
from app.observability import request_id_var
from demo.filter_removed import FILTER

KEEP_REQUESTS = 500


class _Counted:
    """A cursor that notes how many rows the caller received."""

    def __init__(self, cursor, entry: dict):
        self._cursor, self._entry = cursor, entry
        self.rowcount = cursor.rowcount

    def fetchone(self):
        row = self._cursor.fetchone()
        self._entry["rows"] = int(row is not None)
        return row

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._entry["rows"] = len(rows)
        return rows


class _TracedConnection:
    def __init__(self, conn: Connection, statements: list[dict]):
        self._conn, self._statements = conn, statements

    def execute(self, sql: str, params: tuple = ()):
        entry = {"sql": sql, "rows": None}
        self._statements.append(entry)
        return _Counted(self._conn.execute(sql, params), entry)


class Traced:
    def __init__(self, inner: Database):
        self._inner = inner
        self.name = inner.name
        self.requests: OrderedDict[str, list[dict]] = OrderedDict()

    @contextmanager
    def transaction(self, tenant_id: str) -> Iterator[Connection]:
        statements = self.requests.setdefault(request_id_var.get(), [])
        while len(self.requests) > KEEP_REQUESTS:
            self.requests.popitem(last=False)
        with self._inner.transaction(tenant_id) as conn:
            yield _TracedConnection(conn, statements)

    def close(self) -> None:
        self._inner.close()


def explain_note_request(status: int, statements: list[dict], database: str) -> dict:
    """What happened at each layer when one note was requested. Read from the evidence:
    the status, the SQL that was really sent, and the rows that came back."""
    layers = {"token": "passed", "quota": "passed", "filter": "not reached", "policy": "not reached"}
    if status == 401:
        return {"layers": {**layers, "token": "stopped", "quota": "not reached"}, "statement": None}
    if status == 429:
        return {"layers": {**layers, "quota": "stopped"}, "statement": None}
    lookup = next(s for s in statements if s["sql"].startswith("SELECT * FROM documents"))
    found, filtered = bool(lookup["rows"]), FILTER in lookup["sql"]
    if filtered:
        layers["filter"] = "passed" if found else "stopped"
    else:
        layers["filter"] = "removed"
    if database != "postgres":
        layers["policy"] = "missing"
    elif found:
        layers["policy"] = "passed"
    else:
        layers["policy"] = "also on" if filtered else "stopped"
    return {"layers": layers, "statement": lookup}
