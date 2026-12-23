"""A PostgreSQL server for one test, demo or benchmark run. Needs Docker, and removes itself.

The server gets a table owner that is not a superuser, so the setup matches a real one:
  postgres        superuser, used only to create the owner and the database
  mtai_owner      owns the tables
  app_user        the API. Row-level security applies to it
  billing_reader  the finance report
"""
from __future__ import annotations

import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from .init_postgres import init_postgres

IMAGE = "postgres:16-alpine"


@dataclass(frozen=True)
class Postgres:
    admin_url: str  # superuser, connected to the application database
    owner_url: str
    app_url: str
    operator_url: str


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def _with(url: str, database: str, user: str = "", password: str = "") -> str:
    parts = urlsplit(url)
    login = f"{user}:{password}@{parts.hostname}:{parts.port}" if user else parts.netloc
    return urlunsplit((parts.scheme, login, "/" + database, parts.query, ""))


def create_database(server_url: str) -> Postgres:
    """Create a fresh database on a disposable server. Roles are server-wide, so their
    passwords are reset. Never point this at a server that anything else uses."""
    name, password = f"mtai_{secrets.token_hex(4)}", secrets.token_hex(16)
    with psycopg.connect(server_url, autocommit=True, connect_timeout=10) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'mtai_owner'").fetchone():
            conn.execute("CREATE ROLE mtai_owner CREATEROLE")
        conn.execute(sql.SQL("ALTER ROLE mtai_owner LOGIN PASSWORD {}").format(sql.Literal(password)))
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER mtai_owner").format(sql.Identifier(name)))
    owner_url = _with(server_url, name, "mtai_owner", password)
    init_postgres(owner_url, password, password)
    return Postgres(admin_url=_with(server_url, name), owner_url=owner_url,
                    app_url=_with(server_url, name, "app_user", password),
                    operator_url=_with(server_url, name, "billing_reader", password))


def _docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


@contextmanager
def throwaway_server(durable: bool = True) -> Iterator[str]:
    """Start a container on a free port and yield the superuser URL. Tests pass durable=False
    for speed. Benchmarks keep the default settings."""
    password = secrets.token_hex(16)
    flags = [] if durable else ["-c", "fsync=off", "-c", "synchronous_commit=off"]
    container = _docker("run", "-d", "--rm", "--label", "tenant-ai=throwaway",
                        "-e", f"POSTGRES_PASSWORD={password}", "-p", "127.0.0.1::5432",
                        IMAGE, "postgres", *flags)
    try:
        port = _docker("port", container, "5432/tcp").splitlines()[0].rsplit(":", 1)[1]
        url = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
        _wait_until_ready(url)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", container], capture_output=True)


def _wait_until_ready(url: str, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            psycopg.connect(url, connect_timeout=2).close()
            return
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.25)


@contextmanager
def throwaway_postgres() -> Iterator[Postgres]:
    with throwaway_server() as url:
        yield create_database(url)
