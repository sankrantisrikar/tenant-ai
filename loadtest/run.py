#!/usr/bin/env python3
"""Load test: seed a database, start the service, run Locust, check the ledger, stop everything.

  python loadtest/run.py sqlite      writes loadtest/results-sqlite.json
  python loadtest/run.py postgres    writes loadtest/results-postgres.json
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import db  # noqa: E402
from app.config import Settings  # noqa: E402
from scripts.machine import machine  # noqa: E402
from scripts.running_service import random_signing_key, running_service  # noqa: E402
from scripts.seed import seed  # noqa: E402
from scripts.throwaway_postgres import throwaway_postgres  # noqa: E402

USERS, SECONDS = 16, 60


def run(kind: str, folder: Path, database_env: dict[str, str]) -> None:
    # The tenant quota is raised so the test measures the service, not the quota.
    env = {**database_env, "JWT_SIGNING_KEYS": random_signing_key(), "MODEL_PROVIDER": "stub",
           "RATE_LIMIT_PER_MINUTE": "6000000", "RATE_LIMIT_BURST": "100000", "OTEL_TRACES_EXPORTER": "console"}
    before, out, log = machine(), folder / "locust.json", folder / "service.log"
    settings = Settings(db_path=env.get("DB_PATH", ""), database_url=env.get("DATABASE_URL", ""),
                        operator_database_url=env.get("OPERATOR_DATABASE_URL", ""))
    database = db.open_database(settings)
    seed(database)
    database.close()
    with running_service(log, **env) as url:
        subprocess.run([sys.executable, "-m", "locust", "-f", "loadtest/locustfile.py", "--headless", "--only-summary",
                        "-u", str(USERS), "-r", str(USERS), "-t", f"{SECONDS}s", "--host", url],
                       cwd=ROOT, env={**os.environ, **env, "LOADTEST_OUT": str(out)}, check=True)
    with db.operator_connection(settings) as conn:
        rows = len(db.OperatorReports(conn).requests_since("2000-01-01T00:00:00.000000Z"))
    results = {"machine": before, "database": kind, **json.loads(out.read_text()), "usage_rows": rows,
               "error_log_lines": log.read_text().count('"level": "ERROR"'),
               "notes": "One service process. Locust ran on the same machine. Quota raised to avoid 429s. "
                        "Traces written to a file."}
    results["machine"]["load_average_at_end"] = [round(x, 2) for x in os.getloadavg()]
    target = ROOT / "loadtest" / f"results-{kind}.json"
    target.write_text(json.dumps(results, indent=2) + "\n")
    print(f"wrote {target}")


if __name__ == "__main__":
    kind = sys.argv[1]
    with tempfile.TemporaryDirectory() as temporary:
        if kind == "sqlite":
            run(kind, Path(temporary), {"DB_PATH": str(Path(temporary) / "load.db"), "DATABASE_URL": ""})
        else:
            with throwaway_postgres() as pg:
                run(kind, Path(temporary), {"DATABASE_URL": pg.app_url, "OPERATOR_DATABASE_URL": pg.operator_url})
