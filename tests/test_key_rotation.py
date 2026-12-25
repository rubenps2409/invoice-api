"""Rotating the session-token signing key without ending the sessions."""

import jwt
import pytest

from invoice_api.config import Settings, settings
from invoice_api.security import create_access_token, decode_access_token, key_id

OLD = "o" * 40
NEW = "n" * 40


def header(token):
    return jwt.get_unverified_header(token)


def test_a_token_names_the_key_that_signed_it(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", None)

    assert header(create_access_token(1).value)["kid"] == key_id(settings.SECRET_KEY)


def test_the_signing_key_can_be_separate_from_the_secret_key(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", NEW)

    token = create_access_token(7, 2).value

    assert header(token)["kid"] == key_id(NEW)
    claims = decode_access_token(token)
    assert claims is not None and (claims.user_id, claims.version) == (7, 2)
    assert jwt.decode(token, NEW, algorithms=["HS256"], options={"verify_aud": False})


def test_a_token_signed_before_the_rotation_works_until_the_old_key_is_removed(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", OLD)
    old_token = create_access_token(1).value

    monkeypatch.setattr(settings, "JWT_SECRET_KEY", NEW)
    monkeypatch.setattr(settings, "JWT_PREVIOUS_SECRET_KEY", OLD)
    assert decode_access_token(old_token) is not None  # still accepted
    assert decode_access_token(create_access_token(1).value) is not None

    monkeypatch.setattr(settings, "JWT_PREVIOUS_SECRET_KEY", None)
    assert decode_access_token(old_token) is None  # the old key is gone


def test_a_token_that_names_an_unknown_key_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", OLD)
    token = create_access_token(1).value

    monkeypatch.setattr(settings, "JWT_SECRET_KEY", NEW)

    assert decode_access_token(token) is None


def test_a_token_cannot_name_one_key_and_be_signed_with_another(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", NEW)
    monkeypatch.setattr(settings, "JWT_PREVIOUS_SECRET_KEY", OLD)
    good = create_access_token(1).value
    claims = jwt.decode(good, NEW, algorithms=["HS256"], options={"verify_aud": False})

    forged = jwt.encode(claims, "x" * 40, algorithm="HS256", headers={"kid": key_id(NEW)})

    assert decode_access_token(forged) is None


def test_tokens_without_a_key_name_still_work_with_the_current_key(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", None)
    claims = jwt.decode(
        create_access_token(3).value, settings.SECRET_KEY, algorithms=["HS256"],
        options={"verify_aud": False},
    )  # fmt: skip
    legacy = jwt.encode(claims, settings.SECRET_KEY, algorithm="HS256")

    assert header(legacy).get("kid") is None
    assert decode_access_token(legacy) is not None


def _signed_by_hand(header_fields, claims):
    """A correctly signed token whose header holds whatever it is given (PyJWT would
    refuse to build some of them)."""
    import base64
    import hashlib
    import hmac
    import json

    def b64(data: bytes) -> bytes:
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT", **header_fields}).encode())
    body = b64(json.dumps(claims).encode())
    signature = hmac.new(settings.SECRET_KEY.encode(), head + b"." + body, hashlib.sha256)
    return (head + b"." + body + b"." + b64(signature.digest())).decode()


@pytest.mark.parametrize("kid", [123, ["a"], {"a": 1}, True])
def test_a_key_name_that_is_not_a_string_is_refused(kid):
    claims = jwt.decode(
        create_access_token(3).value, settings.SECRET_KEY, algorithms=["HS256"],
        options={"verify_aud": False},
    )  # fmt: skip
    claims["exp"] = (
        int(claims["exp"].timestamp())
        if hasattr(claims["exp"], "timestamp")
        else claims["exp"]
    )

    assert decode_access_token(_signed_by_hand({"kid": kid}, claims)) is None
    # The same hand-made token with a proper name is fine: only the name was wrong.
    proper = _signed_by_hand({"kid": key_id(settings.SECRET_KEY)}, claims)
    assert decode_access_token(proper) is not None


def make(**kwargs):
    return Settings(
        _env_file=None, DATABASE_URL="postgresql://x", SECRET_KEY="a" * 40, **kwargs
    )


def test_the_new_keys_must_be_long_enough():
    with pytest.raises(ValueError, match="at least"):
        make(JWT_SECRET_KEY="short")
    with pytest.raises(ValueError, match="at least"):
        make(JWT_PREVIOUS_SECRET_KEY="short")


def test_the_previous_key_must_differ_from_the_current_one():
    with pytest.raises(ValueError, match="differ"):
        make(JWT_SECRET_KEY=OLD, JWT_PREVIOUS_SECRET_KEY=OLD)
    with pytest.raises(ValueError, match="differ"):
        make(JWT_PREVIOUS_SECRET_KEY="a" * 40)  # the secret key is the current one
    assert make(JWT_SECRET_KEY=NEW, JWT_PREVIOUS_SECRET_KEY="a" * 40)


async def test_a_session_survives_the_rotation(client, headers_a, monkeypatch):
    assert (await client.get("/api/users/me", headers=headers_a)).status_code == 200

    monkeypatch.setattr(settings, "JWT_SECRET_KEY", NEW)
    monkeypatch.setattr(settings, "JWT_PREVIOUS_SECRET_KEY", settings.SECRET_KEY)

    assert (await client.get("/api/users/me", headers=headers_a)).status_code == 200
