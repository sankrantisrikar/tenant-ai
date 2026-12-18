"""FastAPI application: routes under /v1, plus /healthz and /metrics.

Routes never run SQL. They get a TenantRepository that is already bound to the
tenant_id taken from the verified token.
"""
from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic import BaseModel, Field

from . import db, guardrails
from .auth import Principal, get_principal, require_role
from .config import Settings, load_prices
from .db import TenantRepository
from .llm import ModelClient, make_model
from .masking import Masker
from .metering import cost_rows
from .observability import Metrics, log, make_tracer, request_id_var, setup_logging
from .ratelimit import TenantRateLimiter


class DocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=20_000)


class SummarizeIn(BaseModel):
    document_ids: list[str] | None = Field(default=None, max_length=20)


class AskIn(SummarizeIn):
    question: str = Field(min_length=1, max_length=1000)


def get_repo(request: Request, principal: Principal = Depends(get_principal)):
    conn = db.connect(request.app.state.settings.db_path)
    try:
        yield TenantRepository(conn, principal.tenant_id)
    finally:
        conn.close()


def _run_ai(request: Request, repo: TenantRepository, document_ids: list[str] | None,
            question: str | None) -> dict:
    state = request.app.state
    if question is not None and (flags := guardrails.detect_injection(question)):
        state.metrics.event("input_injection_rejected")
        log.warning("injection phrasing in user input", extra={"flags": flags})
        raise HTTPException(400, {"error": "input_rejected", "flags": flags})
    if document_ids:
        docs = [repo.get_document(doc_id) for doc_id in document_ids]
        if any(d is None for d in docs):
            raise HTTPException(404, "document not found")  # same answer for other tenants' ids
    else:
        docs = repo.list_documents(limit=state.settings.max_context_docs, with_content=True)
    excluded = [d["id"] for d in docs if d["injection_flags"]]
    docs = [d for d in docs if not d["injection_flags"]]
    if not docs:
        raise HTTPException(422, {"error": "no_usable_documents", "excluded_flagged": excluded})

    masker = Masker()
    masked = [{"id": d["id"], "title": masker.mask(d["title"]),
               "content": masker.mask(d["content"])} for d in docs]
    system, user = guardrails.build_prompt(masked, masker.mask(question) if question else None)
    with state.tracer.start_as_current_span("model.complete") as span:
        result = state.model.complete(system, user)
        span.set_attribute("model", result.model)
        span.set_attribute("input_tokens", result.input_tokens)
        span.set_attribute("output_tokens", result.output_tokens)
    request.state.model_usage = result  # recorded by the middleware, even if blocked below

    reasons = guardrails.check_output(result.text, repo.other_tenant_ids())
    if reasons:
        state.metrics.event("output_blocked")
        log.warning("model output blocked", extra={"reasons": reasons})
        raise HTTPException(422, {"error": "output_blocked", "reasons": reasons})
    return {"text": masker.unmask(result.text), "sources": [d["id"] for d in docs],
            "excluded_flagged": excluded, "masked_counts": masker.counts, "model": result.model,
            "usage": {"input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
                      "estimated": result.tokens_estimated}}


def create_app(settings: Settings | None = None, model: ModelClient | None = None,
               span_exporter: SpanExporter | None = None) -> FastAPI:
    settings = settings or Settings()
    setup_logging()
    db.init_db(settings.db_path)
    tracer, trace_provider = make_tracer(settings.traces_exporter, span_exporter)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        trace_provider.shutdown()  # flush buffered spans on exit

    app = FastAPI(title="Multi-tenant AI service", version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.model = model or make_model(settings.model_provider, settings.model_name)
    app.state.limiter = TenantRateLimiter(settings.rate_limit_per_minute, settings.rate_limit_burst)
    app.state.metrics = Metrics()
    app.state.tracer = tracer
    app.state.prices = load_prices(settings.prices_path)

    def record_usage(principal: Principal, **row) -> None:
        conn = db.connect(settings.db_path)
        try:
            TenantRepository(conn, principal.tenant_id).record_usage(user_id=principal.user_id, **row)
        finally:
            conn.close()

    @app.middleware("http")
    async def observe(request: Request, call_next):
        request_id = uuid.uuid4().hex
        token = request_id_var.set(request_id)
        start = time.perf_counter()
        with app.state.tracer.start_as_current_span("http.request") as span:
            try:
                response = await call_next(request)
            except Exception:
                log.exception("unhandled error")
                response = JSONResponse({"detail": "internal error"}, status_code=500)
            latency_ms = (time.perf_counter() - start) * 1000
            route = getattr(request.scope.get("route"), "path", "unmatched")
            principal: Principal | None = getattr(request.state, "principal", None)
            usage = getattr(request.state, "model_usage", None)
            span.set_attribute("request_id", request_id)
            span.set_attribute("http.method", request.method)
            span.set_attribute("http.route", route)
            span.set_attribute("http.status_code", response.status_code)
            fields = {"method": request.method, "route": route, "status": response.status_code,
                      "latency_ms": round(latency_ms, 2)}
            if principal:
                span.set_attribute("tenant_id", principal.tenant_id)
                fields |= {"tenant_id": principal.tenant_id, "user_id": principal.user_id}
                await run_in_threadpool(
                    record_usage, principal, request_id=request_id, method=request.method,
                    route=route, status=response.status_code, latency_ms=latency_ms,
                    model=usage.model if usage else "",
                    input_tokens=usage.input_tokens if usage else 0,
                    output_tokens=usage.output_tokens if usage else 0,
                    tokens_estimated=usage.tokens_estimated if usage else False)
            app.state.metrics.observe(request.method, route, response.status_code, latency_ms)
            log.info("request", extra=fields)
        response.headers["X-Request-ID"] = request_id
        request_id_var.reset(token)
        return response

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics():
        return app.state.metrics.render()

    @app.post("/v1/documents", status_code=201)
    def create_document(body: DocumentIn, request: Request,
                        principal: Principal = Depends(require_role("admin", "member")),
                        repo: TenantRepository = Depends(get_repo)):
        flags = guardrails.detect_injection(body.title + "\n" + body.content)
        if flags:
            app.state.metrics.event("document_flagged")
            log.warning("injection phrasing in document", extra={"flags": flags})
        return repo.add_document(body.title, body.content, principal.user_id, flags)

    @app.get("/v1/documents")
    def list_documents(repo: TenantRepository = Depends(get_repo)):
        return {"documents": repo.list_documents()}

    @app.get("/v1/documents/{doc_id}")
    def get_document(doc_id: str, repo: TenantRepository = Depends(get_repo)):
        doc = repo.get_document(doc_id)
        if doc is None:
            raise HTTPException(404, "document not found")
        return doc

    @app.delete("/v1/documents/{doc_id}", status_code=204)
    def delete_document(doc_id: str, _: Principal = Depends(require_role("admin")),
                        repo: TenantRepository = Depends(get_repo)):
        if not repo.delete_document(doc_id):
            raise HTTPException(404, "document not found")

    @app.post("/v1/summarize")
    def summarize(body: SummarizeIn, request: Request, repo: TenantRepository = Depends(get_repo)):
        return _run_ai(request, repo, body.document_ids, None)

    @app.post("/v1/ask")
    def ask(body: AskIn, request: Request, repo: TenantRepository = Depends(get_repo)):
        return _run_ai(request, repo, body.document_ids, body.question)

    @app.get("/v1/usage/costs")
    def costs(month: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
              _: Principal = Depends(require_role("admin")),
              repo: TenantRepository = Depends(get_repo)):
        """Cost for the caller's own tenant. There is no parameter to pick another tenant."""
        month = month or datetime.now(UTC).strftime("%Y-%m")
        rows = cost_rows(repo.usage_by_model(month), app.state.prices)
        return {"tenant_id": repo.tenant_id, "month": month, "rows": rows,
                "total_cost": round(sum(r["cost"] for r in rows), 6),
                "price_note": "Prices are placeholders from config/prices.json, not vendor prices."}

    return app


def app_factory() -> FastAPI:  # used by: uvicorn app.main:app_factory --factory
    return create_app()
