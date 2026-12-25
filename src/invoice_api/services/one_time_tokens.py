"""Single-use secrets for the emailed links (verify an address, reset a password)."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.models import OneTimeToken, TokenPurpose


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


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


async def owner(db: AsyncSession, secret: str, purpose: TokenPurpose) -> int | None:
    """The id of the user a usable secret belongs to, or None. Does not spend it."""
    return await db.scalar(
        select(OneTimeToken.user_id).where(*_usable(secret, purpose, datetime.now(UTC)))
    )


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
    return await db.scalar(
        update(OneTimeToken)
        .where(*_usable(secret, purpose, now))
        .values(used_at=now)
        .returning(OneTimeToken.user_id)
    )
