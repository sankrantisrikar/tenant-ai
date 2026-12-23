"""Settings read from environment variables. One place, no hidden defaults elsewhere."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Published in this repository, so anyone can sign a token for any tenant with it.
# The service refuses to start with it unless ALLOW_DEV_KEY=1.
DEV_KEY = "dev:dev-only-signing-key-change-me-0123456789"


def _parse_keys(raw: str) -> dict[str, str]:
    """'kid1:secret1,kid2:secret2' -> {kid: secret}. The first key signs new tokens."""
    keys: dict[str, str] = {}
    for part in raw.split(","):
        kid, _, secret = part.strip().partition(":")
        if kid and secret:
            keys[kid] = secret
    if not keys:
        raise ValueError("JWT_SIGNING_KEYS must look like 'kid:secret[,kid2:secret2]'")
    return keys


@dataclass
class Settings:
    db_path: str = field(default_factory=lambda: os.getenv("DB_PATH", str(ROOT / "service.db")))
    # Set DATABASE_URL to use PostgreSQL. It must name a role that row-level security applies to.
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""))
    operator_database_url: str = field(default_factory=lambda: os.getenv("OPERATOR_DATABASE_URL", ""))
    db_pool_size: int = field(default_factory=lambda: int(os.getenv("DB_POOL_SIZE", "10")))
    signing_keys: dict[str, str] = field(
        default_factory=lambda: _parse_keys(os.getenv("JWT_SIGNING_KEYS", DEV_KEY))
    )
    allow_dev_key: bool = field(default_factory=lambda: os.getenv("ALLOW_DEV_KEY", "") == "1")
    # Bearer token for /metrics. Empty means /metrics is switched off.
    metrics_token: str = field(default_factory=lambda: os.getenv("METRICS_TOKEN", ""))
    jwt_issuer: str = field(default_factory=lambda: os.getenv("JWT_ISSUER", "mtai-local"))
    jwt_audience: str = field(default_factory=lambda: os.getenv("JWT_AUDIENCE", "mtai-api"))
    model_provider: str = field(default_factory=lambda: os.getenv("MODEL_PROVIDER", "stub"))
    model_name: str = field(default_factory=lambda: os.getenv("MODEL", "claude-haiku-5-5"))
    # Simulated model time for the stub. For demos and load tests; 0 means no wait.
    stub_latency_ms: int = field(default_factory=lambda: int(os.getenv("STUB_LATENCY_MS", "0")))
    rate_limit_per_minute: int = field(
        default_factory=lambda: int(os.getenv("RATE_LIMIT_PER_MINUTE", "120"))
    )
    rate_limit_burst: int = field(default_factory=lambda: int(os.getenv("RATE_LIMIT_BURST", "30")))
    max_context_docs: int = field(default_factory=lambda: int(os.getenv("MAX_CONTEXT_DOCS", "20")))
    traces_exporter: str = field(
        default_factory=lambda: os.getenv("OTEL_TRACES_EXPORTER", "console")
    )
    prices_path: str = field(
        default_factory=lambda: os.getenv("PRICES_PATH", str(ROOT / "config" / "prices.json"))
    )

    @property
    def uses_dev_key(self) -> bool:
        return DEV_KEY.partition(":")[2] in self.signing_keys.values()

    @property
    def active_kid(self) -> str:
        return next(iter(self.signing_keys))


def load_prices(path: str) -> dict[str, dict[str, float]]:
    """Prices per million tokens, keyed by model name. Values are owner-supplied."""
    return json.loads(Path(path).read_text())["models"]
