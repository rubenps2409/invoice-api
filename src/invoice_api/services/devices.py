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
_IPV6_PREFIX = 64  # one home or office usually has a whole /64


def client_place(ip: str) -> str:
    """What counts as one client: an IPv4 address, or a whole IPv6 /64, inside which a
    single machine can use a new address for every request."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is None:
            return str(ipaddress.ip_network((address, _IPV6_PREFIX), strict=False))
        address = address.ipv4_mapped
    return str(address)


def fingerprint(user_id: int, ip: str) -> str:
    """Keyed, so a copy of the table does not reveal addresses."""
    place = client_place(ip)
    try:
        place = str(ipaddress.ip_network(place))  # as stored so far: 203.0.113.1/32
    except ValueError:
        pass
    material = f"device:{user_id}:{place}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), material, hashlib.sha256).hexdigest()


async def forget_all(db: AsyncSession, user_id: int) -> None:
    """After a password reset no place is known: the next sign-in, wherever it is from, is
    news. The mark left behind tells this from an account that nobody has used yet."""
    await db.execute(delete(LoginDevice).where(LoginDevice.user_id == user_id))
    db.add(LoginDevice(user_id=user_id, fingerprint=fingerprint(user_id, "none")))
    await db.flush()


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
