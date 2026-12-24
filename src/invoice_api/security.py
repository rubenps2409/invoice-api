import asyncio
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


@dataclass(frozen=True)
class TokenClaims:
    user_id: int
    version: int


def create_access_token(user_id: int, version: int = 0) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "ver": version,
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> TokenClaims | None:
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            audience=TOKEN_AUDIENCE,
            issuer=TOKEN_ISSUER,
            options={"require": ["exp", "sub", "iat", "iss", "aud", "ver"]},
        )
        user_id = int(payload["sub"])
        version = payload["ver"]
    except (InvalidTokenError, ValueError):
        return None

    # A validly signed token must still carry an id the database can look up.
    if not 1 <= user_id <= POSTGRES_INT_MAX:
        return None
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        return None
    return TokenClaims(user_id, version)
