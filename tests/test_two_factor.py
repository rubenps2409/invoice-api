"""Second factor: the RFC 6238 code, recovery codes, replay and the login flow."""

import base64
import hashlib
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from invoice_api.config import settings
from invoice_api.models import RecoveryCode, User
from invoice_api.routers import two_factor as two_factor_router
from invoice_api.services import totp
from tests.conftest import PASSWORD, create_user

URL = "/api/auth/2fa"
LOGIN = "/api/auth/login"


def test_the_rfc_6238_vectors():
    # RFC 6238 appendix B, SHA-1, secret "12345678901234567890"; the RFC gives 8 digits,
    # the last six are what this implementation prints.
    secret = b"12345678901234567890"
    for moment, expected in [(59, "287082"), (1111111109, "081804"), (1234567890, "005924")]:
        assert totp.code_at(secret, totp.current_step(moment)) == expected


def test_the_window_accepts_one_step_each_way_only():
    secret = b"12345678901234567890"
    now = 1_000_000_000
    step = totp.current_step(now)
    assert totp.matching_step(secret, totp.code_at(secret, step), now) == step
    assert totp.matching_step(secret, totp.code_at(secret, step - 1), now) == step - 1
    assert totp.matching_step(secret, totp.code_at(secret, step + 1), now) == step + 1
    assert totp.matching_step(secret, totp.code_at(secret, step + 2), now) is None
    assert totp.matching_step(secret, totp.code_at(secret, step - 2), now) is None


def test_the_secret_has_the_size_the_rfc_asks_for_and_depends_on_user_and_salt():
    salt = totp.new_salt()
    assert len(salt) == 32  # 16 random bytes in hexadecimal
    assert len(totp.secret_for(1, salt)) == 20  # the output of SHA-1 (RFC 4226, 4)
    assert totp.secret_for(1, salt) != totp.secret_for(2, salt)
    assert totp.secret_for(1, salt) != totp.secret_for(1, totp.new_salt())


@pytest.mark.parametrize(
    "code", ["", "12345", "1234567", "abcdef", "١٢٣٤٥٦", " 12345", "12 456"]
)
def test_malformed_codes_never_match(code):
    assert totp.matching_step(b"x" * 20, code) is None


def test_the_secret_depends_on_the_salt_and_the_user():
    assert totp.secret_for(1, "aa") != totp.secret_for(1, "bb")
    assert totp.secret_for(1, "aa") != totp.secret_for(2, "aa")
    assert totp.secret_for(1, "aa") == totp.secret_for(1, "aa")


def secret_of(setup):
    padded = setup["secret"] + "=" * (-len(setup["secret"]) % 8)
    return base64.b32decode(padded)


async def enable(client, headers, offset=0):
    setup = (await client.post(f"{URL}/setup", headers=headers)).json()
    secret = secret_of(setup)
    step = totp.current_step() + offset
    response = await client.post(
        f"{URL}/enable",
        json={"password": PASSWORD, "code": totp.code_at(secret, step)},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    # The other sessions ended, and so did the old token of this one: go on with the new.
    headers["Authorization"] = f"Bearer {response.json()['access_token']}"
    return secret, response.json()["recovery_codes"], step


async def login(client, email, otp=None, password=PASSWORD):
    data = {"username": email, "password": password}
    if otp is not None:
        data["otp"] = otp
    return await client.post(LOGIN, data=data)


@pytest.fixture
async def account(client):
    email = "twofa@example.com"
    await create_user(client, email)
    token = (await login(client, email)).json()["access_token"]
    return email, {"Authorization": f"Bearer {token}"}


async def test_setup_returns_a_secret_and_an_uri(client, account):
    _, headers = account

    setup = (await client.post(f"{URL}/setup", headers=headers)).json()

    assert len(secret_of(setup)) == 20
    assert setup["otpauth_uri"].startswith("otpauth://totp/Invoice%20API:twofa%40example.com?")
    assert f"secret={setup['secret']}" in setup["otpauth_uri"]
    assert (await client.get(URL, headers=headers)).json() == {
        "enabled": False,
        "recovery_codes_left": 0,
    }


async def test_the_secret_is_not_stored(client, db, account):
    _, headers = account
    setup = (await client.post(f"{URL}/setup", headers=headers)).json()

    user = (await db.scalars(select(User))).one()

    assert setup["secret"] not in (user.totp_salt or "")
    assert user.totp_salt and len(user.totp_salt) == 32


async def test_enabling_needs_the_right_code(client, account):
    _, headers = account
    await client.post(f"{URL}/setup", headers=headers)

    wrong = await client.post(
        f"{URL}/enable", json={"password": PASSWORD, "code": "000000"}, headers=headers
    )

    assert wrong.status_code == 422
    assert (await client.get(URL, headers=headers)).json()["enabled"] is False


async def test_enabling_without_a_setup_is_422(client, account):
    _, headers = account

    response = await client.post(
        f"{URL}/enable", json={"password": PASSWORD, "code": "123456"}, headers=headers
    )

    assert response.status_code == 422


async def test_enabling_gives_eight_recovery_codes(client, account):
    _, headers = account

    _, codes, _ = await enable(client, headers)

    assert len(codes) == 8 and len(set(codes)) == 8
    assert all(len(c) == 11 and c[5] == "-" for c in codes)
    assert (await client.get(URL, headers=headers)).json() == {
        "enabled": True,
        "recovery_codes_left": 8,
    }
    assert (await client.post(f"{URL}/setup", headers=headers)).status_code == 409


async def test_login_asks_for_the_code_and_does_not_count_it_as_a_failure(client, account):
    email, headers = account
    await enable(client, headers)

    for _ in range(20):  # far above the failure limit
        asked = await login(client, email)
        assert asked.status_code == 401
        assert asked.json()["detail"] == "Two-factor code required"


async def test_login_with_the_code(client, account):
    email, headers = account
    secret, _, step = await enable(client, headers)
    # The code of the enabling step is spent: the next step is a fresh one.
    code = totp.code_at(secret, step + 1)

    ok = await login(client, email, code)

    assert ok.status_code == 200 and ok.json()["access_token"]


async def test_a_code_cannot_be_used_twice(client, account):
    email, headers = account
    secret, _, step = await enable(client, headers)
    code = totp.code_at(secret, step + 1)

    first = await login(client, email, code)
    second = await login(client, email, code)

    assert first.status_code == 200
    assert second.status_code == 401
    assert second.json()["detail"] == "Invalid two-factor code"


async def test_the_code_used_to_enable_is_spent_too(client, account):
    email, headers = account
    secret, _, step = await enable(client, headers)

    assert (await login(client, email, totp.code_at(secret, step))).status_code == 401


async def test_a_wrong_code_is_401_and_counts_as_a_failure(client, account):
    email, headers = account
    await enable(client, headers)

    wrong = [(await login(client, email, "000000")).status_code for _ in range(10)]

    assert wrong[0] == 401 and wrong[-1] == 429  # the login lock-out applies


async def test_a_wrong_password_does_not_reveal_the_second_factor(client, account):
    email, headers = account
    await enable(client, headers)

    response = await login(client, email, password="wrong-password")

    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect email or password"


async def test_a_recovery_code_works_once(client, account):
    email, headers = account
    _, codes, _ = await enable(client, headers)

    first = await login(client, email, codes[0])
    again = await login(client, email, codes[0])
    other = await login(client, email, codes[1].upper().replace("-", " "))

    assert first.status_code == 200
    assert again.status_code == 401
    assert other.status_code == 200
    assert (await client.get(URL, headers=headers)).json()["recovery_codes_left"] == 6


async def test_disabling_needs_password_and_code(client, db, account):
    email, headers = account
    secret, codes, step = await enable(client, headers)
    code = totp.code_at(secret, step + 1)

    bad_password = await client.post(
        f"{URL}/disable", json={"password": "nope-nope", "code": code}, headers=headers
    )
    bad_code = await client.post(
        f"{URL}/disable", json={"password": PASSWORD, "code": "000000"}, headers=headers
    )
    assert bad_password.status_code == 422 and bad_code.status_code == 422
    assert (await client.get(URL, headers=headers)).json()["enabled"] is True

    ok = await client.post(
        f"{URL}/disable", json={"password": PASSWORD, "code": code}, headers=headers
    )

    assert ok.status_code == 204
    assert (await client.get(URL, headers=headers)).json()["enabled"] is False
    assert (await login(client, email)).status_code == 200  # no code needed any more
    assert (await db.scalars(select(RecoveryCode))).all() == []


async def test_disabling_works_with_a_recovery_code(client, account):
    _, headers = account
    _, codes, _ = await enable(client, headers)

    ok = await client.post(
        f"{URL}/disable", json={"password": PASSWORD, "code": codes[0]}, headers=headers
    )

    assert ok.status_code == 204


async def test_new_recovery_codes_replace_the_old(client, account):
    email, headers = account
    _, old, _ = await enable(client, headers)

    async def renew(password, code):
        body = {"password": password, "code": code}
        return await client.post(f"{URL}/recovery-codes", json=body, headers=headers)

    wrong_password = await renew("nope-nope", old[1])
    wrong_code = await renew(PASSWORD, "00000-00000")
    fresh = await renew(PASSWORD, old[1])

    assert wrong_password.status_code == wrong_code.status_code == 422
    assert wrong_code.json()["code"] == "wrong_code"
    new = fresh.json()["recovery_codes"]
    assert len(new) == 8 and not set(new) & set(old)
    assert (await login(client, email, old[0])).status_code == 401
    assert (await login(client, email, new[0])).status_code == 200


async def test_the_endpoints_that_need_it_say_it_is_not_enabled(client, account):
    _, headers = account

    assert (
        await client.post(
            f"{URL}/disable", json={"password": PASSWORD, "code": "123456"}, headers=headers
        )
    ).status_code == 409
    assert (
        await client.post(
            f"{URL}/recovery-codes",
            json={"password": PASSWORD, "code": "123456"},
            headers=headers,
        )
    ).status_code == 409


async def test_everything_needs_a_session_and_an_api_key_is_not_one(client, account):
    _, headers = account
    key = (
        await client.post(
            "/api/api-keys",
            json={"password": PASSWORD, "name": "k", "scope": "full"},
            headers=headers,
        )
    ).json()["key"]

    for method, path in [("GET", ""), ("POST", "/setup"), ("POST", "/enable")]:
        assert (await client.request(method, f"{URL}{path}")).status_code == 401
        keyed = await client.request(
            method,
            f"{URL}{path}",
            json={"code": "123456"},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert keyed.status_code == 401


async def test_two_factor_is_private_to_each_account(client, account, headers_b):
    _, headers = account
    await enable(client, headers)

    assert (await client.get(URL, headers=headers_b)).json()["enabled"] is False


# --- a stolen session is not enough ------------------------------------------------------


async def test_enabling_needs_the_password(client, account):
    """Otherwise a stolen session could turn it on with its own app and lock the owner out."""
    _, headers = account
    setup = (await client.post(f"{URL}/setup", headers=headers)).json()
    code = totp.code_at(secret_of(setup), totp.current_step())

    without = await client.post(f"{URL}/enable", json={"code": code}, headers=headers)
    wrong = await client.post(
        f"{URL}/enable", json={"password": "not-it", "code": code}, headers=headers
    )

    assert without.status_code == wrong.status_code == 422
    assert wrong.json()["code"] == "wrong_password"
    assert (await client.get(URL, headers=headers)).json()["enabled"] is False


@pytest.mark.parametrize("path", ["/disable", "/recovery-codes"])
async def test_guessing_codes_with_the_password_is_limited(client, account, monkeypatch, path):
    monkeypatch.setattr(settings, "PASSWORD_CHECK_MAX_FAILURES", 3)
    _, headers = account
    await enable(client, headers)

    statuses = [
        (
            await client.post(
                f"{URL}{path}", json={"password": PASSWORD, "code": code}, headers=headers
            )
        ).status_code
        for code in ("000000", "111111", "222222", "333333")
    ]

    assert statuses == [422, 422, 422, 429]


async def test_a_setup_that_was_already_running_cannot_change_the_secret_once_enabled(
    client, db, account, monkeypatch
):
    """/setup found it off, and it was turned on before the secret was written."""
    _, headers = account
    real_lock = two_factor_router.lock_account

    async def turned_on_meanwhile(db, user_id, token_version):
        await db.execute(
            update(User).values(totp_enabled_at=datetime.now(UTC)),
            execution_options={"synchronize_session": False},
        )
        await real_lock(db, user_id, token_version)

    monkeypatch.setattr(two_factor_router, "lock_account", turned_on_meanwhile)

    assert (await client.post(f"{URL}/setup", headers=headers)).status_code == 409
    assert await db.scalar(select(User.totp_salt)) is None


async def test_recovery_codes_stored_the_old_way_still_work(client, db, account):
    email, headers = account
    _, codes, _ = await enable(client, headers)
    old = hashlib.sha256(codes[0].replace("-", "").encode()).hexdigest()
    row = (await db.scalars(select(RecoveryCode).order_by(RecoveryCode.id))).first()
    assert row.code_hash != old  # new ones need the server's secret
    row.code_hash = old
    await db.commit()

    assert (await login(client, email, codes[0])).status_code == 200
