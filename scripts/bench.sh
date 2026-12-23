#!/usr/bin/env bash
# Every measurement, one after another. About 16 minutes. Needs Docker.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"
"$PY" loadtest/run.py sqlite
"$PY" loadtest/run.py postgres
"$PY" -m bench.rls_cost
"$PY" -m bench.contention sqlite
"$PY" -m bench.contention postgres
"$PY" -m bench.contention postgres-slow-model
