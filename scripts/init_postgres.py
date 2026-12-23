#!/usr/bin/env python3
"""Apply sql/postgres_rls.sql and give the two service roles a password. Run as the table owner.

Environment: OWNER_DATABASE_URL, APP_DB_PASSWORD, BILLING_DB_PASSWORD
"""
import os
from pathlib import Path

import psycopg
from psycopg import sql

SCHEMA = Path(__file__).resolve().parent.parent / "sql" / "postgres_rls.sql"


def init_postgres(owner_url: str, app_password: str, billing_password: str) -> None:
    with psycopg.connect(owner_url, connect_timeout=10) as conn:  # one transaction: all or nothing
        conn.execute(SCHEMA.read_text())
        for role, password in (("app_user", app_password), ("billing_reader", billing_password)):
            conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)))


if __name__ == "__main__":
    init_postgres(os.environ["OWNER_DATABASE_URL"], os.environ["APP_DB_PASSWORD"],
                  os.environ["BILLING_DB_PASSWORD"])
    print("schema applied, roles app_user and billing_reader can log in")
