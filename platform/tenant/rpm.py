"""Process-local RPM limiter — NOT production-safe across replicas."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from typing import Callable

# Honesty label for HTTP + docs — never call this distributed.
RPM_SCOPE = "process-local"


class ProcessLocalRPMLimiter:
    """Bounded sliding-window counter in this process only.

    # ponytail: process-local + threading.Lock; shared store when multi-replica
    Charges on accept (try_acquire), not on upstream success — standard rate-limit.
    """

    def __init__(
        self,
        window_s: float = 60.0,
        clock: Callable[[], float] | None = None,
        max_tenants: int = 1024,
    ) -> None:
        self.window_s = window_s
        self._clock = clock or time.monotonic
        self._max_tenants = max(1, max_tenants)
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def _prune_locked(self, tenant_id: str, now: float) -> deque[float] | None:
        cutoff = now - self.window_s
        hits = self._hits.get(tenant_id)
        if hits is None:
            return None
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if not hits:
            self._hits.pop(tenant_id, None)
            return None
        self._hits.move_to_end(tenant_id)
        return hits

    def _new_bucket_locked(self, tenant_id: str, now: float) -> deque[float]:
        if tenant_id not in self._hits and len(self._hits) >= self._max_tenants:
            self._hits.popitem(last=False)
        hits = self._hits.get(tenant_id)
        if hits is None:
            hits = deque()
            self._hits[tenant_id] = hits
        else:
            self._hits.move_to_end(tenant_id)
        return hits

    def try_acquire(self, tenant_id: str, limit: int) -> bool:
        """Atomically check+record. True if the request may proceed."""
        with self._lock:
            now = self._clock()
            hits = self._prune_locked(tenant_id, now)
            if hits is None:
                hits = self._new_bucket_locked(tenant_id, now)
            if len(hits) >= max(0, limit):
                return False
            hits.append(now)
            return True

    def check(self, tenant_id: str, limit: int) -> bool:
        with self._lock:
            now = self._clock()
            hits = self._prune_locked(tenant_id, now)
            return (len(hits) if hits is not None else 0) < max(0, limit)

    def record(self, tenant_id: str) -> None:
        with self._lock:
            now = self._clock()
            hits = self._prune_locked(tenant_id, now)
            if hits is None:
                hits = self._new_bucket_locked(tenant_id, now)
            hits.append(now)

    def remaining(self, tenant_id: str, limit: int) -> int:
        with self._lock:
            now = self._clock()
            hits = self._prune_locked(tenant_id, now)
            used = len(hits) if hits is not None else 0
            return max(0, max(0, limit) - used)

    def retry_after(self, tenant_id: str, limit: int) -> float:
        """Seconds until the oldest hit leaves the window; 0 when a slot is free."""
        with self._lock:
            now = self._clock()
            hits = self._prune_locked(tenant_id, now)
            used = len(hits) if hits is not None else 0
            if used < max(0, limit):
                return 0.0
            if hits is None or not hits:
                return self.window_s
            return max(0.0, hits[0] + self.window_s - now)
