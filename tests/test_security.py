from datetime import UTC, datetime, timedelta

import jwt

from invoice_api.config import settings
from invoice_api.constants import TOKEN_AUDIENCE
from invoice_api.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from tests.conftest import PRODUCTION_PASSWORD_HASH


def test_hash_verifies_the_original_password_only():
    hashed = hash_password("correct horse battery")

    assert verify_password("correct horse battery", hashed) is True
    assert verify_password("wrong password", hashed) is False


def test_the_application_hashes_with_the_full_argon2id_cost():
    # The rest of the suite uses a cheaper hasher (see conftest.py): this is the real one.
    hashed = PRODUCTION_PASSWORD_HASH.hash("correct horse battery")

    assert hashed.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert PRODUCTION_PASSWORD_HASH.verify("correct horse battery", hashed)


def test_hashing_is_salted():
    assert hash_password("same-password") != hash_password("same-password")


def test_verify_returns_false_for_a_stored_value_that_is_not_a_hash():
    assert verify_password("anything", "not-a-valid-hash") is False
    assert verify_password("anything", "") is False


def test_token_roundtrip():
    claims = decode_access_token(create_access_token(42, 3).value)

    assert claims is not None
    assert (claims.user_id, claims.version) == (42, 3)


def test_token_expires_after_configured_minutes():
    token = create_access_token(1).value

    payload = jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=[settings.ALGORITHM],
        audience=TOKEN_AUDIENCE,
    )
    remaining = datetime.fromtimestamp(payload["exp"], UTC) - datetime.now(UTC)

    max_lifetime = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    assert timedelta(0) < remaining <= max_lifetime


def test_decode_returns_none_for_garbage():
    assert decode_access_token("garbage") is None
