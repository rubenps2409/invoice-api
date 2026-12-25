"""Recognising where a user signs in from, to warn about a sign-in from somewhere new."""

import hashlib
import hmac
import ipaddress
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.models import LoginDevice

_REMEMBERED = 20  # per user: the oldest are forgotten
_IPV4_PREFIX = 32
_IPV6_PREFIX = 64  # one home or office usually has a whole /64


def fingerprint(user_id: int, ip: str) -> str:
    """Keyed, so a copy of the table does not reveal addresses. Addresses of the same
    IPv6 /64 count as one place."""
    try:
        address = ipaddress.ip_address(ip)
        prefix = _IPV4_PREFIX if address.version == 4 else _IPV6_PREFIX
        network = str(ipaddress.ip_network((address, prefix), strict=False))
    except ValueError:
        network = ip
    material = f"device:{user_id}:{network}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), material, hashlib.sha256).hexdigest()


async def register_sign_in(db: AsyncSession, user_id: int, ip: str) -> bool:
    """Record the sign-in. True when it is from a place this user had not signed in from
    before, and the user had signed in somewhere else already (the first sign-in is not
    news)."""
    key = fingerprint(user_id, ip)
    known = await db.scalar(
        select(func.count()).select_from(LoginDevice).where(LoginDevice.user_id == user_id)
    )
    inserted = await db.scalar(
        insert(LoginDevice)
        .values(user_id=user_id, fingerprint=key)
        .on_conflict_do_nothing(index_elements=["user_id", "fingerprint"])
        .returning(LoginDevice.id)
    )
    if inserted is None:
        await db.execute(
            update(LoginDevice)
            .where(LoginDevice.user_id == user_id, LoginDevice.fingerprint == key)
            .values(last_seen_at=datetime.now(UTC))
        )
        return False
    stale = (
        select(LoginDevice.id)
        .where(LoginDevice.user_id == user_id)
        .order_by(LoginDevice.last_seen_at.desc(), LoginDevice.id.desc())
        .offset(_REMEMBERED)
    )
    await db.execute(delete(LoginDevice).where(LoginDevice.id.in_(stale)))
    return bool(known)
