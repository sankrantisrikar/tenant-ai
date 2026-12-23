"""Token bucket per tenant, in process memory.

This is correct for one process. Several replicas would each allow the full
rate, so production needs a shared store such as Redis.
"""
from __future__ import annotations

import threading
import time


class TenantRateLimiter:
    def __init__(self, per_minute: int, burst: int, clock=time.monotonic):
        self.rate = per_minute / 60.0
        self.burst = float(burst)
        self.clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}  # tenant -> (tokens, last_seen)
        self._lock = threading.Lock()

    def check(self, tenant_id: str) -> float | None:
        """Take one token. Return None if allowed, else seconds until the next token."""
        now = self.clock()
        with self._lock:
            tokens, last = self._buckets.get(tenant_id, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= 1.0:
                self._buckets[tenant_id] = (tokens - 1.0, now)
                return None
            self._buckets[tenant_id] = (tokens, now)
            return (1.0 - tokens) / self.rate if self.rate > 0 else 60.0

    def remaining(self, tenant_id: str) -> int:
        """Whole requests the tenant could make right now. Takes nothing."""
        with self._lock:
            tokens, last = self._buckets.get(tenant_id, (self.burst, self.clock()))
            return int(min(self.burst, tokens + (self.clock() - last) * self.rate))
