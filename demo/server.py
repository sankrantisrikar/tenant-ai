"""The demo page and the small API behind it. It runs the real service, twice:

  /service                   the service as it is
  /service-without-filter    the same code with the application's tenant filter removed

Both use one database and one quota. The page calls them with real tokens, over HTTP.
"""
from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import db
from app.auth import mint_token
from app.config import Settings
from app.main import create_app
from app.metering import cost_rows
from demo.filter_removed import FilterRemoved
from demo.trace import Traced, explain_note_request
from scripts.seed import seed

STATIC = Path(__file__).parent / "static"
RESULTS = Path(__file__).resolve().parent.parent / "bench" / "results"
TENANTS = {"alder": "tenant_alder", "birch": "tenant_birch"}
PER_MINUTE, BURST = 30, 12


def demo_settings(**database: str) -> Settings:
    return Settings(**{"database_url": "", **database}, signing_keys={"demo": secrets.token_urlsafe(48)},
                    traces_exporter="none", model_provider="stub", stub_latency_ms=0, metrics_token="",
                    rate_limit_per_minute=PER_MINUTE, rate_limit_burst=BURST)


def ledger(settings: Settings, prices: dict) -> dict:
    """What the service owner sees: every tenant's use, from the stored usage rows."""
    with db.operator_connection(settings) as conn:
        reports = db.OperatorReports(conn)
        costs = cost_rows(reports.usage_by_tenant_and_model(datetime.now(UTC).strftime("%Y-%m")), prices)
        requests = reports.requests_since("2000-01-01T00:00:00.000000Z")
    tenants = {}
    for name, tenant_id in TENANTS.items():
        mine = [r for r in requests if r["tenant_id"] == tenant_id]
        answered = sorted(r["latency_ms"] for r in mine if r["status"] < 400)
        rows = [r for r in costs if r["tenant_id"] == tenant_id]
        tenants[name] = {
            "answered": len(answered), "over_quota": sum(r["status"] == 429 for r in mine),
            "not_found": sum(r["status"] == 404 for r in mine),
            "median_ms": round(answered[len(answered) // 2], 1) if answered else None,
            "tokens_estimated": sum(r["input_tokens"] + r["output_tokens"] for r in rows),
            "cost_estimated": round(sum(r["cost"] for r in rows), 6)}
    return tenants


def measurements() -> dict | None:
    """The committed contention results. None until the benchmark has been run."""
    found = {}
    for path in sorted(RESULTS.glob("contention-*.json")):
        report = json.loads(path.read_text())
        found[report["database"]] = {
            "machine": f"{report['machine']['cpu']}, {report['machine']['date'][:10]}",
            "model": report["model"], "conditions": report["conditions"]}
    return found or None


def create_demo(settings: Settings, empty_database: Callable[[], None]) -> FastAPI:
    """empty_database clears all rows. The service's own database role is not allowed to."""
    database = Traced(db.open_database(settings))
    service = create_app(settings, database=database)
    without_filter = create_app(settings, database=FilterRemoved(database))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        database.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # The page hands out tokens, so only answer to names a browser on this machine would use.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def no_cache(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/start")
    def start():
        """Fresh notes, a full quota for both tenants and one hour tokens."""
        empty_database()
        limiter = service.state.limiter.__class__(PER_MINUTE, BURST)
        service.state.limiter = without_filter.state.limiter = limiter
        notes = seed(database)
        return {
            "database": database.name, "quota": {"burst": BURST, "per_minute": PER_MINUTE},
            "tenants": {name: {
                "id": tenant_id, "token": mint_token(settings, tenant_id, f"{name}-demo", "member"),
                "notes": [{"id": n["id"], "title": n["title"]} for n in notes[tenant_id]],
            } for name, tenant_id in TENANTS.items()}}

    @app.get("/api/state")
    def state():
        limiter = service.state.limiter
        return {"quota_left": {name: limiter.remaining(t) for name, t in TENANTS.items()},
                "ledger": ledger(settings, service.state.prices)}

    @app.get("/api/explain/{request_id}")
    def explain(request_id: str, status: int):
        if request_id not in database.requests:
            raise HTTPException(404, "no such request")
        return explain_note_request(status, database.requests[request_id], database.name)

    @app.get("/api/measurements")
    def get_measurements():
        return {"contention": measurements()}

    app.mount("/service-without-filter", without_filter)
    app.mount("/service", service)
    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
