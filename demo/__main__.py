"""python -m demo              SQLite, no Docker needed
python -m demo --postgres   PostgreSQL in a throwaway container, with the second layer"""
from __future__ import annotations

import argparse
import logging
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import uvicorn
from fastapi import FastAPI

from app import db
from demo.server import create_demo, demo_settings
from scripts.running_service import free_port
from scripts.throwaway_postgres import docker_available, throwaway_postgres


@contextmanager
def sqlite_demo() -> Iterator[FastAPI]:
    with tempfile.TemporaryDirectory() as folder:
        settings = demo_settings(db_path=str(Path(folder) / "demo.db"))

        def empty() -> None:
            conn = db.connect(settings.db_path)
            for table in ("documents", "usage", "tenants"):
                conn.execute(f"DELETE FROM {table}")
            conn.commit()
            conn.close()

        yield create_demo(settings, empty)


@contextmanager
def postgres_demo() -> Iterator[FastAPI]:
    with throwaway_postgres() as pg:
        def empty() -> None:
            with psycopg.connect(pg.admin_url) as conn:
                conn.execute("TRUNCATE documents, usage, tenants")

        yield create_demo(demo_settings(database_url=pg.app_url, operator_database_url=pg.operator_url), empty)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres", action="store_true", help="use PostgreSQL in Docker")
    parser.add_argument("--port", type=int, default=0, help="default: any free port")
    parser.add_argument("--no-open", action="store_true", help="do not open a browser")
    args = parser.parse_args()
    if args.postgres and not docker_available():
        sys.exit("The PostgreSQL demo needs Docker running. Without Docker, use: make demo")
    port = args.port or free_port()
    url = f"http://127.0.0.1:{port}"
    with (postgres_demo() if args.postgres else sqlite_demo()) as app:
        logging.getLogger("mtai").setLevel(logging.ERROR)
        print(f"Tenant AI demo: {url}   (Ctrl+C to stop)", flush=True)
        if not args.no_open:
            threading.Timer(1.0, webbrowser.open, (url,)).start()
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
