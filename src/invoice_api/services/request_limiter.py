"""Flood control for signed-in users: a sliding window per key, in memory.

The abuse limits that matter for money and accounts (budgets, logins, registrations)
live in the database and are exact across processes. This one only stops one user
from hammering the API, so a count per process is enough, and it costs no database
write per request. With several workers the real ceiling is this times the workers.
"""

import math
import time
from collections import deque

from invoice_api.services.rate_limit import RateLimitExceeded

_WINDOW_SECONDS = 60.0
_MAX_KEYS = 50_000


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}

    def reset(self) -> None:
        self._hits.clear()

    def hit(self, key: str, limit: int, now: float | None = None) -> None:
        """Count one request; raise RateLimitExceeded if the key is over `limit`."""
        now = time.monotonic() if now is None else now
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - _WINDOW_SECONDS:
            hits.popleft()
        if len(hits) >= limit:
            raise RateLimitExceeded(max(math.ceil(hits[0] + _WINDOW_SECONDS - now), 1))
        hits.append(now)
        if len(self._hits) > _MAX_KEYS:
            self._forget_idle(now)

    def _forget_idle(self, now: float) -> None:
        for key in [
            k for k, h in self._hits.items() if not h or h[-1] <= now - _WINDOW_SECONDS
        ]:
            del self._hits[key]


limiter = SlidingWindowLimiter()
