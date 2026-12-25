"""Personal API keys: created once, stored hashed, checked on every request."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.constants import API_KEY_PREFIX
from invoice_api.models import ApiKey, User
from invoice_api.models.api_key import API_KEY_PREFIX_MAX_LENGTH, ApiKeyScope

# last_used_at is a hint for the owner, not a log: writing it on every request would turn
# every read into a write.
_TOUCH_EVERY = timedelta(minutes=5)


def hash_key(key: str) -> str:
    """A fast hash is enough: the key is 256 random bits, there is nothing to guess."""
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> str:
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


async def create_key(
    db: AsyncSession, user_id: int, name: str, scope: ApiKeyScope, expires_in_days: int | None
) -> tuple[ApiKey, str]:
    key = new_key()
    row = ApiKey(
        user_id=user_id,
        name=name,
        prefix=key[:API_KEY_PREFIX_MAX_LENGTH],
        key_hash=hash_key(key),
        scope=scope,
        expires_at=(
            datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days else None
        ),
    )
    db.add(row)
    return row, key


async def authenticate(db: AsyncSession, key: str) -> tuple[User, ApiKey] | None:
    """The user and the key if the key is valid (known, not revoked, not expired)."""
    row = await db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(key)))
    now = datetime.now(UTC)
    if row is None or row.revoked_at is not None:
        return None
    if row.expires_at is not None and row.expires_at <= now:
        return None
    user = await db.get(User, row.user_id)
    if user is None:
        return None
    if row.last_used_at is None or now - row.last_used_at > _TOUCH_EVERY:
        await db.execute(update(ApiKey).where(ApiKey.id == row.id).values(last_used_at=now))
        await db.commit()
    return user, row
