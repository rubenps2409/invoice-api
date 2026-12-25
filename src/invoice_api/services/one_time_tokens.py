"""Single-use secrets for the emailed links (verify an address, reset a password)."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.models import OneTimeToken, TokenPurpose, User


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def _lock_owner(db: AsyncSession, user_id: int) -> None:
    """The account before its tokens, as whoever changes the password or deletes the account
    takes them: in another order, two requests could wait for each other."""
    await db.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))


async def issue(
    db: AsyncSession,
    user_id: int,
    purpose: TokenPurpose,
    ttl: timedelta,
    now: datetime | None = None,
) -> str:
    """A new secret for the user. Earlier unused ones of the same purpose stop working,
    so only the latest email is valid. The caller commits."""
    now = now or datetime.now(UTC)
    await _lock_owner(db, user_id)
    await revoke(db, user_id, purpose)
    secret = secrets.token_urlsafe(32)
    db.add(
        OneTimeToken(
            user_id=user_id, purpose=purpose, token_hash=_hash(secret), expires_at=now + ttl
        )
    )
    # Used and expired rows are of no use to anyone.
    await db.execute(
        delete(OneTimeToken).where(OneTimeToken.expires_at < now - timedelta(days=1))
    )
    return secret


def _usable(secret: str, purpose: TokenPurpose, now: datetime) -> tuple[ColumnElement, ...]:
    return (
        OneTimeToken.token_hash == _hash(secret),
        OneTimeToken.purpose == purpose,
        OneTimeToken.used_at.is_(None),
        OneTimeToken.expires_at > now,
    )


async def owner(
    db: AsyncSession, secret: str, purpose: TokenPurpose, now: datetime | None = None
) -> int | None:
    """The id of the user a usable secret belongs to, or None. Does not spend it."""
    now = now or datetime.now(UTC)
    return await db.scalar(select(OneTimeToken.user_id).where(*_usable(secret, purpose, now)))


async def revoke(db: AsyncSession, user_id: int, purpose: TokenPurpose) -> None:
    """The user's unused secrets of this purpose stop working. The caller commits."""
    await db.execute(
        delete(OneTimeToken).where(
            OneTimeToken.user_id == user_id,
            OneTimeToken.purpose == purpose,
            OneTimeToken.used_at.is_(None),
        )
    )


async def consume(
    db: AsyncSession, secret: str, purpose: TokenPurpose, now: datetime | None = None
) -> int | None:
    """The id of the user the secret belongs to, or None. Marks it used in the same
    statement that checks it, so two requests cannot both spend it. Caller commits."""
    now = now or datetime.now(UTC)
    user_id = await owner(db, secret, purpose, now)
    if user_id is None:
        return None
    await _lock_owner(db, user_id)
    return await db.scalar(
        update(OneTimeToken)
        .where(*_usable(secret, purpose, now))
        .values(used_at=now)
        .returning(OneTimeToken.user_id)
    )
