import asyncio
import hashlib
import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from jwt.exceptions import InvalidTokenError
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError

from invoice_api.config import settings
from invoice_api.constants import POSTGRES_INT_MAX, TOKEN_AUDIENCE, TOKEN_ISSUER

password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return password_hash.verify(plain_password, hashed_password)
    except UnknownHashError:
        return False


async def hash_password_async(password: str) -> str:
    """Argon2 is deliberately slow CPU work: off the event loop, in a thread."""
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(plain_password: str, hashed_password: str) -> bool:
    return await asyncio.to_thread(verify_password, plain_password, hashed_password)


_SESSION_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class SessionInfo:
    """What a session keeps while its tokens are renewed: which one it is, so that it can be
    ended alone, and when it was opened (Unix time), so that it cannot be renewed forever."""

    id: str
    opened_at: int

    @classmethod
    def new(cls) -> "SessionInfo":
        return cls(uuid.uuid4().hex, int(datetime.now(UTC).timestamp()))


@dataclass(frozen=True)
class TokenClaims:
    user_id: int
    version: int
    session: SessionInfo


@dataclass(frozen=True)
class AccessToken:
    value: str
    expires_in: int  # seconds


def key_id(key: str) -> str:
    """A short public name for a signing key (the token header says which one signed it)."""
    return hashlib.sha256(key.encode()).hexdigest()[:8]


def _signing_key() -> str:
    return settings.JWT_SECRET_KEY or settings.SECRET_KEY


def _verification_keys(token_key_id: str | None) -> list[str]:
    """The keys a token may have been signed with. A token that names its key is checked
    against that one only; an older token without a name against the current one."""
    current = _signing_key()
    if token_key_id is None:
        return [current]
    keys = [current, settings.JWT_PREVIOUS_SECRET_KEY]
    return [key for key in keys if key and key_id(key) == token_key_id]


def create_access_token(
    user_id: int, version: int = 0, session: SessionInfo | None = None
) -> AccessToken:
    """A token of this session, or of a new one. It never outlives the longest a session may
    last, so renewing it cannot stretch the session."""
    session = session or SessionInfo.new()
    now = datetime.now(UTC)
    longest = datetime.fromtimestamp(session.opened_at, UTC) + timedelta(
        hours=settings.SESSION_MAX_AGE_HOURS
    )
    expires = min(now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES), longest)
    payload = {
        "sub": str(user_id),
        "ver": version,
        "sid": session.id,
        "auth_time": session.opened_at,
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
        "iat": now,
        "exp": expires,
    }
    key = _signing_key()
    return AccessToken(
        jwt.encode(payload, key, algorithm=settings.ALGORITHM, headers={"kid": key_id(key)}),
        expires_in=max(math.ceil((expires - now).total_seconds()), 0),
    )


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def decode_access_token(token: str) -> TokenClaims | None:
    try:
        header_key_id = jwt.get_unverified_header(token).get("kid")
        if header_key_id is not None and not isinstance(header_key_id, str):
            return None
        keys = _verification_keys(header_key_id)
        if not keys:
            return None
        payload = jwt.decode(
            token,
            keys[0],
            algorithms=[settings.ALGORITHM],
            audience=TOKEN_AUDIENCE,
            issuer=TOKEN_ISSUER,
            options={
                "require": ["exp", "sub", "iat", "iss", "aud", "ver", "sid", "auth_time"]
            },
        )
        user_id = int(payload["sub"])
        version, session_id, opened_at = payload["ver"], payload["sid"], payload["auth_time"]
    except (InvalidTokenError, ValueError):
        return None

    # A validly signed token must still carry an id the database can look up.
    if not 1 <= user_id <= POSTGRES_INT_MAX:
        return None
    if not _is_count(version) or not _is_count(opened_at):
        return None
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        return None
    return TokenClaims(user_id, version, SessionInfo(session_id, opened_at))
