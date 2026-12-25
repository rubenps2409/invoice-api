"""Counting of events per key in a time window (failed logins, registrations).

Events live in the database, so the limits work across processes and survive a
restart, without any extra infrastructure. Keys are stored hashed: the table
never holds an IP or an email in clear.
"""

import hashlib
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.constants import RATE_LIMIT_MAX_WINDOW_MINUTES
from invoice_api.models import RateLimitEvent


class RateLimitAction(StrEnum):
    LOGIN_FAILED = "login_failed"
    REGISTER = "register"
    # A wrong current password when changing it or deleting the account, per user.
    PASSWORD_FAILED = "password_failed"
    # A password-reset or verification email asked for, per IP or per account.
    EMAIL_REQUESTED = "email_requested"
    # The owner was told that failed sign-ins locked somebody out, per account.
    LOCKOUT_NOTICE = "lockout_notice"


class RateLimitExceeded(Exception):
    def __init__(self, retry_after_seconds: int):
        super().__init__("rate limit exceeded")
        self.retry_after_seconds = retry_after_seconds


def hash_key(*parts: str) -> str:
    """A fixed-length key for the given parts, e.g. an IP and an email."""
    # A separator that cannot appear in an IP or an email, so ("a", "bc") and
    # ("ab", "c") do not collide.
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


async def check(
    db: AsyncSession,
    action: RateLimitAction,
    key_hash: str,
    *,
    limit: int,
    window: timedelta,
    now: datetime | None = None,
) -> None:
    """Raise RateLimitExceeded if the key already has `limit` events in the window."""
    now = now or datetime.now(UTC)
    result = await db.execute(
        select(func.count(), func.min(RateLimitEvent.created_at)).where(
            RateLimitEvent.action == action,
            RateLimitEvent.key_hash == key_hash,
            RateLimitEvent.created_at > now - window,
        )
    )
    count, oldest = result.one()
    if count >= limit:
        # Allowed again when the oldest event of the window falls out of it.
        wait = math.ceil((oldest + window - now).total_seconds())
        raise RateLimitExceeded(max(wait, 1))


async def record(
    db: AsyncSession,
    action: RateLimitAction,
    *key_hashes: str,
    now: datetime | None = None,
) -> None:
    """Count one event for each key. The caller commits."""
    now = now or datetime.now(UTC)
    db.add_all(
        RateLimitEvent(action=action, key_hash=key_hash, created_at=now)
        for key_hash in key_hashes
    )
    await _prune(db, now)


@dataclass(frozen=True)
class Limit:
    """At most `count` events of one key in `window`."""

    key_hash: str
    count: int
    window: timedelta


async def reserve(
    db: AsyncSession,
    action: RateLimitAction,
    *limits: Limit,
    now: datetime | None = None,
) -> list[int]:
    """Check every limit and count one event for each key, as ONE step.

    `check` followed by `record` leaves a gap in which a burst of concurrent requests
    all see an empty count and all go through. Here each key is locked (a transaction
    advisory lock) while it is counted and written, so the Nth request of a burst sees
    the N-1 before it. The caller COMMITS at once, which releases the locks, and gives
    the returned ids to `release` if the attempt turns out to be legitimate.

    Raises RateLimitExceeded, counting nothing, if any key is over its limit.
    """
    now = now or datetime.now(UTC)
    for key in sorted({limit.key_hash for limit in limits}):
        await db.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"{action}:{key}", 0)))
        )
    for limit in limits:
        await check(
            db, action, limit.key_hash, limit=limit.count, window=limit.window, now=now
        )
    events = [
        RateLimitEvent(action=action, key_hash=limit.key_hash, created_at=now)
        for limit in limits
    ]
    db.add_all(events)
    await db.flush()
    await _prune(db, now)
    return [event.id for event in events]


async def release(db: AsyncSession, event_ids: list[int]) -> None:
    """Take back events counted by `reserve` (a login that succeeded). Caller commits."""
    if event_ids:
        await db.execute(delete(RateLimitEvent).where(RateLimitEvent.id.in_(event_ids)))


async def _prune(db: AsyncSession, now: datetime) -> None:
    # Older events can never matter again: no window is longer than a day.
    expired = now - timedelta(minutes=RATE_LIMIT_MAX_WINDOW_MINUTES)
    await db.execute(delete(RateLimitEvent).where(RateLimitEvent.created_at < expired))
