"""Caps on how much slow work is in flight at once in this process.

Waiting for the model is cheap now that the app is async, but not free: every call
holds an open HTTP request to the provider, and a slow provider could pile up
hundreds of them. Past the cap a request is refused at once instead of queuing, so
the client learns to come back later and the server's memory stays bounded.
"""

import asyncio
from collections.abc import AsyncGenerator, Hashable
from contextlib import asynccontextmanager
from functools import lru_cache

from invoice_api.config import settings


class TooManyInFlight(Exception):
    """Every slot is taken."""


class InFlightLimit:
    def __init__(self, limit: int):
        self._slots = asyncio.Semaphore(limit)

    @asynccontextmanager
    async def slot(self) -> AsyncGenerator[None]:
        # No await between this check and the acquire below, so no other task can
        # take the last slot in between.
        if self._slots.locked():
            raise TooManyInFlight
        async with self._slots:
            yield


class Slots:
    """For each key, `running` at once and at most `waiting` more in line."""

    def __init__(self, running: int, waiting: int = 0):
        self._running = running
        self._most = running + waiting
        # A key is forgotten when its last user leaves.
        self._keys: dict[Hashable, tuple[asyncio.Semaphore, int]] = {}

    @asynccontextmanager
    async def slot(self, key: Hashable = None) -> AsyncGenerator[None]:
        slots, users = self._keys.get(key) or (asyncio.Semaphore(self._running), 0)
        if users >= self._most:
            raise TooManyInFlight
        self._keys[key] = (slots, users + 1)
        try:
            async with slots:
                yield
        finally:
            slots, users = self._keys[key]
            if users == 1:
                del self._keys[key]
            else:
                self._keys[key] = (slots, users - 1)

    def __len__(self) -> int:
        return len(self._keys)


@lru_cache
def _limit() -> InFlightLimit:
    return InFlightLimit(settings.LLM_MAX_CONCURRENT_CALLS)


@lru_cache
def model_calls_per_user() -> Slots:
    return Slots(settings.LLM_MAX_CONCURRENT_CALLS_PER_USER)


async def get_in_flight_limit() -> InFlightLimit:
    """FastAPI dependency; tests replace it with a small limit."""
    return _limit()
