"""Time-based one-time passwords (RFC 6238), with what an authenticator app expects:
HMAC-SHA1, 30-second steps, 6 digits.

The secret of a user is not stored. It is derived from SECRET_KEY and a random salt that
is: a copy of the database alone cannot produce a valid code. The price is that changing
SECRET_KEY invalidates every enrolment (the same as it already does for the sessions).
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from invoice_api.config import settings

_ISSUER = "Invoice API"

STEP_SECONDS = 30
DIGITS = 6
# Codes of the previous and the next step are accepted: clocks are never exact.
_WINDOW = 1
_SALT_BYTES = 16


def new_salt() -> str:
    return secrets.token_hex(_SALT_BYTES)


def secret_for(user_id: int, salt: str) -> bytes:
    material = f"totp:{user_id}:{salt}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), material, hashlib.sha256).digest()[:20]


def secret_base32(secret: bytes) -> str:
    return base64.b32encode(secret).decode().rstrip("=")


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def code_at(secret: bytes, step: int) -> str:
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def matching_step(secret: bytes, code: str, now: float | None = None) -> int | None:
    """The step the code belongs to, or None. Compared in constant time."""
    if len(code) != DIGITS or not code.isascii() or not code.isdigit():
        return None
    step = current_step(now)
    found = None
    for candidate in range(step - _WINDOW, step + _WINDOW + 1):
        if hmac.compare_digest(code_at(secret, candidate), code):
            found = candidate
    return found


def provisioning_uri(secret: bytes, account: str) -> str:
    issuer = quote(_ISSUER)
    return (
        f"otpauth://totp/{issuer}:{quote(account)}"
        f"?secret={secret_base32(secret)}&issuer={issuer}&digits={DIGITS}&period={STEP_SECONDS}"
    )
