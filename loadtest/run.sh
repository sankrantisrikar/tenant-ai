#!/usr/bin/env bash
# Start the service with the stub model, run Locust against it, stop the service.
# Usage: loadtest/run.sh [users] [seconds]
set -euo pipefail
cd "$(dirname "$0")/.."
USERS="${1:-16}"; SECONDS_TO_RUN="${2:-60}"; PORT=8765
WORK="$(mktemp -d)"
export DB_PATH="$WORK/load.db" MODEL_PROVIDER=stub
# The tenant rate limit is raised so the test measures the service, not the limiter.
export RATE_LIMIT_PER_MINUTE=6000000 RATE_LIMIT_BURST=100000
python scripts/seed.py
python -m uvicorn app.main:app_factory --factory --port "$PORT" --no-access-log \
  >"$WORK/server.out" 2>"$WORK/server.err" &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT
for _ in $(seq 50); do curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null && break; sleep 0.2; done
export LOADTEST_NOTES="One uvicorn worker. Locust ran on the same machine and shared its CPU cores. SQLite (WAL) on local disk. Default console trace exporter, output sent to a file. Rate limit raised to avoid 429s."
locust -f loadtest/locustfile.py --headless -u "$USERS" -r "$USERS" -t "${SECONDS_TO_RUN}s" \
  --host "http://127.0.0.1:$PORT" --only-summary 2>&1 | tail -25
echo "5xx or error log lines on the server: $(grep -c '"level": "ERROR"' "$WORK/server.err" || true)"
echo "usage rows recorded: $(python -c "import sqlite3,os;print(sqlite3.connect(os.environ['DB_PATH']).execute('select count(*) from usage').fetchone()[0])")"
python scripts/check_alerts.py --window-minutes 10 || true
kill "$SERVER_PID"; wait "$SERVER_PID" 2>/dev/null || true
echo "server process $SERVER_PID stopped. results: loadtest/results.json"
