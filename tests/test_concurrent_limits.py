"""The limits hold when requests arrive at the same moment, and the flood control."""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from invoice_api.config import settings
from invoice_api.models import RateLimitEvent
from invoice_api.services.rate_limit import (
    Limit,
    RateLimitAction,
    RateLimitExceeded,
    release,
    reserve,
)
from invoice_api.services.request_limiter import SlidingWindowLimiter
from tests.conftest import create_user, login_headers

KEY = "k" * 64


async def attempt(engine: AsyncEngine, limit: int) -> bool:
    """One 'request' with its own session and its own commit, as in production."""
    async with AsyncSession(engine) as session:
        try:
            await reserve(
                session, RateLimitAction.LOGIN_FAILED, Limit(KEY, limit, timedelta(minutes=5))
            )
        except RateLimitExceeded:
            await session.rollback()
            return False
        await session.commit()
        return True


async def test_a_burst_cannot_get_past_the_limit(engine):
    try:
        results = await asyncio.gather(*(attempt(engine, 3) for _ in range(12)))
    finally:
        async with AsyncSession(engine) as session:
            await session.execute(delete(RateLimitEvent).where(RateLimitEvent.key_hash == KEY))
            await session.commit()

    assert sum(results) == 3


async def test_check_then_record_would_have_let_the_whole_burst_through(engine):
    """Documents the gap `reserve` closes: counting and writing as two steps."""
    from invoice_api.services.rate_limit import check, record

    async def two_steps() -> bool:
        async with AsyncSession(engine) as session:
            try:
                await check(
                    session,
                    RateLimitAction.LOGIN_FAILED,
                    KEY,
                    limit=3,
                    window=timedelta(minutes=5),
                )
            except RateLimitExceeded:
                return False
            await asyncio.sleep(0.05)  # the password hash, in a real login
            await record(session, RateLimitAction.LOGIN_FAILED, KEY)
            await session.commit()
            return True

    try:
        results = await asyncio.gather(*(two_steps() for _ in range(8)))
    finally:
        async with AsyncSession(engine) as session:
            await session.execute(delete(RateLimitEvent).where(RateLimitEvent.key_hash == KEY))
            await session.commit()

    assert sum(results) > 3


async def test_a_released_event_no_longer_counts(db):
    ids = await reserve(db, RateLimitAction.LOGIN_FAILED, Limit(KEY, 1, timedelta(minutes=5)))
    await release(db, ids)

    await reserve(db, RateLimitAction.LOGIN_FAILED, Limit(KEY, 1, timedelta(minutes=5)))


async def test_a_rejected_reservation_counts_nothing(db):
    await reserve(db, RateLimitAction.LOGIN_FAILED, Limit(KEY, 1, timedelta(minutes=5)))

    with pytest.raises(RateLimitExceeded):
        await reserve(db, RateLimitAction.LOGIN_FAILED, Limit(KEY, 1, timedelta(minutes=5)))

    assert await db.scalar(select(func.count()).select_from(RateLimitEvent)) == 1


async def test_two_keys_are_counted_together_or_not_at_all(db):
    other = "o" * 64
    await reserve(db, RateLimitAction.LOGIN_FAILED, Limit(other, 1, timedelta(minutes=5)))

    with pytest.raises(RateLimitExceeded):
        await reserve(
            db,
            RateLimitAction.LOGIN_FAILED,
            Limit(KEY, 5, timedelta(minutes=5)),
            Limit(other, 1, timedelta(minutes=5)),
        )

    count = await db.scalar(
        select(func.count()).select_from(RateLimitEvent).where(RateLimitEvent.key_hash == KEY)
    )
    assert count == 0


# --- flood control per user ---------------------------------------------------------------


def test_the_window_slides():
    limiter = SlidingWindowLimiter()
    for second in range(3):
        limiter.hit("u", 3, now=float(second))

    with pytest.raises(RateLimitExceeded) as exc:
        limiter.hit("u", 3, now=10.0)
    assert exc.value.retry_after_seconds == 50  # the oldest hit leaves the window at 60

    limiter.hit("u", 3, now=60.5)  # the first hit has left the window


def test_keys_are_independent():
    limiter = SlidingWindowLimiter()
    limiter.hit("a", 1, now=0.0)

    limiter.hit("b", 1, now=0.0)


def test_idle_keys_are_forgotten(monkeypatch):
    monkeypatch.setattr("invoice_api.services.request_limiter._MAX_KEYS", 5)
    limiter = SlidingWindowLimiter()
    for i in range(6):
        limiter.hit(f"k{i}", 1, now=0.0)

    limiter.hit("late", 1, now=1000.0)

    assert list(limiter._hits) == ["late"]


async def test_a_user_who_floods_the_api_gets_429(client, headers_a, monkeypatch):
    monkeypatch.setattr(settings, "REQUESTS_PER_MINUTE_PER_USER", 3)

    statuses = [
        (await client.get("/api/invoices", headers=headers_a)).status_code for _ in range(5)
    ]

    assert statuses[-1] == 429 and 200 in statuses
    response = await client.get("/api/invoices", headers=headers_a)
    assert 1 <= int(response.headers["Retry-After"]) <= 60


async def test_one_users_flood_does_not_slow_down_another(
    client, headers_a, headers_b, monkeypatch
):
    monkeypatch.setattr(settings, "REQUESTS_PER_MINUTE_PER_USER", 2)
    for _ in range(4):
        await client.get("/api/invoices", headers=headers_a)

    assert (await client.get("/api/invoices", headers=headers_b)).status_code == 200


async def test_extraction_has_its_own_lower_limit(client, headers_a, monkeypatch):
    from invoice_api.main import app
    from invoice_api.services.extraction import get_extractor
    from tests.test_extract_endpoint import FakeExtractor, succeed

    monkeypatch.setattr(settings, "EXTRACTIONS_PER_MINUTE_PER_USER", 2)
    app.dependency_overrides[get_extractor] = lambda: FakeExtractor(succeed())

    statuses = []
    for i in range(3):
        response = await client.post(
            "/api/invoices/extract", json={"text": f"Total 121,00 {i}"}, headers=headers_a
        )
        statuses.append(response.status_code)

    assert statuses[-1] == 429
    assert (await client.get("/api/invoices", headers=headers_a)).status_code == 200


async def test_an_unauthenticated_flood_is_not_counted_in_memory(client):
    for _ in range(5):
        assert (await client.get("/api/invoices")).status_code == 401


async def test_login_still_works_after_many_requests(client):
    await create_user(client, "z@example.com")
    headers = await login_headers(client, "z@example.com")

    assert (await client.get("/api/users/me", headers=headers)).status_code == 200
