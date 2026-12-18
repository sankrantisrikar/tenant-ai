"""Structured JSON logs, OpenTelemetry tracing and in-process request counters."""
from __future__ import annotations

import bisect
import contextvars
import json
import logging
import sys
import threading
from collections import defaultdict

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
log = logging.getLogger("mtai")
_STANDARD = set(logging.makeLogRecord({}).__dict__)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {"ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname,
                 "msg": record.getMessage(), "request_id": request_id_var.get()}
        entry.update({k: v for k, v in record.__dict__.items() if k not in _STANDARD})
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def setup_logging() -> None:
    if not log.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False


def make_tracer(exporter_name: str, span_exporter: SpanExporter | None = None):
    """console (default) prints spans to stdout. otlp sends to OTEL_EXPORTER_OTLP_ENDPOINT.
    none disables export. The OTLP path was not exercised here (no collector available)."""
    provider = TracerProvider(resource=Resource.create({"service.name": "multi-tenant-ai-service"}))
    if span_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(span_exporter))
    elif exporter_name == "console":
        exporter = ConsoleSpanExporter(formatter=lambda span: span.to_json(indent=None) + "\n")
        provider.add_span_processor(BatchSpanProcessor(exporter))
    elif exporter_name == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    tracer = provider.get_tracer("mtai")
    return tracer, provider


BUCKETS_MS = [5, 10, 25, 50, 100, 250, 500, 1000, 2500]


class Metrics:
    """Counters and a latency histogram, rendered in the Prometheus text format.
    Labels never include tenant ids, so the endpoint does not reveal who the tenants are."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests: dict[tuple[str, str, int], int] = defaultdict(int)
        self.events: dict[str, int] = defaultdict(int)
        self.latency_buckets = [0] * (len(BUCKETS_MS) + 1)
        self.latency_sum_ms = 0.0

    def observe(self, method: str, route: str, status: int, latency_ms: float) -> None:
        with self._lock:
            self.requests[(method, route, status)] += 1
            self.latency_buckets[bisect.bisect_left(BUCKETS_MS, latency_ms)] += 1
            self.latency_sum_ms += latency_ms

    def event(self, kind: str) -> None:
        with self._lock:
            self.events[kind] += 1

    def render(self) -> str:
        with self._lock:
            lines = ["# TYPE http_requests_total counter"]
            lines += [f'http_requests_total{{method="{m}",route="{r}",status="{s}"}} {n}'
                      for (m, r, s), n in sorted(self.requests.items())]
            lines.append("# TYPE guardrail_events_total counter")
            lines += [f'guardrail_events_total{{kind="{k}"}} {n}'
                      for k, n in sorted(self.events.items())]
            lines.append("# TYPE http_request_duration_ms histogram")
            running = 0
            for bound, count in zip([*BUCKETS_MS, "+Inf"], self.latency_buckets, strict=True):
                running += count
                lines.append(f'http_request_duration_ms_bucket{{le="{bound}"}} {running}')
            lines.append(f"http_request_duration_ms_sum {self.latency_sum_ms:.3f}")
            lines.append(f"http_request_duration_ms_count {running}")
        return "\n".join(lines) + "\n"
