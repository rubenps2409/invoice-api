"""Refuse passwords that are known to have leaked.

Uses the Have I Been Pwned range API: only the first 5 characters of the password's
SHA-1 are sent, and the answer is a list of suffixes that is searched here, so the
service never learns the password or even its full hash. If the service cannot be
reached, the password is accepted: signing up must not depend on a third party. A short
list of the most common passwords is refused either way (see common_passwords.py).
"""

import hashlib
import logging

import httpx2

from invoice_api.config import settings
from invoice_api.services.common_passwords import COMMON_PASSWORDS

logger = logging.getLogger(__name__)

_RANGE_URL = "https://api.pwnedpasswords.com/range/"
_TIMEOUT_SECONDS = 2.0
BREACHED_PASSWORD_DETAIL = "This password appears in a known data breach, choose another one"


async def _fetch_range(prefix: str) -> str:
    async with httpx2.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
        # Padding makes every answer about the same size, so its length says nothing.
        response = await client.get(_RANGE_URL + prefix, headers={"Add-Padding": "true"})
        response.raise_for_status()
        return response.text


async def is_breached(password: str) -> bool:
    if password.casefold() in COMMON_PASSWORDS:
        return True
    if not settings.BREACHED_PASSWORD_CHECK:
        return False
    digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    try:
        body = await _fetch_range(prefix)
    except Exception:
        logger.warning("breached-password check unavailable, accepting the password")
        return False
    for line in body.splitlines():
        found, _, count = line.partition(":")
        # Padding lines have a count of 0 and are not real matches.
        if found.strip() == suffix and count.strip() != "0":
            return True
    return False
