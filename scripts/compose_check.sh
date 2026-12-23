#!/usr/bin/env bash
# Build and start the compose stack with random secrets, check it end to end, then remove it.
set -euo pipefail
cd "$(dirname "$0")/.."
secret() { python3 -c 'import secrets; print(secrets.token_hex(24))'; }
export OWNER_DB_PASSWORD="$(secret)" APP_DB_PASSWORD="$(secret)" BILLING_DB_PASSWORD="$(secret)"
export JWT_SIGNING_KEYS="k1:$(secret)" METRICS_TOKEN="$(secret)" MODEL_PROVIDER=stub OTEL_TRACES_EXPORTER=none
export API_PORT="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
compose() { docker compose --env-file /dev/null -p tenant-ai-check "$@"; }
trap 'compose down -v --rmi local >/dev/null 2>&1' EXIT

compose up --build --wait --quiet-pull api
compose exec -T api python scripts/seed.py

URL="http://127.0.0.1:$API_PORT"
token() { compose exec -T api python scripts/mint_token.py --tenant "$1" --user check --role admin; }
ALDER="$(token tenant_alder)" BIRCH="$(token tenant_birch)"
get() { curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $1" "$URL$2"; }
expect() { if [ "$2" = "$3" ]; then echo "ok    $1: $2"; else echo "WRONG $1: got $2, expected $3"; exit 1; fi; }

NOTE="$(curl -sf -H "Authorization: Bearer $BIRCH" "$URL/v1/documents" |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["documents"][0]["id"])')"
expect "Birch reads its own note" "$(get "$BIRCH" "/v1/documents/$NOTE")" 200
expect "Alder asks for Birch's note" "$(get "$ALDER" "/v1/documents/$NOTE")" 404
expect "metrics with a tenant token" "$(get "$ALDER" /metrics)" 401
expect "metrics with the operator token" "$(get "$METRICS_TOKEN" /metrics)" 200
ROWS="$(compose exec -T postgres psql -U schema_owner -d tenant_ai -tAc 'SELECT count(*) FROM documents' | tr -d '[:space:]')"
expect "rows really are in PostgreSQL" "$ROWS" 4
SEEN="$(compose exec -T -e PGPASSWORD="$APP_DB_PASSWORD" postgres \
  psql -h 127.0.0.1 -U app_user -d tenant_ai -tAc 'SELECT count(*) FROM documents' | tr -d '[:space:]')"
expect "rows app_user sees without a tenant" "$SEEN" 0
echo "compose stack checked"
