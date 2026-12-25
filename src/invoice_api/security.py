import asyncio
import hashlib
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
    key = _signing_key()
    return jwt.encode(payload, key, algorithm=settings.ALGORITHM, headers={"kid": key_id(key)})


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
