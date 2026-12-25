"""Event counting per key and window."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from invoice_api.models import RateLimitEvent
from invoice_api.services.rate_limit import (
    Limit,
    RateLimitAction,
    RateLimitExceeded,
    check,
    hash_key,
    reserve,
)
from tests.conftest import add_rate_limit_events

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=15)
LOGIN = RateLimitAction.LOGIN_FAILED
KEY = hash_key("1.2.3.4", "ana@example.com")


async def events(db):
    return (await db.scalars(select(RateLimitEvent).order_by(RateLimitEvent.id))).all()


async def limit_check(db, key=KEY, action=LOGIN, limit=3, now=NOW):
    await check(db, action, Limit(key, limit, WINDOW), now=now)


# --- keys ---------------------------------------------------------------------


def test_a_key_is_a_fixed_length_hex_digest_and_is_stable():
    assert KEY == hash_key("1.2.3.4", "ana@example.com")
    assert len(KEY) == 64
    assert "ana" not in KEY and "1.2.3.4" not in KEY


def test_parts_cannot_be_shifted_to_collide():
    assert hash_key("a", "bc") != hash_key("ab", "c")


# --- counting -----------------------------------------------------------------


async def test_below_the_limit_nothing_happens(db):
    await add_rate_limit_events(db, LOGIN, KEY, now=NOW)
    await add_rate_limit_events(db, LOGIN, KEY, now=NOW)

    await limit_check(db)  # 2 events, limit 3: does not raise


async def test_at_the_limit_the_next_attempt_is_stopped(db):
    for _ in range(3):
        await add_rate_limit_events(db, LOGIN, KEY, now=NOW)

    with pytest.raises(RateLimitExceeded):
        await limit_check(db)


async def test_each_key_is_counted_on_its_own(db):
    for _ in range(3):
        await add_rate_limit_events(db, LOGIN, KEY, now=NOW)

    await limit_check(db, key=hash_key("1.2.3.4", "ben@example.com"))  # does not raise


async def test_each_action_is_counted_on_its_own(db):
    for _ in range(3):
        await add_rate_limit_events(db, LOGIN, KEY, now=NOW)

    await limit_check(db, action=RateLimitAction.REGISTER)  # does not raise


async def test_events_outside_the_window_do_not_count(db):
    for _ in range(3):
        await add_rate_limit_events(
            db, LOGIN, KEY, now=NOW - WINDOW
        )  # exactly one window ago: out

    await limit_check(db)  # does not raise


async def test_one_reservation_counts_every_key(db):
    other = hash_key("1.2.3.4")

    await reserve(db, LOGIN, Limit(KEY, 3, WINDOW), Limit(other, 3, WINDOW), now=NOW)

    assert {e.key_hash for e in await events(db)} == {KEY, other}


# --- how long to wait ---------------------------------------------------------


async def test_the_wait_is_until_the_oldest_event_leaves_the_window(db):
    await add_rate_limit_events(
        db, LOGIN, KEY, now=NOW - timedelta(minutes=10)
    )  # leaves in 5 minutes
    await add_rate_limit_events(db, LOGIN, KEY, now=NOW - timedelta(minutes=4))
    await add_rate_limit_events(db, LOGIN, KEY, now=NOW - timedelta(minutes=1))

    with pytest.raises(RateLimitExceeded) as exc:
        await limit_check(db)

    assert exc.value.retry_after_seconds == 300


async def test_the_wait_is_at_least_one_second(db):
    almost_expired = NOW - WINDOW + timedelta(milliseconds=10)
    for _ in range(3):
        await add_rate_limit_events(db, LOGIN, KEY, now=almost_expired)

    with pytest.raises(RateLimitExceeded) as exc:
        await limit_check(db)

    assert exc.value.retry_after_seconds == 1


async def test_once_the_wait_has_passed_the_key_is_free_again(db):
    for _ in range(3):
        await add_rate_limit_events(db, LOGIN, KEY, now=NOW)
    with pytest.raises(RateLimitExceeded) as exc:
        await limit_check(db)

    await limit_check(db, now=NOW + timedelta(seconds=exc.value.retry_after_seconds))  # free


# --- storage ------------------------------------------------------------------


async def test_only_the_hash_is_stored(db):
    await reserve(db, LOGIN, Limit(KEY, 3, WINDOW), now=NOW)

    (event,) = await events(db)
    assert (event.action, event.key_hash, event.created_at) == ("login_failed", KEY, NOW)


async def test_events_older_than_a_day_are_deleted_when_reserving(db):
    await add_rate_limit_events(db, LOGIN, KEY, now=NOW - timedelta(days=1, minutes=1))
    await add_rate_limit_events(db, LOGIN, KEY, now=NOW - timedelta(hours=23))

    await reserve(db, LOGIN, Limit(KEY, 3, WINDOW), now=NOW)

    ages = sorted(NOW - e.created_at for e in await events(db))
    assert ages == [timedelta(0), timedelta(hours=23)]


def test_the_keys_need_the_secret_of_the_server():
    """There are few enough IPv4 addresses to try them all on a plain hash."""
    assert hash_key("1.2.3.4") != hashlib.sha256(b"1.2.3.4").hexdigest()
